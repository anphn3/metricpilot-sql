"""One question, from the words to the rows.

    SCHEMA_LINK -> PLAN_SQL -> AST_VALIDATE -> EXECUTE -> K_ANONYMITY_CHECK -> CHART_SPEC -> COMPLETED
                      ^             |             |
                      +-- SELF_HEAL +-------------+            BLOCKED, FAILED from anywhere

Every step is stored, sealed, before the next one starts, so a crash leaves a readable trace. BLOCKED means a rule
said no: security, a policy, the privacy guard, the cost guard, or a question these tables cannot answer. FAILED means
something broke, or three attempts were not enough.

The model writes SQL and one sentence about it. It never sees a row, and no number in an answer comes from it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

from metricpilot.agent import memory
from metricpilot.agent.charts import recommend
from metricpilot.agent.columns import describe_columns
from metricpilot.agent.prompt import (
    ANSWER_SCHEMA,
    Attempt,
    ModelAnswer,
    prompt_version,
    raw_schema,
    read_answer,
    semantic_schema,
    system_prompt,
    user_prompt,
)
from metricpilot.agent.router import Route, choose
from metricpilot.agent.summary import compose
from metricpilot.core.auth import Principal
from metricpilot.core.clock import utcnow
from metricpilot.core.errors import (
    AuthorizationError,
    LLMBudgetExceededError,
    LLMError,
    LLMOutputError,
    MetricPilotError,
    ValidationFailure,
    WarehouseError,
)
from metricpilot.core.jsonutil import new_id
from metricpilot.governance.models import QueryRun, RunStep, VerifiedQuery
from metricpilot.governance.store import Entry, RunRecorder, StepStatus, Store
from metricpilot.governance.verify import check_approvals
from metricpilot.llm.base import (
    LLMClient,
    LLMRequest,
    LLMResponse,
    ModelDeclinedError,
    Tier,
    UnusableAnswerError,
)
from metricpilot.semantic.access import AccessView
from metricpilot.semantic.config import TenantRegistry
from metricpilot.semantic.linker import LinkedSchema, SchemaLinker
from metricpilot.sql.engine import WarehouseEngine
from metricpilot.sql.resultset import ResultSet, apply_k_anonymity
from metricpilot.sql.sandbox import GovernedQuery, SqlSandbox
from metricpilot.sql.verdict import Verdict

logger = logging.getLogger(__name__)

State = Literal[
    "SCHEMA_LINK",
    "PLAN_SQL",
    "AST_VALIDATE",
    "EXECUTE",
    "SELF_HEAL",
    "K_ANONYMITY_CHECK",
    "CHART_SPEC",
    "DONE",
]
MAX_QUESTION = 2000
NOTHING_FOUND = (
    "The query found no rows. Check the codes, names and dates in its conditions. "
    "If an empty answer is right, send the same SQL again."
)
StepListener = Callable[[RunStep], None]


@dataclass(frozen=True)
class Arm:
    """How much of the pipeline a run uses. The service always runs everything; the benchmark switches parts off."""

    semantic: bool = True
    repairs: int = 2
    tier: Tier | None = None  # None: the router decides


EVERYTHING = Arm()


class _End(Exception):
    """The run stops here without an answer."""

    def __init__(self, status: Literal["BLOCKED", "FAILED"], code: str, message: str, **more: Any) -> None:
        super().__init__(message)
        self.status: Literal["BLOCKED", "FAILED"] = status
        self.code = code
        self.message = message
        self.more = more


@dataclass
class _Note:
    """What a step leaves in the trace."""

    title: str = ""
    status: StepStatus = "ok"
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class _Try:
    sql: str
    answer: ModelAnswer
    verdict: Verdict


class Copilot:
    def __init__(
        self,
        registry: TenantRegistry,
        engine: WarehouseEngine,
        linker: SchemaLinker,
        llm: LLMClient,
        store: Store,
        *,
        arm: Arm = EVERYTHING,
    ) -> None:
        self.registry = registry
        self.engine = engine
        self.linker = linker
        self.llm = llm
        self.store = store
        self.arm = arm
        self._warehouse_fingerprint: str | None = None

    async def ask(
        self,
        who: Principal,
        question: str,
        *,
        reveal: bool = False,
        purpose: str | None = None,
        listener: StepListener | None = None,
    ) -> QueryRun:
        """Runs to the end whatever happens: a rule that says no or a broken warehouse is a result, not an error."""
        question = " ".join(question.split())
        if not question or len(question) > MAX_QUESTION:
            raise ValidationFailure(f"A question has between 1 and {MAX_QUESTION} characters.")
        purpose = (purpose or "").strip() or None
        if reveal and not who.has("reveal_pii"):
            raise AuthorizationError("Your role cannot open restricted data.")
        if reveal and purpose is None:
            raise ValidationFailure(
                "Say what you need the restricted data for. It goes into the audit trail."
            )
        tenant = self.registry.get(who.tenant_id)
        view = AccessView(tenant, who, reveal=reveal)
        run = QueryRun(
            id=new_id("run"), tenant_id=who.tenant_id, user_id=who.user_id, role=who.role, question=question,
            verified_query_id=None, revealed=reveal, purpose=purpose if reveal else None, status="RUNNING",
            created_at=utcnow(), finished_at=None, config_fingerprint=tenant.fingerprint,
            warehouse_fingerprint=await self._warehouse(), attempts=0, generated_sql=None, governed_sql=None,
            executed_sql=None, verdict=None, tables=[], columns=[], result=None, result_hash=None, row_count=0,
            answer=None, stop=None, provider=self.llm.provider, models=[], input_tokens=0, output_tokens=0,
            cost_usd=0.0, model_ms=0.0, latency_ms=0.0, step_count=0, steps_head=None, seal="",
        )  # fmt: skip
        recorder = await self.store.open_run(run)
        if reveal:
            await self.store.record(
                Entry.by(who, "access.restricted_data_opened", "run", run.id, purpose=purpose)
            )
        return await _Run(self, view, recorder, question, listener).go()

    async def _warehouse(self) -> str:
        if self._warehouse_fingerprint is None:
            try:
                self._warehouse_fingerprint = await self.engine.ping()
            except WarehouseError:
                return "unavailable"  # the run will say so when it gets there
        return self._warehouse_fingerprint


class _Run:
    def __init__(
        self,
        copilot: Copilot,
        view: AccessView,
        recorder: RunRecorder,
        question: str,
        listener: StepListener | None,
    ) -> None:
        self.copilot, self.view, self.recorder, self.question = copilot, view, recorder, question
        self.arm = copilot.arm
        self.sandbox = SqlSandbox(view, copilot.engine.dialect)
        self.listener = listener
        self.begun = time.perf_counter()

        self.attempt = 1
        self.attempts: list[Attempt] = []  # what the model gets to see of its earlier tries
        self.cause = ""  # of the next repair
        self.problems: list[str] = []
        self.refusal: _End | None = None  # of the last attempt, if a policy said no to it
        self.fallback: _Try | None = None  # ran or would have run, but was sent back for something better
        self.settled = False  # no more advice: the model insists, or there is no attempt left

        self.verified: list[VerifiedQuery] = []
        self.replayed: VerifiedQuery | None = None
        self.linked: LinkedSchema | None = None
        self.sql = ""
        self.answer = ModelAnswer()
        self.verdict: Verdict | None = None
        self.result: ResultSet | None = None
        self.composed: dict[str, Any] | None = None
        self.responses: list[LLMResponse] = []

    # -- the loop ------------------------------------------------------------------------------------------------------

    async def go(self) -> QueryRun:
        steps = {
            "SCHEMA_LINK": self._schema_link,
            "PLAN_SQL": self._plan_sql,
            "AST_VALIDATE": self._ast_validate,
            "EXECUTE": self._execute,
            "SELF_HEAL": self._self_heal,
            "K_ANONYMITY_CHECK": self._k_anonymity_check,
            "CHART_SPEC": self._chart_spec,
        }
        state: State = "SCHEMA_LINK"
        try:
            while state != "DONE":
                state = await steps[state]()
        except _End as end:
            stop = {"stage": state, "code": end.code, "message": end.message, **end.more}
            return await self._finish(end.status, stop)
        except (
            Exception
        ) as exc:  # a bug, or a broken disk: the person still gets an answer, and the trace an end
            logger.exception("run %s failed in %s", self.recorder.run.id, state)
            code = exc.code if isinstance(exc, MetricPilotError) else "internal_error"
            stop = {"stage": state, "code": code, "message": "Something went wrong on our side."}
            return await self._finish("FAILED", stop)
        return await self._finish("COMPLETED", None)

    def _elapsed_ms(self) -> float:
        return (time.perf_counter() - self.begun) * 1000

    @asynccontextmanager
    async def _step(self, state: State) -> AsyncIterator[_Note]:
        started = self._elapsed_ms()
        note = _Note()
        try:
            yield note
        except _End as end:
            note.status = "blocked" if end.status == "BLOCKED" else "failed"
            note.title = end.message
            raise
        except Exception:
            note.status, note.title = "failed", "This step broke."
            raise
        finally:
            step = await self.recorder.step(
                state,
                attempt=self.attempt,
                status=note.status,
                title=note.title,
                offset_ms=started,
                latency_ms=self._elapsed_ms() - started,
                detail=note.detail,
            )
            if self.listener is not None:
                self.listener(step)

    def _send_back(self, cause: str, problems: list[str], otherwise: _End) -> State:
        """Another attempt if there is one left. If not, an earlier query that did run is better than none."""
        self.refusal = otherwise if cause == "refused" else None
        if self.attempt <= self.arm.repairs:
            self.cause, self.problems = cause, problems
            return "SELF_HEAL"
        if self.fallback is not None:
            return self._settle_for(self.fallback)
        raise otherwise

    def _settle_for(self, earlier: _Try) -> State:
        self.sql, self.answer, self.verdict = earlier.sql, earlier.answer, earlier.verdict
        self.fallback, self.settled = None, True
        return "EXECUTE"

    # -- states --------------------------------------------------------------------------------------------------------

    async def _schema_link(self) -> State:
        async with self._step("SCHEMA_LINK") as note:
            tenant = self.view.tenant
            if not self.arm.semantic:
                note.title = f"All {len(self.view.tables)} readable tables, names and types only"
                note.detail = {"tables": [{"name": name, "via": "all"} for name in self.view.tables]}
                return "PLAN_SQL"
            approved = await check_approvals(self.copilot.store, tenant.tenant_id)
            self.verified = memory.usable(approved.genuine, self.view)
            if not self.view.reveal:
                self.replayed = memory.same_question(self.question, self.verified, tenant)
            linked = await asyncio.to_thread(
                self.copilot.linker.link, self.question, self.view, memory.exemplars(self.verified)
            )
            self.linked = linked
            metrics = [self.view.kpis[name].label for name in linked.kpis]
            note.title = f"{len(linked.tables)} tables" + (
                f", metrics: {', '.join(metrics)}" if metrics else ""
            )
            note.detail = {
                "kpis": linked.kpis,
                "tables": [
                    {"name": table.name, "via": table.via, "columns": table.columns}
                    for table in linked.tables
                ],
                "joins": [join.condition for join in linked.joins],
                "verified_examples": linked.examples,
                "hits": [hit.model_dump() for hit in linked.hits],
                "embedder": linked.embedder,
                "reranker": linked.reranker,
                "stale_verified_queries": len(approved.genuine) - len(self.verified),
                "altered_verified_queries": len(approved.altered) + approved.unreadable,
            }
        return "PLAN_SQL"

    async def _plan_sql(self) -> State:
        async with self._step("PLAN_SQL") as note:
            if self.replayed is not None and self.attempt == 1:
                item = self.replayed
                self.sql = item.sql
                self.answer = ModelAnswer(sql=item.sql, metrics=item.metrics)
                note.title = (
                    f"Uses the query that {item.approved_by} approved for this question. No model call."
                )
                note.detail = {
                    "verified_query_id": item.id,
                    "approved_by": item.approved_by,
                    "approved_at": item.approved_at,
                    "sql": item.sql,
                }
                return "AST_VALIDATE"
            route = self._route()
            system = system_prompt(self.arm.semantic)
            prompt = user_prompt(self._schema(), self.question, self.attempts)
            note.detail = {
                "tier": route.tier,
                "route": route.reasons,
                "prompt": prompt,
                "system_prompt": prompt_version(system),
            }
            try:
                self.answer = await self._ask_model(route, system, prompt, note)
            except LLMOutputError as exc:
                note.status, note.title = "retry", exc.message
                self.sql = ""
                return self._send_back("answer", [exc.message], _End("FAILED", exc.code, exc.message))
            if self.answer.cannot_answer and not self.answer.sql:
                note.detail["cannot_answer"] = self.answer.cannot_answer
                if self.fallback is not None:  # it was only asked for something better
                    note.title = "Knows nothing better, so the earlier query stands"
                    return self._settle_for(self.fallback)
                if self.refusal is not None:  # the model knows no other way, so the refusal is the reason
                    raise self.refusal
                message = "This cannot be answered from the tables you have access to."
                raise _End("BLOCKED", "not_answerable", message, model_note=self.answer.cannot_answer)
            self.sql = self.answer.sql
            note.title = self.answer.approach or "Wrote a query"
        return "AST_VALIDATE"

    def _route(self) -> Route:
        if self.arm.tier is not None:
            return Route(self.arm.tier, ["fixed for this comparison"])
        return choose(self.view.tenant.router, self.question, self.linked, self.attempt)

    def _schema(self) -> dict[str, Any]:
        if self.linked is None:
            return raw_schema(self.view)
        by_id = {item.id: item for item in self.verified}
        examples = [(by_id[name].question, by_id[name].sql) for name in self.linked.examples]
        return semantic_schema(self.view, self.linked, examples)

    async def _ask_model(self, route: Route, system: str, prompt: str, note: _Note) -> ModelAnswer:
        request = LLMRequest(
            task="plan_sql" if self.attempt == 1 else "repair_sql",
            tier=route.tier,
            system=system,
            prompt=prompt,
            json_schema=ANSWER_SCHEMA,
            run_id=self.recorder.run.id,
        )
        try:
            response = await self.copilot.llm.complete(request)
        except UnusableAnswerError as exc:
            self._count(exc.response, note)
            message = (
                "The model declined this question."
                if isinstance(exc, ModelDeclinedError)
                else "The model did not give a usable answer."
            )
            raise _End("FAILED", exc.code, message) from exc
        except LLMBudgetExceededError as exc:
            note.detail["error"] = exc.message
            raise _End("FAILED", exc.code, "The spending limit for model calls is reached.") from exc
        except LLMError as exc:
            note.detail["error"] = exc.message
            raise _End("FAILED", exc.code, "The language model did not answer.") from exc
        self._count(response, note)
        answer = read_answer(response.text)
        note.detail |= answer.model_dump()
        return answer

    def _count(self, response: LLMResponse, note: _Note) -> None:
        self.responses.append(response)
        note.detail |= {
            "provider": response.provider,
            "model": response.model,
            "simulated": response.simulated,
            "fallback_used": response.fallback_used,
            "stop_reason": response.stop_reason,
            "model_ms": response.latency_ms,
            "cost_usd": response.cost_usd,
            **response.usage.model_dump(),
        }

    async def _ast_validate(self) -> State:
        async with self._step("AST_VALIDATE") as note:
            verdict = await asyncio.to_thread(
                self.sandbox.check, self.sql, advise=self.arm.semantic, metrics=self.answer.metrics
            )
            self.verdict = verdict
            note.detail = {
                "sql": self.sql,
                "status": verdict.status,
                "violations": [item.model_dump() for item in verdict.violations],
                "advice": [item.model_dump() for item in verdict.advice],
                "rewrites": [item.model_dump() for item in verdict.rewrites],
                "k_anonymity": verdict.k_anonymity.model_dump() if verdict.k_anonymity else None,
                "governed_sql": verdict.governed_sql,
            }
            if verdict.status != "allowed":
                messages = [item.message for item in verdict.violations]
                blocked = verdict.status == "blocked"
                end = _End(
                    "BLOCKED" if blocked else "FAILED", verdict.codes[0], messages[0], codes=verdict.codes
                )
                if verdict.final:
                    raise end
                note.status, note.title = "retry", messages[0]
                return self._send_back("refused" if blocked else "invalid", messages, end)
            insists = bool(self.attempts) and _same(self.attempts[-1].sql, self.sql)
            if verdict.advice and not self.settled and not insists and self.attempt <= self.arm.repairs:
                messages = [item.message for item in verdict.advice]
                note.status, note.title = "retry", messages[0]
                self.fallback = self.fallback or _Try(self.sql, self.answer, verdict)
                self.cause, self.problems = "definition", messages
                return "SELF_HEAL"
            changes = len(verdict.rewrites)
            note.title = f"Allowed, with {changes} change{'' if changes == 1 else 's'} by the guard"
        return "EXECUTE"

    async def _execute(self) -> State:
        async with self._step("EXECUTE") as note:
            assert self.verdict is not None
            query = GovernedQuery.from_verdict(self.verdict, self.view, self.copilot.engine.dialect)
            note.detail = {"dialect": query.dialect, "sql": query.sql}
            try:
                execution = await self.copilot.engine.run(query)
            except WarehouseError as exc:
                kind = str(exc.details.get("kind", exc.code))
                note.detail |= {"error": exc.message, "kind": kind}
                too_much = kind == "too_expensive" or exc.code == "statement_timeout"
                end = _End("BLOCKED" if too_much else "FAILED", kind if too_much else exc.code, exc.message)
                if not exc.repairable:
                    raise end from exc
                note.status, note.title = "retry", exc.message
                return self._send_back("warehouse", [exc.message], end)
            found = execution.result
            cut = self.verdict.limit_added and len(found.rows) == self.verdict.row_limit
            self.result = found.model_copy(update={"truncated": cut})
            rows = len(found.rows)
            # Only sizes. The rows themselves have not passed the privacy guard yet.
            note.detail |= {
                "rows": rows,
                "plan_rows": execution.plan_rows,
                "warehouse_ms": round(execution.elapsed_ms, 3),
                "truncated": cut,
            }
            note.title = f"{rows} row{'' if rows == 1 else 's'} in {execution.elapsed_ms:.0f} ms"
            asked = any(NOTHING_FOUND in attempt.problems for attempt in self.attempts)
            if _is_empty(found) and not asked and not self.settled and self.attempt <= self.arm.repairs:
                note.status, note.title = "retry", "The query found nothing. Asks the model to check it once."
                self.fallback = _Try(self.sql, self.answer, self.verdict)
                self.cause, self.problems = "empty", [NOTHING_FOUND]
                return "SELF_HEAL"
        return "K_ANONYMITY_CHECK"

    async def _self_heal(self) -> State:
        async with self._step("SELF_HEAL") as note:
            note.title = f"Sends the query back to the model ({_CAUSES[self.cause]})"
            note.detail = {"cause": self.cause, "sql": self.sql, "problems": self.problems}
            self.attempts.append(Attempt(sql=self.sql, problems=self.problems))
        self.attempt += 1
        return "PLAN_SQL"

    async def _k_anonymity_check(self) -> State:
        async with self._step("K_ANONYMITY_CHECK") as note:
            assert self.verdict is not None
            assert self.result is not None
            rules, plan = self.view.tenant.k_anonymity, self.verdict.k_anonymity
            if plan is None:
                note.detail = {"configured": rules is not None, "applied": False}
                note.title = (
                    "This warehouse has no small-group rule"
                    if rules is None
                    else "Small groups were opened for a stated purpose"
                    if self.view.reveal
                    else "Nothing in this result counts people"
                )
                return "CHART_SPEC"
            self.result = apply_k_anonymity(self.result, plan)
            suppression = self.result.suppression
            assert suppression is not None
            note.detail = {"configured": True, **suppression.model_dump(), "applied": suppression.applied}
            withheld = suppression.masked_cells + suppression.complementary_cells
            if suppression.applied:
                what = [f"{withheld} value{'' if withheld == 1 else 's'}"] if withheld else []
                if suppression.withheld_rows:
                    what.append(
                        f"{suppression.withheld_rows} row{'' if suppression.withheld_rows == 1 else 's'}"
                    )
                note.title = f"Withheld {' and '.join(what)}: fewer than {plan.threshold} {plan.label}"
            else:
                note.title = f"No group with fewer than {plan.threshold} {plan.label}"
        return "CHART_SPEC"

    async def _chart_spec(self) -> State:
        async with self._step("CHART_SPEC") as note:
            assert self.verdict is not None
            assert self.result is not None
            columns = describe_columns(self.result, self.verdict, self.view, self.sql)
            chart = recommend(self.result)
            answer = compose(
                self.result,
                self.verdict,
                self.view,
                columns,
                chart,
                sql=self.sql,
                approach=self.answer.approach,
            )
            self.composed = answer.model_dump(mode="json")
            note.title = f"{_CHARTS[chart.kind]}: {chart.reason}"
            note.detail = {"chart": chart.model_dump(), "headline": answer.headline}
        return "DONE"

    # -- the end -------------------------------------------------------------------------------------------------------

    async def _finish(
        self, status: Literal["COMPLETED", "BLOCKED", "FAILED"], stop: dict[str, Any] | None
    ) -> QueryRun:
        done = status == "COMPLETED"
        verdict, result = self.verdict, self.result if done else None
        action = {"COMPLETED": "run.completed", "BLOCKED": "run.blocked", "FAILED": "run.failed"}[status]
        code = {"code": stop["code"]} if stop else {}
        entry = Entry.by(self.view.principal, action, "run", self.recorder.run.id, **code)
        return await self.recorder.finish(
            status,
            entry,
            verified_query_id=self.replayed.id if self.replayed and self.attempt == 1 else None,
            attempts=self.attempt,
            generated_sql=self.sql or None,
            governed_sql=verdict.governed_sql if verdict else None,
            executed_sql=verdict.executable_sql if verdict and done else None,
            verdict=verdict.model_dump(mode="json") if verdict else None,
            tables=verdict.tables if verdict else [],
            columns=verdict.columns if verdict else [],
            result=result.model_dump(mode="json") if result else None,
            result_hash=result.digest if result else None,
            row_count=len(result.rows) if result else 0,
            answer=self.composed if done else None,
            stop=stop,
            models=list(dict.fromkeys(item.model for item in self.responses)),
            input_tokens=sum(item.usage.input_tokens for item in self.responses),
            output_tokens=sum(item.usage.output_tokens for item in self.responses),
            cost_usd=round(sum(item.cost_usd for item in self.responses), 8),
            model_ms=round(sum(item.latency_ms for item in self.responses), 3),
            latency_ms=round(self._elapsed_ms(), 3),
        )


_CAUSES = {
    "answer": "no usable answer",
    "refused": "refused by the guard",
    "invalid": "cannot run as written",
    "definition": "ignores a definition",
    "warehouse": "database error",
    "empty": "empty result",
}
_CHARTS = {
    "kpi_card": "One number",
    "line": "Line chart",
    "bar": "Bar chart",
    "grouped_bar": "Grouped bars",
    "table": "Table",
}


def _same(first: str, second: str) -> bool:
    return " ".join(first.split()).rstrip("; ") == " ".join(second.split()).rstrip("; ")


def _is_empty(result: ResultSet) -> bool:
    """No row, or the single row of nulls that an aggregate gives when nothing matched."""
    return not result.rows or (len(result.rows) == 1 and all(cell is None for cell in result.rows[0]))
