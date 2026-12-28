"""Shared fixtures. The warehouse is seeded once, before any worker starts; everything else is built per test."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from metricpilot.agent.workflow import EVERYTHING, Arm, Copilot
from metricpilot.api.app import create_app
from metricpilot.core.auth import Principal, principal_for
from metricpilot.governance.models import QueryRun
from metricpilot.governance.seal import Sealer
from metricpilot.governance.store import Store
from metricpilot.governance.verify import verify_run
from metricpilot.llm.base import LLMClient, LLMRequest, LLMResponse, LLMUsage
from metricpilot.llm.catalog import ModelCatalog
from metricpilot.llm.mock.client import MockLLM
from metricpilot.semantic.access import AccessView
from metricpilot.semantic.config import TenantRegistry
from metricpilot.semantic.embeddings import HashingEmbedder
from metricpilot.semantic.linker import SchemaLinker
from metricpilot.semantic.rerank import KeywordReranker
from metricpilot.services import Services
from metricpilot.settings import PROJECT_ROOT, Settings
from metricpilot.sql.engine import DuckDBEngine, Execution, WarehouseEngine
from metricpilot.sql.resultset import ResultSet, apply_k_anonymity
from metricpilot.sql.sandbox import GovernedQuery, SqlSandbox
from metricpilot.sql.verdict import Verdict
from scripts.seed_warehouses import seed_duckdb

WAREHOUSE = PROJECT_ROOT / "data" / "warehouse.duckdb"
SAAS, HOSPITAL = "saas-analytics", "hospital-ops"


def pytest_configure(config: pytest.Config) -> None:
    if not hasattr(config, "workerinput"):  # the controller, or the only process
        seed_duckdb(WAREHOUSE)


@cache
def load_registry() -> TenantRegistry:
    return TenantRegistry.load(PROJECT_ROOT / "configs" / "tenants")


def view_of(user_id: str, *, reveal: bool = False) -> AccessView:
    """The people of both demo tenants have different names, so a name is enough."""
    for tenant in load_registry():
        if tenant.user(user_id):
            return AccessView(tenant, principal_for(tenant, user_id), reveal)
    raise LookupError(user_id)


@pytest.fixture(scope="session")
def registry() -> TenantRegistry:
    return load_registry()


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, metricpilot_env="test")


@pytest.fixture
async def engine() -> AsyncIterator[DuckDBEngine]:
    engine = DuckDBEngine(WAREHOUSE)
    yield engine
    await engine.close()


class Desk:
    """One reader at the governed warehouse: check a statement, or check and run it."""

    def __init__(self, engine: DuckDBEngine, view: AccessView) -> None:
        self.engine, self.view = engine, view
        self.sandbox = SqlSandbox(view, engine.dialect)

    def check(self, sql: str) -> Verdict:
        return self.sandbox.check(sql)

    async def execute(self, sql: str) -> tuple[Verdict, Execution]:
        verdict = self.check(sql)
        assert verdict.status == "allowed", verdict.violations
        return verdict, await self.engine.run(
            GovernedQuery.from_verdict(verdict, self.view, self.engine.dialect)
        )

    async def ask(self, sql: str) -> ResultSet:
        verdict, execution = await self.execute(sql)
        if verdict.k_anonymity is None:
            return execution.result
        return apply_k_anonymity(execution.result, verdict.k_anonymity)


@pytest.fixture
def desk(engine: DuckDBEngine) -> Callable[..., Desk]:
    def open_desk(user_id: str, *, reveal: bool = False) -> Desk:
        return Desk(engine, view_of(user_id, reveal=reveal))

    return open_desk


# -- the agent -----------------------------------------------------------------------------------------------------------


class ScriptedLLM:
    """Gives the answers it was told to give, in order, and keeps what it was asked."""

    provider = "scripted"

    def __init__(self, *answers: str | dict[str, Any] | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        answer = self.answers.pop(0)  # an IndexError means: the workflow asked more often than it may
        if isinstance(answer, Exception):
            raise answer
        body = {"approach": "", "metrics": [], "sql": "", "cannot_answer": ""}
        body |= {"sql": answer} if isinstance(answer, str) else answer
        return LLMResponse(
            text=json.dumps(body), provider=self.provider, model="scripted-1", tier=request.tier,
            usage=LLMUsage(input_tokens=1000, output_tokens=100), latency_ms=5.0, cost_usd=0.001, stop_reason="end",
            simulated=True,
        )  # fmt: skip

    async def close(self) -> None:
        return None


@cache
def model_catalog() -> ModelCatalog:
    return ModelCatalog.load(PROJECT_ROOT / "configs" / "models.yaml")


@cache
def hashing_linker() -> SchemaLinker:
    return SchemaLinker(HashingEmbedder(), KeywordReranker())


def principal(user_id: str) -> Principal:
    return view_of(user_id).principal


class Office:
    """The whole pipeline on its own control-plane database."""

    def __init__(self, engine: WarehouseEngine, store: Store) -> None:
        self.engine, self.store = engine, store
        self.registry = load_registry()

    def copilot(self, llm: LLMClient | None = None, *, arm: Arm = EVERYTHING) -> Copilot:
        model = llm or MockLLM(model_catalog())
        return Copilot(self.registry, self.engine, hashing_linker(), model, self.store, arm=arm)

    async def ask(
        self, user_id: str, question: str, *answers: str | dict[str, Any] | Exception, **more: Any
    ) -> QueryRun:
        """With answers: the model is scripted. Without: the offline model answers. The seals are checked each time."""
        self.llm = ScriptedLLM(*answers) if answers else None
        run = await self.copilot(self.llm).ask(principal(user_id), question, **more)
        report, _ = await verify_run(self.store, run.tenant_id, run.id)
        assert report.status == "intact", report.findings
        return run

    async def trace(self, run: QueryRun) -> list[tuple[str, str]]:
        return [(step.state, step.status) for step in await self.store.steps(run.id)]


# -- the service over HTTP -------------------------------------------------------------------------------------------------


class Client:
    def __init__(self, http: httpx.AsyncClient, app: FastAPI) -> None:
        self.http, self.app = http, app
        self.services: Services = app.state.services

    async def call(self, user: str, method: str, path: str, **more: Any) -> httpx.Response:
        tenant = next(tenant.tenant_id for tenant in self.services.registry if tenant.user(user))
        signed_in = await self.http.post("/api/v1/dev/token", json={"tenant_id": tenant, "user_id": user})
        headers = {"Authorization": f"Bearer {signed_in.json()['token']}"}
        return await self.http.request(method, f"/api/v1{path}", headers=headers, **more)

    async def ask(self, user: str, question: str, **more: Any) -> dict[str, Any]:
        response = await self.call(user, "POST", "/query", json={"question": question, **more})
        assert response.status_code == 200, response.text
        run: dict[str, Any] = response.json()
        return run


def settings_for(tmp_path: Path, **more: Any) -> Settings:
    """Files only: DuckDB for the warehouse, SQLite for the records."""
    more.setdefault("database_url", f"sqlite+aiosqlite:///{(tmp_path / 'api.db').as_posix()}")
    return Settings(_env_file=None, metricpilot_env="test", embedding_store_path=None, **more)


@asynccontextmanager
async def serving(settings: Settings) -> AsyncIterator[Client]:
    app = create_app(settings)
    transport = httpx.ASGITransport(app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://api") as http,
    ):
        yield Client(http, app)


@pytest.fixture
async def api(tmp_path: Path) -> AsyncIterator[Client]:
    async with serving(settings_for(tmp_path)) as client:
        yield client


@pytest.fixture
async def office(engine: DuckDBEngine, tmp_path: Path) -> AsyncIterator[Office]:
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'control.db'}", Sealer(b"a key for tests"))
    await store.create_schema()
    yield Office(engine, store)
    await store.close()
