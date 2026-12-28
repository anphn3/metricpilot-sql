"""Compiles a governed KPI definition into SQL. Fragments are parsed into an AST and assembled there, never as text.

The compiled query is what the catalog shows, what the prompt offers the model as the definition to follow, and what
the metric simulator runs before and after a proposed change.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from functools import partial
from typing import Literal, cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.schema import MappingSchema

from metricpilot.core.errors import ConfigError
from metricpilot.semantic.config import Kpi, TenantModel

CANONICAL_DIALECT = "postgres"
Grain = Literal["month", "quarter", "year"]


@dataclass(frozen=True)
class Period:
    """Half-open: `start` is in, `end` is not."""

    start: date
    end: date


def parse_fragment(sql: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read=CANONICAL_DIALECT)


def full_schema(tenant: TenantModel, query: exp.Expr | None = None) -> MappingSchema:
    """Every declared column, restricted ones included: resolving a name is how the sandbox finds out it is one.

    With a query, only the tables it names. For one statement, the schema of 500 tables takes longer to build than the
    statement to check, and one schema shared by all statements would remember every name anybody ever wrote.
    """
    tables = tenant.tables
    if query is not None:
        named = {table.name.lower() for table in query.find_all(exp.Table)}
        # Never empty: without any schema, name resolution starts to guess.
        tables = tuple(table for table in tables if table.name in named) or tables[:1]
    return MappingSchema(
        {
            table.name: {c.name: "integer" if c.type == "flag" else c.type for c in table.columns}
            for table in tables
        },
        dialect=CANONICAL_DIALECT,
    )


def month_ends(period: Period, grain: Grain) -> list[date]:
    """The last day of every month, quarter or year that ends inside the period."""
    step = {"month": 1, "quarter": 3, "year": 12}[grain]
    days: list[date] = []
    year, month = period.start.year, period.start.month
    while True:
        after = date(year + month // 12, month % 12 + 1, 1)
        if after > period.end:
            return days
        if month % step == 0:
            days.append(after - timedelta(days=1))
        year, month = after.year, after.month


def compile_kpi(
    kpi: Kpi,
    *,
    as_of: date,
    dimensions: Sequence[str] = (),
    period: Period | None = None,
    grain: Grain | None = None,
    parameters: Mapping[str, int | float] | None = None,
    where: Mapping[str, Sequence[str]] | None = None,
) -> exp.Select:
    """The KPI as a complete query: the period first, then the breakdowns, the measure last.

    `where` keeps only the given values of a dimension, whether or not the query is broken down by it.
    """
    chosen = [kpi.dimension(name) for name in dimensions]
    values: dict[str, int | float | date] = {name: p.default for name, p in kpi.parameters.items()}
    for name, value in (parameters or {}).items():
        if name not in kpi.parameters:
            raise ConfigError(f"KPI {kpi.name} has no parameter {name!r}")
        values[name] = value
    snapshot = kpi.time is not None and kpi.time.kind == "snapshot"
    if snapshot and period is not None:
        as_of = min(as_of, period.end - timedelta(days=1))  # "in March" is the state on the last day of March
    values["as_of"] = as_of

    query = cast(exp.Select, parse_fragment(f"SELECT 1 FROM {kpi.source}"))
    query.set("expressions", [])
    own_joins = len(query.args.get("joins") or [])
    joined: set[str] = set()
    for dimension in [*chosen, *(kpi.dimension(name) for name in where or {})]:
        if dimension.join and dimension.join not in joined:
            joined.add(dimension.join)
            extended = parse_fragment(f"SELECT 1 FROM {kpi.source} {dimension.join}")
            for join in (extended.args.get("joins") or [])[own_joins:]:
                query.append("joins", join)

    keys: list[exp.Expr] = []
    if grain is not None:
        if kpi.time is None or kpi.time.sql is None:
            raise ConfigError(f"KPI {kpi.name} cannot be shown per {grain}")
        bucket = kpi.time.sql if snapshot else f"CAST(DATE_TRUNC('{grain}', {kpi.time.sql}) AS DATE)"
        keys.append(parse_fragment(bucket))
        query = query.select(exp.alias_(keys[0].copy(), "period"), copy=False)
    for dimension in chosen:
        key = parse_fragment(dimension.sql)
        query = query.select(exp.alias_(key.copy(), dimension.name), copy=False)
        keys.append(key)
    query = query.select(exp.alias_(parse_fragment(kpi.measure), kpi.name), copy=False)

    conditions = [item.sql for item in kpi.filters if not item.in_ctes]
    if kpi.time is not None and kpi.time.sql is not None:
        column = kpi.time.sql
        if snapshot and grain is not None and period is not None:
            days = ", ".join(f"DATE '{day}'" for day in month_ends(period, grain)) or "NULL"
            conditions.append(f"{column} IN ({days})")
        elif snapshot:
            conditions.append(f"{column} = :as_of")
        elif period is not None:
            conditions += [f"{column} >= DATE '{period.start}'", f"{column} < DATE '{period.end}'"]
    predicates = [parse_fragment(condition) for condition in conditions]
    for name, members in (where or {}).items():
        target = parse_fragment(kpi.dimension(name).sql)
        predicates.append(target.isin(*[exp.Literal.string(member) for member in members]))
    restrict(query, predicates)
    if keys:
        query = query.group_by(*[key.copy() for key in keys], copy=False)
        query = query.order_by(*[key.copy() for key in keys], copy=False)
    for cte in kpi.ctes:
        body = cast(exp.Select, parse_fragment(cte.sql))
        restrict(body, [parse_fragment(item.sql) for item in kpi.filters if cte.name in item.in_ctes])
        query = query.with_(cte.name, as_=body, copy=False)
    return cast(exp.Select, bind(query, values))


def conjuncts(condition: exp.Expr | None) -> list[exp.Expr]:
    """`a AND (b AND c)` as [a, b, c]."""
    if condition is None:
        return []
    node = condition.unnest()
    if isinstance(node, exp.And):
        return [*conjuncts(node.this), *conjuncts(node.expression)]
    return [node]


def restrict(query: exp.Select, predicates: Sequence[exp.Expr]) -> None:
    """Add predicates to a WHERE clause, in place, as one flat chain of ANDs."""
    where = query.args.get("where")
    parts = [*conjuncts(where.this if where else None), *(p for item in predicates for p in conjuncts(item))]
    if not parts:
        return
    wrapped = [exp.paren(part.copy()) if isinstance(part, exp.Or) else part.copy() for part in parts]
    condition = wrapped[0]
    for part in wrapped[1:]:
        condition = exp.And(this=condition, expression=part)
    query.set("where", exp.Where(this=condition))


def bind(tree: exp.Expr, values: Mapping[str, int | float | date]) -> exp.Expr:
    """Replace `:name` placeholders with literals. The values are typed, so there is no text to inject."""
    for node in list(tree.find_all(exp.Placeholder)):
        name = node.name
        if name not in values:
            raise ConfigError(f"no value for parameter :{name}")
        value = values[name]
        literal: exp.Expr
        if isinstance(value, date):
            literal = exp.cast(exp.Literal.string(value.isoformat()), "date")
        else:
            literal = exp.Literal.number(value)
        node.replace(literal)
    return tree


def references(
    tenant: TenantModel, kpi: Kpi, dimensions: Sequence[str] = (), *, dated: bool = False
) -> dict[str, frozenset[str]]:
    """Physical tables and columns the KPI reads, from its compiled and resolved AST. `dated`: with the column that a
    question about a period needs."""
    query = _example(tenant, kpi, dimensions, dated=dated)
    return physical_references(query, full_schema(tenant, query))


def _example(tenant: TenantModel, kpi: Kpi, dimensions: Sequence[str], *, dated: bool) -> exp.Select:
    grain: Grain | None = "month" if dated and kpi.time is not None and kpi.time.sql is not None else None
    return compile_kpi(kpi, as_of=tenant.warehouse.as_of, dimensions=dimensions, grain=grain)


def physical_references(query: exp.Expr, schema: MappingSchema) -> dict[str, frozenset[str]]:
    resolved = qualify(
        query.copy(), dialect=CANONICAL_DIALECT, schema=schema, quote_identifiers=False, identify=False
    )
    found: dict[str, set[str]] = {}
    for scope in traverse_scope(resolved):
        tables = {
            alias: source.name
            for alias, (_, source) in scope.selected_sources.items()
            if isinstance(source, exp.Table)
        }
        for table in tables.values():
            found.setdefault(table, set())
        for column in scope.columns:  # a correlated column is listed again in the scope it comes from
            if column.table in tables:
                found[tables[column.table]].add(column.name)
    return {table: frozenset(columns) for table, columns in found.items()}


def check_definitions(tenant: TenantModel) -> None:
    """Fail at load time, not in front of a user: every fragment has to parse, and every name in it has to be declared."""
    schema = full_schema(tenant)

    def check(label: str, sql: str | Callable[[], exp.Expr]) -> dict[str, frozenset[str]]:
        try:
            used = physical_references(parse_fragment(sql) if isinstance(sql, str) else sql(), schema)
        except (SqlglotError, ConfigError) as exc:
            raise ConfigError(f"{tenant.tenant_id}: {label}: {str(exc).splitlines()[0]}") from exc
        if unknown := sorted(set(used) - set(tenant.tables_by_name)):  # sqlglot does not mind those
            raise ConfigError(f"{tenant.tenant_id}: {label}: there is no table called {unknown[0]}")
        return used

    for table in tenant.tables:
        for item in table.default_filters:
            label = f"{table.name} filter {item.id}"
            used = check(label, f"SELECT 1 FROM {table.name} WHERE {item.sql}")
            if hidden := [name for name in sorted(used[table.name]) if table.by_name[name].restricted]:
                # Everybody is told to apply this filter, in prompts and in advice.
                raise ConfigError(f"{tenant.tenant_id}: {label}: {hidden[0]} is restricted; use a row policy")
        if table.row_policy:
            check(f"{table.name} row policy", f"SELECT 1 FROM {table.name} WHERE {table.row_policy.sql}")
    for join in tenant.joins:
        check(
            f"join {join.left} -> {join.right}",
            f"SELECT 1 FROM {join.left} JOIN {join.right} ON {join.condition}",
        )
    for kpi in tenant.kpis:
        reserved = set(kpi.parameters) & {"as_of"}
        if reserved:
            raise ConfigError(f"{tenant.tenant_id}: KPI {kpi.name}: as_of is a reserved parameter")
        for cte in kpi.ctes:
            if cte.name in tenant.tables_by_name:
                raise ConfigError(f"{tenant.tenant_id}: KPI {kpi.name}: CTE {cte.name} hides a table")
        check(f"KPI {kpi.name}", partial(_example, tenant, kpi, (), dated=False))
        check(f"KPI {kpi.name} over time", partial(_example, tenant, kpi, (), dated=True))
        for split in kpi.dimensions:
            check(
                f"KPI {kpi.name} by {split.name}", partial(_example, tenant, kpi, (split.name,), dated=False)
            )
