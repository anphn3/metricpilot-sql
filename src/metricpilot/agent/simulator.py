"""What would change if a definition changed? Tried out on the real warehouse, then thrown away.

A change is one of two things: a metric's definition with another parameter or without one of its conditions, or a
column that goes away. It is applied to a copy of the tenant's model. Every number before and after comes from the
warehouse, through the same guard and with the rights of the person who asks.

Verified queries were written under the old definition. Each is rewritten to the new one, condition by condition, and
run both ways, so what is reported is the difference in its rows and not a guess from its text.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from contextlib import suppress
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlglot import exp

from metricpilot.agent.columns import ColumnInfo, describe_columns
from metricpilot.agent.memory import changed_since
from metricpilot.agent.summary import number
from metricpilot.core.errors import (
    AuthorizationError,
    NotFoundError,
    ValidationFailure,
    WarehouseError,
)
from metricpilot.governance.disclosure import readable
from metricpilot.governance.models import VerifiedQuery
from metricpilot.governance.store import Entry, Store
from metricpilot.governance.verify import check_approvals
from metricpilot.semantic.access import AccessView
from metricpilot.semantic.compiler import (
    CANONICAL_DIALECT,
    Period,
    compile_kpi,
    parse_fragment,
    references,
)
from metricpilot.semantic.config import Kpi, KpiParameter, Table, TenantModel, Unit
from metricpilot.sql.definition import carry_over, rename_column
from metricpilot.sql.engine import WarehouseEngine
from metricpilot.sql.resultset import Cell, ResultSet, apply_k_anonymity
from metricpilot.sql.sandbox import GovernedQuery, SqlSandbox
from metricpilot.sql.verdict import Verdict

# breaks: no longer runs. drifts: runs, with other numbers. review: a person has to look. unaffected: same rows.
Effect = Literal["breaks", "drifts", "review", "unaffected"]
MONTH = "month"
_GONE = "__gone"
MAX_ROWS = 50


class WhatIf(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric: str | None = Field(default=None, max_length=80)
    parameters: dict[str, int | float] = Field(default={}, max_length=20)
    without_filters: list[str] = Field(default=[], max_length=20)
    without_column: str | None = Field(default=None, max_length=160)  # table.column
    by: str | None = Field(default=None, max_length=80)  # a breakdown of the metric, or "month"


class DiffLine(BaseModel):
    op: Literal["same", "removed", "added"]
    text: str


class RowChange(BaseModel):
    group: list[Cell]
    column: str
    before: Cell
    after: Cell
    change: float | None  # None: one side is missing or withheld


class MetricImpact(BaseModel):
    name: str
    label: str
    unit: Unit
    better: Literal["up", "down", "neutral"]
    effect: Effect
    message: str
    before: Cell = None
    after: Cell = None
    change: float | None = None
    by: str | None = None
    columns: list[ColumnInfo] = []
    rows: list[RowChange] = []
    diff: list[DiffLine] = []


class QueryImpact(BaseModel):
    id: str
    question: str
    approved_by: str
    approved_at: datetime
    effect: Effect
    message: str
    needs_approval: bool  # the approval rests on a definition that is no longer the same
    columns: list[ColumnInfo] = []
    rows: list[RowChange] = []
    changed_rows: int = 0
    total_rows: int = 0
    diff: list[DiffLine] = []


class Simulation(BaseModel):
    change: list[str]
    metrics: list[MetricImpact]
    unaffected_metrics: int
    verified_queries: list[QueryImpact]
    hidden_queries: int  # verified queries about data this person cannot read
    fingerprint_before: str
    fingerprint_after: str
    elapsed_ms: float


class _Refused(Exception):
    """The guard or the warehouse does not run this query."""


class Simulator:
    def __init__(self, engine: WarehouseEngine, store: Store) -> None:
        self._engine = engine
        self._store = store

    async def run(self, view: AccessView, change: WhatIf) -> Simulation:
        who = view.principal
        if not who.has("run_simulator"):
            raise AuthorizationError("Your role cannot run simulations.")
        started = time.perf_counter()
        if change.without_column and (
            change.metric or change.parameters or change.without_filters or change.by
        ):
            raise ValidationFailure("Change a metric or drop a column, not both at once.")
        if change.without_column:
            words, candidate = _drop_column(view, change.without_column)
            metrics, others = await self._metrics_without(view, candidate, change.without_column)
            queries, hidden = await self._queries_without(view, candidate, change.without_column)
        else:
            kpi, changed, words = _change_metric(view, change)
            candidate = _with_kpi(view.tenant, changed)
            metrics = [await self._metric(view, _as(view, candidate), kpi, change.by)]
            others = len(view.kpis) - 1
            queries, hidden = await self._queries_under(view, candidate, kpi, change)
        detail = {"change": words, "metric": change.metric, "column": change.without_column}
        await self._store.record(Entry.by(who, "simulator.run", "semantic_layer", who.tenant_id, **detail))
        return Simulation(
            change=words,
            metrics=metrics,
            unaffected_metrics=others,
            verified_queries=queries,
            hidden_queries=hidden,
            fingerprint_before=view.tenant.fingerprint,
            fingerprint_after=candidate.fingerprint,
            elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
        )

    # -- metrics -------------------------------------------------------------------------------------------------------

    async def _metric(self, before: AccessView, after: AccessView, kpi: Kpi, by: str | None) -> MetricImpact:
        by = by or kpi.default_dimension
        changed = after.tenant.kpi(kpi.name)
        old_sql, new_sql = _compiled(kpi, before.tenant), _compiled(changed, after.tenant)
        impact = MetricImpact(
            name=kpi.name, label=kpi.label, unit=kpi.unit, better=kpi.better, effect="unaffected", by=by,
            message="The change makes no difference to this metric.", diff=sql_diff(old_sql, new_sql),
        )  # fmt: skip
        wanted = [self._run(before, old_sql), self._run(after, new_sql)]
        if by:
            wanted += [
                self._run(before, _compiled(kpi, before.tenant, by)),
                self._run(after, _compiled(changed, after.tenant, by)),
            ]
        try:
            results = await asyncio.gather(*wanted)
        except _Refused as reason:
            return impact.model_copy(update={"effect": "breaks", "message": str(reason)})
        impact.before, impact.after = _only(results[0][0]), _only(results[1][0])
        impact.change = _difference(impact.before, impact.after)
        drifts = results[0][0].fingerprint != results[1][0].fingerprint
        if by:
            (old, verdict), (new, _) = results[2:]
            impact.rows = compare(old, new)[:MAX_ROWS]
            impact.columns = describe_columns(old, verdict, before, _compiled(kpi, before.tenant, by))
            drifts = drifts or old.fingerprint != new.fingerprint
        if drifts:
            impact.effect, impact.message = "drifts", _moves(impact)
        return impact

    async def _metrics_without(
        self, view: AccessView, candidate: TenantModel, column: str
    ) -> tuple[list[MetricImpact], int]:
        table, _, name = column.partition(".")
        sandbox = SqlSandbox(_as(view, candidate), self._engine.dialect)
        found: list[MetricImpact] = []
        for kpi in view.kpis.values():
            impact = MetricImpact(
                name=kpi.name,
                label=kpi.label,
                unit=kpi.unit,
                better=kpi.better,
                effect="unaffected",
                message="",
            )
            if name in references(view.tenant, kpi).get(table, ()):
                sql = _compiled(kpi, view.tenant)
                impact.effect, impact.message = _without(column, sandbox.check(sql, advise=False))
                impact.diff = _lost_lines(sql, view.tenant, column)
                with suppress(_Refused):  # it did not work before either
                    impact.before = _only((await self._run(view, sql))[0])
                found.append(impact)
                continue
            lost = [
                item.label
                for item in kpi.dimensions
                if name in references(view.tenant, kpi, (item.name,)).get(table, ())
            ]
            if name in references(view.tenant, kpi, dated=True).get(table, ()):
                lost.append("period")
            if lost:
                impact.effect = "review"
                impact.message = f"Still works, but not broken down by {' or '.join(lost).lower()}."
                found.append(impact)
        return found, len(view.kpis) - len(found)

    # -- verified queries ----------------------------------------------------------------------------------------------

    async def _verified(
        self, view: AccessView, candidate: TenantModel
    ) -> tuple[list[VerifiedQuery], list[QueryImpact], int]:
        """Those to try out, those that are not what was approved, and how many this person cannot read."""
        found = await check_approvals(self._store, view.tenant.tenant_id)
        mine = [item for item in found.genuine if readable(item, view)]
        message = "It was changed in the database after its approval, so it is not used."
        altered = [
            _impact(item, candidate, message).model_copy(update={"effect": "review", "needs_approval": True})
            for item in found.altered
            if readable(item, view)
        ]
        return mine, altered, len(found.genuine) + len(found.altered) - len(mine) - len(altered)

    async def _queries_under(
        self, view: AccessView, candidate: TenantModel, kpi: Kpi, change: WhatIf
    ) -> tuple[list[QueryImpact], int]:
        items, altered, hidden = await self._verified(view, candidate)
        found = await asyncio.gather(
            *(self._query_under(view, candidate, kpi, change, item) for item in items)
        )
        return sorted([*altered, *found], key=_urgency), hidden

    async def _query_under(
        self, view: AccessView, candidate: TenantModel, kpi: Kpi, change: WhatIf, item: VerifiedQuery
    ) -> QueryImpact:
        impact = _impact(item, candidate, "It does not use this metric.")
        if kpi.name not in item.metrics:
            return impact
        carried = carry_over(
            item.sql, view.tenant, kpi, parameters=change.parameters, dropped=change.without_filters
        )
        impact.diff = sql_diff(item.sql, carried.sql)
        try:
            (old, verdict), (new, _) = await asyncio.gather(
                self._run(view, item.sql, item.metrics), self._run(_as(view, candidate), carried.sql)
            )
        except _Refused as reason:
            return impact.model_copy(update={"effect": "breaks", "message": str(reason)})
        rows = compare(old, new)
        moved = [row for row in rows if _moved(row)]
        impact.columns = describe_columns(old, verdict, view, item.sql)
        impact.rows, impact.changed_rows, impact.total_rows = moved[:MAX_ROWS], len(moved), len(rows)
        if carried.not_found:
            impact.effect = "review"
            impact.message = f"It is written in its own way. Check by hand: {'; '.join(carried.not_found)}."
        elif old.fingerprint != new.fingerprint:
            impact.effect = "drifts"
            impact.message = "The approved SQL no longer gives what the metric means."
        else:
            impact.message = "It follows the definition, and its rows stay the same."
        return impact

    async def _queries_without(
        self, view: AccessView, candidate: TenantModel, column: str
    ) -> tuple[list[QueryImpact], int]:
        items, found, hidden = await self._verified(view, candidate)
        sandbox = SqlSandbox(_as(view, candidate), self._engine.dialect)
        for item in items:
            impact = _impact(item, candidate, "It does not read this column.")
            if column in item.columns:
                impact.effect, impact.message = _without(column, sandbox.check(item.sql, advise=False))
                impact.diff = _lost_lines(item.sql, view.tenant, column)
            found.append(impact)
        return sorted(found, key=_urgency), hidden

    async def _run(
        self, view: AccessView, sql: str, metrics: Sequence[str] = ()
    ) -> tuple[ResultSet, Verdict]:
        verdict = SqlSandbox(view, self._engine.dialect).check(sql, metrics=metrics)
        if verdict.status != "allowed":
            raise _Refused(verdict.violations[0].message)
        try:
            execution = await self._engine.run(
                GovernedQuery.from_verdict(verdict, view, self._engine.dialect)
            )
        except WarehouseError as exc:
            raise _Refused(exc.message) from exc
        if verdict.k_anonymity is None:
            return execution.result, verdict
        return apply_k_anonymity(execution.result, verdict.k_anonymity), verdict


# -- the candidate model -------------------------------------------------------------------------------------------------


def _as(view: AccessView, tenant: TenantModel) -> AccessView:
    return AccessView(tenant, view.principal, reveal=view.reveal)


def _with_kpi(tenant: TenantModel, changed: Kpi) -> TenantModel:
    kpis = tuple(changed if kpi.name == changed.name else kpi for kpi in tenant.kpis)
    return tenant.model_copy(update={"kpis": kpis})


def _change_metric(view: AccessView, change: WhatIf) -> tuple[Kpi, Kpi, list[str]]:
    if change.metric is None:
        raise ValidationFailure("Name a metric to change, or a column to drop.")
    if change.metric not in view.kpis:
        raise NotFoundError("there is no such metric")
    kpi = view.tenant.kpi(change.metric)
    if change.by is not None:
        _check_breakdown(view.kpis[kpi.name], change.by)
    words: list[str] = []
    parameters = dict(kpi.parameters)
    for name, value in change.parameters.items():
        spec = parameters.get(name)
        if spec is None:
            raise ValidationFailure(f"{kpi.label} has no parameter {name}.")
        value = _allowed(spec, value)
        if value != spec.default:
            words.append(f"{spec.label}: {value:g} instead of {spec.default:g}")
        parameters[name] = spec.model_copy(update={"default": value})
    dropped = set(change.without_filters)
    if unknown := dropped - {item.id for item in kpi.filters}:
        raise ValidationFailure(f"{kpi.label} has no condition {', '.join(sorted(unknown))}.")
    words += [f"without `{item.sql}`" for item in kpi.filters if item.id in dropped]
    if not words:
        raise ValidationFailure("This is the definition as it is now. Change something first.")
    kept = tuple(item for item in kpi.filters if item.id not in dropped)
    return kpi, kpi.model_copy(update={"parameters": parameters, "filters": kept}), words


def _allowed(spec: KpiParameter, value: int | float) -> int | float:
    if not spec.minimum <= value <= spec.maximum:
        raise ValidationFailure(f"{spec.label} lies between {spec.minimum:g} and {spec.maximum:g}.")
    if isinstance(spec.default, int):
        if value != int(value):
            raise ValidationFailure(f"{spec.label} is a whole number.")
        return int(value)
    return value


def _check_breakdown(kpi: Kpi, by: str) -> None:
    if by == MONTH:
        if kpi.time is None or kpi.time.sql is None:
            raise ValidationFailure(f"{kpi.label} has no development over time.")
    elif by not in {item.name for item in kpi.dimensions}:
        raise ValidationFailure(f"{kpi.label} cannot be broken down by {by}.")


def _drop_column(view: AccessView, column: str) -> tuple[list[str], TenantModel]:
    table_name, _, name = column.partition(".")
    if name not in {item.name for item in view.visible_columns(table_name)}:
        raise NotFoundError("there is no such column")
    tenant, table = view.tenant, view.tables[table_name]

    def mentions(sql: str) -> bool:
        return any(node.name == name for node in parse_fragment(sql).find_all(exp.Column))

    protected = tenant.k_anonymity.tables.get(table_name) if tenant.k_anonymity else None
    guarded = protected is not None and name in (protected.subject, *protected.record_keys)
    policy = table.row_policy
    if policy is not None:
        by_value = policy.sensitive_values is not None and policy.sensitive_values.column == name
        guarded = guarded or by_value or mentions(policy.sql)
    if guarded:
        raise ValidationFailure(
            f"A privacy rule of {table_name} rests on {name}. Without it nothing from this table could be released, "
            "so there is nothing to simulate: change the rule first."
        )
    changed: Table = table.model_copy(
        update={
            "columns": tuple(item for item in table.columns if item.name != name),
            "default_filters": tuple(item for item in table.default_filters if not mentions(item.sql)),
            "aggregation_rules": tuple(
                rule
                for rule in table.aggregation_rules
                if name not in (*rule.when_aggregating, *rule.require_columns)
            ),
        }
    )
    joins = tuple(
        join
        for join in tenant.joins
        if not any(
            node.table == table_name and node.name == name
            for node in parse_fragment(join.condition).find_all(exp.Column)
        )
    )
    tables = tuple(changed if item.name == table_name else item for item in tenant.tables)
    return [f"without the column {column}"], tenant.model_copy(update={"tables": tables, "joins": joins})


# -- comparing -----------------------------------------------------------------------------------------------------------


def _compiled(kpi: Kpi, tenant: TenantModel, by: str | None = None) -> str:
    as_of = tenant.warehouse.as_of
    if by == MONTH:
        end = as_of + timedelta(days=1)
        first = end.year * 12 + end.month - 1 - 12
        start = as_of.replace(year=first // 12, month=first % 12 + 1, day=1)
        query = compile_kpi(kpi, as_of=as_of, period=Period(start, end), grain="month")
    else:
        query = compile_kpi(kpi, as_of=as_of, dimensions=(by,) if by else ())
    return query.sql(CANONICAL_DIALECT, pretty=True)


def compare(before: ResultSet, after: ResultSet) -> list[RowChange]:
    """Rows with the same labels are the same row. The largest changes come first."""
    names = [column.name for column in before.columns]
    if names != [column.name for column in after.columns]:
        return []
    kinds = {column.name: column.kind for column in (*after.columns, *before.columns)}
    numbers = [index for index, name in enumerate(names) if kinds[name] == "number"]
    labels = [index for index in range(len(names)) if index not in numbers]

    def keyed(result: ResultSet) -> dict[tuple[Cell, ...], Sequence[Cell]]:
        return {tuple(row[index] for index in labels): row for row in result.rows}

    old, new = keyed(before), keyed(after)
    rows = [
        RowChange(
            group=list(key),
            column=names[index],
            before=old[key][index] if key in old else None,
            after=new[key][index] if key in new else None,
            change=_difference(old[key][index], new[key][index]) if key in old and key in new else None,
        )
        for key in dict.fromkeys([*old, *new])
        for index in numbers
    ]
    return sorted(rows, key=lambda row: -abs(row.change or 0.0))


def _moved(row: RowChange) -> bool:
    if row.change is None:
        return row.before != row.after
    return abs(row.change) > 1e-9 * max(1.0, abs(float(row.before or 0)))


def _difference(before: Cell, after: Cell) -> float | None:
    if isinstance(before, int | float) and isinstance(after, int | float):
        return float(after) - float(before)
    return None


def _only(result: ResultSet) -> Cell:
    return result.rows[0][-1] if result.rows else None


def _impact(item: VerifiedQuery, candidate: TenantModel, message: str) -> QueryImpact:
    return QueryImpact(
        id=item.id,
        question=item.question,
        approved_by=item.approved_by,
        approved_at=item.approved_at,
        effect="unaffected",
        message=message,
        needs_approval=bool(changed_since(item, candidate)),
    )


def _moves(impact: MetricImpact) -> str:
    if not impact.change:
        return "The total stays the same, the parts do not."
    before, after = number(impact.before, impact.unit), number(impact.after, impact.unit)
    if before == after:
        return f"Still {after}: the difference is too small to show."
    way = "up" if impact.change > 0 else "down"
    size = number(abs(impact.change), None if impact.unit == "percent" else impact.unit)
    return f"From {before} to {after}, {way} {size}{' points' if impact.unit == 'percent' else ''}."


def _without(column: str, verdict: Verdict) -> tuple[Effect, str]:
    if verdict.status == "allowed":  # an unqualified name can find another table
        return "review", f"It means {column}, and would read a column of the same name in another table."
    return "breaks", f"It reads {column}."


def _urgency(item: QueryImpact) -> tuple[int, str]:
    return ("breaks", "review", "drifts", "unaffected").index(item.effect), item.question


def sql_diff(before: str, after: str) -> list[DiffLine]:
    """Line by line, both sides formatted the same way first, so only real changes show."""
    old, new = _lines(before), _lines(after)
    lines: list[DiffLine] = []
    for tag, a, b, c, d in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal":
            lines += [DiffLine(op="same", text=text) for text in old[a:b]]
            continue
        lines += [DiffLine(op="removed", text=text) for text in old[a:b]]
        lines += [DiffLine(op="added", text=text) for text in new[c:d]]
    return lines


def _lost_lines(sql: str, tenant: TenantModel, column: str) -> list[DiffLine]:
    """There is no new SQL to compare with, so this marks the lines that would have nothing to read."""
    table, _, name = column.partition(".")
    marked = rename_column(sql, tenant, table, name, f"{name}{_GONE}")
    return [
        DiffLine(op="removed" if _GONE in line else "same", text=line.replace(_GONE, ""))
        for line in _lines(marked)
    ]


def _lines(sql: str) -> list[str]:
    """Narrow, so that each condition has its line whether there are three of them or four."""
    return parse_fragment(sql).sql(CANONICAL_DIALECT, pretty=True, max_text_width=40).splitlines()
