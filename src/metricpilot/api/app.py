"""The HTTP side: uvicorn metricpilot.api.app:create_app --factory --port 8000

Who is asking always comes from a signed token, never from the address or the body. A record of another organization,
or of a colleague whose runs the reader may not look after, answers exactly like one that never existed.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from metricpilot.agent.memory import changed_since
from metricpilot.agent.simulator import Simulation, WhatIf
from metricpilot.api.catalog import CatalogOut, catalog_of
from metricpilot.api.presets import load_presets
from metricpilot.api.schemas import (
    ApprovalRequest,
    AuditOut,
    DevCatalogOut,
    ErrorBody,
    ErrorResponse,
    EvalsOut,
    HealthOut,
    LinkingOut,
    MeOut,
    ModelOut,
    PersonaOut,
    QueryRequest,
    RunsOut,
    TenantOut,
    TokenOut,
    TokenRequest,
    TraceOut,
    VerifiedListOut,
    VerifiedOut,
)
from metricpilot.core.auth import Principal, principal_for
from metricpilot.core.errors import (
    AuthenticationError,
    AuthorizationError,
    ConfigError,
    MetricPilotError,
    NotFoundError,
)
from metricpilot.governance.disclosure import (
    discloses,
    readable,
    show_event,
    show_row,
    show_run,
    show_step,
    show_verified,
)
from metricpilot.governance.models import QueryRun, RunStep, VerifiedQuery
from metricpilot.governance.packet import AuditPacket, PacketCheck, as_markdown, check_packet, export_packet
from metricpilot.governance.store import RunStatus
from metricpilot.governance.verify import check_approvals, verify_run, verify_tenant
from metricpilot.semantic.access import AccessView
from metricpilot.semantic.config import TenantModel, User
from metricpilot.services import Services, open_services
from metricpilot.settings import Settings, get_settings

logger = logging.getLogger(__name__)
_SAFE_TO_SAY = frozenset({"warehouse_unavailable", "llm_budget_exceeded"})  # the other 5xx only go to the log


# -- who is asking -------------------------------------------------------------------------------------------------------

_bearer = HTTPBearer(auto_error=False, description="A token from /api/v1/dev/token or your identity provider")


def _services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


ServicesDep = Annotated[Services, Depends(_services)]


async def _principal(
    services: ServicesDep, given: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> Principal:
    if given is None:
        raise AuthenticationError("sign in first")
    return services.tokens.verify(given.credentials, services.registry)


PrincipalDep = Annotated[Principal, Depends(_principal)]


async def _view(services: ServicesDep, who: PrincipalDep) -> AccessView:
    return AccessView(services.registry.get(who.tenant_id), who)


ViewDep = Annotated[AccessView, Depends(_view)]


# -- the application -------------------------------------------------------------------------------------------------------


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with open_services(settings) as services:
            app.state.services = services
            app.state.presets = load_presets(settings.presets_path, services.registry)
            app.state.asking = set()
            yield
            if app.state.asking:  # whoever asked has gone, but the run still gets its end
                await asyncio.wait(app.state.asking, timeout=10)

    app = FastAPI(
        title="MetricPilot",
        summary="Questions in, governed SQL out.",
        lifespan=lifespan,
        responses={"4XX": {"model": ErrorResponse}, "5XX": {"model": ErrorResponse}},
    )
    app.add_middleware(_LastResort)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=["Content-Disposition"],
    )
    app.add_exception_handler(MetricPilotError, _on_error)
    app.add_exception_handler(RequestValidationError, _on_invalid_request)
    app.add_exception_handler(HTTPException, _on_http_error)
    _routes(app)
    if settings.enable_dev_auth:
        _dev_routes(app)
    return app


def _routes(app: FastAPI) -> None:
    @app.get("/healthz")
    async def health(services: ServicesDep, response: Response) -> HealthOut:
        data, problems = None, []
        try:
            data = await services.engine.ping()
        except Exception:
            logger.exception("the warehouse does not answer")
            problems.append("warehouse")
        try:
            await services.store.runs("", limit=1)
        except Exception:
            logger.exception("the control plane database does not answer")
            problems.append("control plane database")
        response.status_code = 503 if problems else 200
        return HealthOut(
            status="degraded" if problems else "ok",
            warehouse=services.engine.dialect,
            data=data,
            problems=problems,
            model=_model(services),
            linking=_linking(services),
        )

    @app.get("/api/v1/me")
    async def me(services: ServicesDep, view: ViewDep) -> MeOut:
        return _me(services, view)

    # -- questions -----------------------------------------------------------------------------------------------------

    @app.post("/api/v1/query")
    async def query(services: ServicesDep, who: PrincipalDep, body: QueryRequest) -> dict[str, Any]:
        """Runs to its end, whatever that is: a refusal is a 200 with `status: BLOCKED` and the reason in `stop`."""
        run = await services.copilot.ask(who, body.question, reveal=body.reveal, purpose=body.purpose)
        return show_run(run, "full")

    @app.post("/api/v1/query/stream", response_class=StreamingResponse)
    async def query_stream(
        services: ServicesDep, who: PrincipalDep, body: QueryRequest, request: Request
    ) -> StreamingResponse:
        """The same as a stream of JSON lines: {"step": ...} as each step ends, then {"run": ...}."""
        steps: asyncio.Queue[RunStep | None] = asyncio.Queue()

        async def ask() -> QueryRun:
            try:
                return await services.copilot.ask(
                    who, body.question, reveal=body.reveal, purpose=body.purpose, listener=steps.put_nowait
                )
            finally:
                steps.put_nowait(None)

        task = asyncio.create_task(ask())
        asking: set[asyncio.Task[QueryRun]] = request.app.state.asking
        asking.add(task)  # keeps it alive if the reader leaves
        task.add_done_callback(asking.discard)
        first = await steps.get()
        if first is None:  # refused before it began: an ordinary error, with its own status code
            await task

        async def lines() -> AsyncIterator[str]:
            step = first
            while step is not None:
                shown = {"seq", "state", "attempt", "status", "title", "offset_ms", "latency_ms"}
                yield _line({"step": {name: getattr(step, name) for name in sorted(shown)}})
                step = await steps.get()
            try:
                yield _line({"run": show_run(await task, "full")})
            except Exception:
                logger.exception("a run ended without a record")
                yield _line({"error": {"code": "internal_error", "message": _OUR_FAULT}})

        return StreamingResponse(lines(), media_type="application/x-ndjson")

    @app.get("/api/v1/runs")
    async def runs(
        services: ServicesDep,
        view: ViewDep,
        status: Annotated[RunStatus | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> RunsOut:
        """One's own, or everybody's in the organization for those who look after them."""
        who = view.principal
        only = None if who.has("view_all_runs") else who.user_id
        found, unreadable = await services.store.runs(who.tenant_id, user_id=only, status=status, limit=limit)
        levels = [(run, discloses(view.tenant, who, run)) for run in found]
        shown = [show_row(run, level) for run, level in levels if level is not None]
        return RunsOut(runs=shown, unreadable=unreadable)

    @app.get("/api/v1/runs/{run_id}")
    async def one_run(services: ServicesDep, view: ViewDep, run_id: str) -> dict[str, Any]:
        run = await services.store.run(view.tenant.tenant_id, run_id)
        return show_run(run, _level(view, run))

    @app.get("/api/v1/runs/{run_id}/trace")
    async def trace(services: ServicesDep, view: ViewDep, run_id: str) -> TraceOut:
        """The run, its steps, and whether the seals of all of it hold right now."""
        seals, stored = await verify_run(services.store, view.tenant.tenant_id, run_id)
        if not stored.runs:
            await services.store.run(view.tenant.tenant_id, run_id)  # says what is wrong with it
            raise NotFoundError(_NO_RUN)
        run = stored.runs[0]
        level = _level(view, run)
        return TraceOut(
            run=show_run(run, level),
            steps=[show_step(step, run, level) for step in stored.steps],
            verified_queries=[show_verified(item, view) for item in stored.verified],
            seals=seals,
        )

    # -- audit -----------------------------------------------------------------------------------------------------------

    @app.get("/api/v1/runs/{run_id}/audit-packet", response_model=AuditPacket)
    async def audit_packet(
        services: ServicesDep,
        view: ViewDep,
        run_id: str,
        as_: Annotated[Literal["json", "markdown"], Query(alias="format")] = "json",
    ) -> Response:
        packet = await export_packet(services.store, view, run_id)
        markdown = as_ == "markdown"
        name = f"query-audit-{packet.run['id']}.{'md' if markdown else 'json'}"
        return Response(
            as_markdown(packet) if markdown else packet.model_dump_json(indent=2),
            media_type="text/markdown; charset=utf-8" if markdown else "application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{name}"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.post("/api/v1/audit-packets/verify")
    async def verify_packet(services: ServicesDep, who: PrincipalDep, packet: AuditPacket) -> PacketCheck:
        return await check_packet(services.store, who, packet)

    @app.get("/api/v1/audit")
    async def audit(
        services: ServicesDep, view: ViewDep, limit: Annotated[int, Query(ge=1, le=500)] = 50
    ) -> AuditOut:
        """Checks every seal the organization has, and shows the end of its trail."""
        who = view.principal
        if not who.has("view_all_runs"):
            raise AuthorizationError("Your role cannot see the audit trail.")
        seals = await verify_tenant(services.store, who.tenant_id)
        head = await services.store.head(who.tenant_id)
        events = await services.store.events(who.tenant_id, limit)
        return AuditOut(
            seals=seals,
            length=head.length if head else 0,
            last_seal=head.last_seal if head else "",
            events=[show_event(event, view.tenant, who) for event in events],
        )

    # -- the semantic layer and its memory --------------------------------------------------------------------------------

    @app.get("/api/v1/semantic/catalog")
    async def catalog(view: ViewDep) -> CatalogOut:
        return catalog_of(view)

    @app.get("/api/v1/verified-queries")
    async def verified_queries(
        services: ServicesDep, view: ViewDep, retired: Annotated[bool, Query()] = False
    ) -> VerifiedListOut:
        found = await check_approvals(services.store, view.tenant.tenant_id, retired=retired)
        altered = {item.id for item in found.altered}
        both = sorted([*found.genuine, *found.altered], key=lambda item: item.approved_at, reverse=True)
        mine = [_verified(item, view.tenant, item.id in altered) for item in both if readable(item, view)]
        return VerifiedListOut(verified_queries=mine, hidden=len(both) - len(mine))

    @app.post("/api/v1/verified-queries", status_code=201)
    async def approve(services: ServicesDep, view: ViewDep, body: ApprovalRequest) -> VerifiedOut:
        item = await services.approvals.approve(view, body.run_id, sql=body.sql, note=body.note)
        return _verified(item, view.tenant, altered=False)

    @app.post("/api/v1/verified-queries/{query_id}/retire")
    async def retire(services: ServicesDep, view: ViewDep, query_id: str) -> VerifiedOut:
        item = await services.approvals.retire(view.principal, query_id)
        return _verified(item, view.tenant, altered=not services.store.sealer.holds(item))

    @app.post("/api/v1/simulator/metric-impact")
    async def metric_impact(services: ServicesDep, view: ViewDep, body: WhatIf) -> Simulation:
        return await services.simulator.run(view, body)

    @app.get("/api/v1/evals/latest")
    async def evals(services: ServicesDep, _: PrincipalDep) -> EvalsOut:
        folder = services.settings.reports_dir

        def report(name: str) -> dict[str, Any] | None:
            path = folder / name
            found: dict[str, Any] | None = json.loads(path.read_text("utf-8")) if path.is_file() else None
            return found

        return EvalsOut(
            live=await asyncio.to_thread(report, "live_benchmark.json"),
            benchmark=await asyncio.to_thread(report, "latest_benchmark.json"),
            schema_linking=await asyncio.to_thread(report, "schema_linking_benchmark.json"),
        )


def _dev_routes(app: FastAPI) -> None:
    """Sign in as anybody. Settings refuse to start production with this on."""

    @app.get("/api/v1/dev/catalog")
    async def dev_catalog(services: ServicesDep, request: Request) -> DevCatalogOut:
        return DevCatalogOut(
            tenants=[
                TenantOut(
                    tenant_id=tenant.tenant_id,
                    display_name=tenant.display_name,
                    industry=tenant.industry,
                    description=tenant.description,
                    as_of=tenant.warehouse.as_of,
                    personas=[_persona(tenant, user) for user in tenant.users],
                )
                for tenant in services.registry
            ],
            presets=request.app.state.presets,
            model=_model(services),
            linking=_linking(services),
        )

    @app.post("/api/v1/dev/token")
    async def dev_token(services: ServicesDep, body: TokenRequest) -> TokenOut:
        try:
            tenant = services.registry.get(body.tenant_id)
        except ConfigError as exc:
            raise NotFoundError("there is no such persona") from exc
        if tenant.user(body.user_id) is None:
            raise NotFoundError("there is no such persona")
        who = principal_for(tenant, body.user_id)
        return TokenOut(
            token=services.tokens.issue(who),
            expires_in_minutes=services.settings.token_ttl_minutes,
            me=_me(services, AccessView(tenant, who)),
        )


# -- shaping ---------------------------------------------------------------------------------------------------------------

_NO_RUN = "there is no such run"
_OUR_FAULT = "Something went wrong on our side."


def _level(view: AccessView, run: QueryRun) -> Literal["full", "result", "record"]:
    level = discloses(view.tenant, view.principal, run)
    if level is None:
        raise NotFoundError(_NO_RUN)
    return level


def _persona(tenant: TenantModel, user: User) -> PersonaOut:
    role = tenant.role(user.role)
    return PersonaOut(
        user_id=user.user_id,
        display_name=user.display_name,
        title=user.title,
        role=role.name,
        role_label=role.label,
        permissions=list(role.permissions),
    )


def _me(services: Services, view: AccessView) -> MeOut:
    tenant = view.tenant
    user = tenant.user(view.principal.user_id)
    assert user is not None  # the token was checked against this file
    return MeOut(
        **_persona(tenant, user).model_dump(),
        tenant_id=tenant.tenant_id,
        tenant_name=tenant.display_name,
        industry=tenant.industry,
        as_of=tenant.warehouse.as_of,
        tables=len(view.tables),
        model=_model(services),
    )


def _model(services: Services) -> ModelOut:
    provider = services.settings.llm_provider
    return ModelOut(
        provider=provider,
        simulated=provider == "mock",
        fast=services.models.tier(provider, "fast").model,
        frontier=services.models.tier(provider, "frontier").model,
    )


def _linking(services: Services) -> LinkingOut:
    embedder, reranker = services.linker.names
    return LinkingOut(embedder=embedder, reranker=reranker)


def _verified(item: VerifiedQuery, tenant: TenantModel, altered: bool) -> VerifiedOut:
    names = set(VerifiedOut.model_fields) - {"approved_at", "changed_since", "altered"}
    return VerifiedOut(
        **{name: getattr(item, name) for name in names},
        approved_at=item.approved_at.isoformat(),
        changed_since=changed_since(item, tenant),
        altered=altered,
    )


def _line(content: dict[str, Any]) -> str:
    return json.dumps(content, ensure_ascii=False) + "\n"


# -- errors ----------------------------------------------------------------------------------------------------------------


def _error(status: int, code: str, message: str, details: dict[str, Any] | None = None) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message, details=details or {}))
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse(body.model_dump(mode="json"), status_code=status, headers=headers)


async def _on_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, MetricPilotError)
    if exc.http_status >= 500:
        logger.error("%s: %s", exc.code, exc.message)
        message = exc.message if exc.code in _SAFE_TO_SAY else _OUR_FAULT
        return _error(exc.http_status, exc.code, message)
    return _error(exc.http_status, exc.code, exc.message, exc.details)


async def _on_invalid_request(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    found = [(".".join(str(part) for part in item["loc"][1:]), item["msg"]) for item in exc.errors()]
    message = "; ".join(f"{where}: {what}" if where else what for where, what in found)
    return _error(422, "validation_failed", message)


async def _on_http_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, HTTPException)
    codes = {404: "not_found", 405: "method_not_allowed"}
    return _error(exc.status_code, codes.get(exc.status_code, "http_error"), str(exc.detail))


class _LastResort:
    """A bug still answers with JSON, and inside the CORS headers, so that a browser can show what happened."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started = False

        async def watched(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self._app(scope, receive, watched)
        except Exception:
            if started:
                raise
            logger.exception("%s %s failed", scope["method"], scope["path"])
            await _error(500, "internal_error", _OUR_FAULT)(scope, receive, send)
