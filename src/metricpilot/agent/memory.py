"""Verified queries: SQL that a named person approved for a question.

What is stored is the SQL as it was written, before any tenant filter or limit. Each use goes through the sandbox
again with the rights of whoever asks, so an approval never widens what anybody can see. A query that was edited in the
database is not the one that was approved, and is not used (`governance.verify.check_approvals`).

A verified query names the definitions it was approved under, by hash. When one of them changes, the query goes stale:
it is still listed, but no question gets to use it until somebody approves it again.
"""

from __future__ import annotations

from collections.abc import Sequence

from metricpilot.core.auth import Principal
from metricpilot.core.clock import utcnow
from metricpilot.core.errors import AuthorizationError, ConflictError, NotFoundError, ValidationFailure
from metricpilot.core.jsonutil import new_id
from metricpilot.governance.disclosure import discloses, readable
from metricpilot.governance.models import QueryRun, VerifiedQuery
from metricpilot.governance.store import Entry, Store, plain
from metricpilot.semantic.access import AccessView
from metricpilot.semantic.config import TenantModel
from metricpilot.semantic.linker import Exemplar
from metricpilot.sql.engine import WarehouseEngine
from metricpilot.sql.resultset import apply_k_anonymity
from metricpilot.sql.sandbox import GovernedQuery, SqlSandbox
from metricpilot.sql.verdict import Verdict


def dependencies(tenant: TenantModel, verdict: Verdict) -> dict[str, str]:
    """Every definition the query rests on, and what it says today."""
    found = {f"kpi:{item.name}": tenant.definition_hash("kpi", item.name) for item in verdict.metrics}
    found |= {f"table:{name}": tenant.definition_hash("table", name) for name in verdict.tables}
    return {name: value for name, value in sorted(found.items()) if value is not None}


def changed_since(item: VerifiedQuery, tenant: TenantModel) -> list[str]:
    """The definitions that are different now, or gone. Empty: the approval still stands."""
    changed: list[str] = []
    for name, before in item.dependencies.items():
        kind, _, subject = name.partition(":")
        if tenant.definition_hash("kpi" if kind == "kpi" else "table", subject) != before:
            changed.append(name)
    return changed


def usable(items: Sequence[VerifiedQuery], view: AccessView) -> list[VerifiedQuery]:
    """Those that may help to answer this person: approved, still valid, and about data they may read anyway."""
    return [item for item in items if readable(item, view) and not changed_since(item, view.tenant)]


def stale(items: Sequence[VerifiedQuery], view: AccessView) -> list[VerifiedQuery]:
    """Those that would have helped before a definition changed."""
    return [item for item in items if readable(item, view) and changed_since(item, view.tenant)]


def exemplars(items: Sequence[VerifiedQuery]) -> list[Exemplar]:
    return [Exemplar(item.id, item.question, tuple(item.tables)) for item in items]


def same_question(question: str, items: Sequence[VerifiedQuery], tenant: TenantModel) -> VerifiedQuery | None:
    """The approved answer to exactly this question. "Last month" means another month on another day, so an answer
    approved on an earlier data date only serves as an example."""
    asked = plain(question)
    for item in items:
        if plain(item.question) == asked and item.as_of == tenant.warehouse.as_of:
            return item
    return None


class VerifiedQueries:
    """The approval gate."""

    def __init__(self, store: Store, engine: WarehouseEngine) -> None:
        self._store = store
        self._engine = engine

    async def approve(
        self, view: AccessView, run_id: str, *, sql: str | None = None, note: str = ""
    ) -> VerifiedQuery:
        """The SQL is checked and run again as the approver, whether they changed it or not."""
        who = view.principal
        _require(who)
        run = await self._store.run(who.tenant_id, run_id)
        level = discloses(view.tenant, who, run)
        if level is None:
            raise NotFoundError("there is no such run")
        if not self._store.sealer.holds(run):
            raise ConflictError(
                "The record of this run was changed after it was written. It cannot be approved."
            )
        self._check_run(run, readable=level in ("full", "result"))
        original = run.generated_sql or ""
        text = (sql or original).strip()
        verdict, fingerprint = await self._run_as(view, text)
        item = VerifiedQuery(
            id=new_id("vq"),
            tenant_id=who.tenant_id,
            question=run.question,
            sql=text,
            note=note.strip(),
            edited=text != original.strip(),
            source_run_id=run.id,
            asked_by=run.user_id,
            approved_by=who.user_id,
            approved_role=who.role,
            approved_at=utcnow(),
            metrics=[use.name for use in verdict.metrics],
            tables=verdict.tables,
            columns=verdict.columns,
            dependencies=dependencies(view.tenant, verdict),
            config_fingerprint=view.tenant.fingerprint,
            as_of=view.tenant.warehouse.as_of,
            result_hash=fingerprint,
            status="active",
            retired_by=None,
            retired_at=None,
        )
        entry = Entry.by(
            who, "verified_query.approved", "verified_query", item.id, run_id=run.id, edited=item.edited
        )
        return await self._store.add_verified(item, entry)

    async def retire(self, who: Principal, query_id: str) -> VerifiedQuery:
        _require(who)
        entry = Entry.by(who, "verified_query.retired", "verified_query", query_id)
        return await self._store.retire_verified(query_id, entry)

    @staticmethod
    def _check_run(run: QueryRun, *, readable: bool) -> None:
        if not readable:
            raise AuthorizationError(
                "This run read data that your role cannot see, so you cannot vouch for it."
            )
        if run.status != "COMPLETED":
            raise ConflictError("Only a completed run can be verified.")
        if run.revealed:
            raise ConflictError("A run that opened restricted data for one purpose cannot become a template.")

    async def _run_as(self, view: AccessView, sql: str) -> tuple[Verdict, str]:
        verdict = SqlSandbox(view, self._engine.dialect).check(sql)
        if verdict.status != "allowed":
            raise ValidationFailure(
                " ".join(item.message for item in verdict.violations), details={"codes": verdict.codes}
            )
        result = (
            await self._engine.run(GovernedQuery.from_verdict(verdict, view, self._engine.dialect))
        ).result
        if verdict.k_anonymity is not None:
            result = apply_k_anonymity(result, verdict.k_anonymity)
        return verdict, result.fingerprint


def _require(who: Principal) -> None:
    if not who.has("approve_verified_queries"):
        raise AuthorizationError("Your role cannot approve or retire verified queries.")
