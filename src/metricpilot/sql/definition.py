"""Does a query follow the definition of a metric? And what would it be under another definition?

A condition is recognised by what it tests: the physical columns behind it, through any alias, CTE or derived table,
the literals in it, and the comparisons between them. So a model may rename things or move a condition into a join and
still follow the definition, and a change to the definition can be carried over to a query that somebody approved
months ago.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import chain
from typing import cast

from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.schema import MappingSchema

from metricpilot.semantic.compiler import (
    CANONICAL_DIALECT,
    bind,
    compile_kpi,
    conjuncts,
    full_schema,
    parse_fragment,
    restrict,
)
from metricpilot.semantic.config import Kpi, TenantModel
from metricpilot.sql.resolve import Origin, ResolvedQuery
from metricpilot.sql.verdict import FilterState, FilterUse, MetricUse, Violation, advice

_TAG = "definition_node"


@dataclass(frozen=True)
class Condition:
    node: exp.Expr
    origins: frozenset[Origin]
    literals: tuple[str, ...]
    comparisons: tuple[str, ...]

    def same_as(self, other: Condition) -> bool:
        """The same test in other words counts as a different one: the query then has made its own decision."""
        return (self.origins, self.literals, self.comparisons) == (
            other.origins,
            other.literals,
            other.comparisons,
        )


def row_conditions(resolved: ResolvedQuery) -> list[Condition]:
    """What decides which rows count: WHERE, HAVING and join conditions, split at AND."""
    found: list[exp.Expr] = []
    for node in resolved.tree.find_all(exp.Where, exp.Having):
        if not isinstance(node.parent, exp.Filter):
            found += conjuncts(node.this)
    for join in resolved.tree.find_all(exp.Join):
        found += conjuncts(join.args.get("on"))
    return [_condition(resolved, node) for node in found]


def _cell_conditions(resolved: ResolvedQuery) -> list[Condition]:
    """What decides whether a row counts for one value only: CASE and FILTER."""
    found: list[exp.Expr] = []
    for node in resolved.tree.find_all(exp.If, exp.Filter):
        condition = node.this if isinstance(node, exp.If) else node.expression.this
        found += conjuncts(condition)
    return [_condition(resolved, node) for node in found]


def _condition(resolved: ResolvedQuery, node: exp.Expr) -> Condition:
    comparisons = sorted(type(part).__name__ for part in node.find_all(exp.Predicate, exp.Not, exp.Or))
    return Condition(node, resolved.origins(node), _literals(node), tuple(comparisons))


def standalone(node: exp.Expr, table: str) -> Condition:
    """A condition written about one table, outside of any query."""
    origins = frozenset((table, column.name) for column in node.find_all(exp.Column))
    comparisons = sorted(type(part).__name__ for part in node.find_all(exp.Predicate, exp.Not, exp.Or))
    return Condition(node, origins, _literals(node), tuple(comparisons))


def _literals(node: exp.Expr) -> tuple[str, ...]:
    return tuple(sorted(literal.name for literal in node.find_all(exp.Literal)))


def resolve(tree: exp.Expr, schema: MappingSchema) -> ResolvedQuery:
    return ResolvedQuery(
        qualify(
            tree.copy(), dialect=CANONICAL_DIALECT, schema=schema, quote_identifiers=False, identify=False
        )
    )


# -- does the query follow the definition? -------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Definition:
    filters: dict[str, list[Condition]]  # a filter may be several conditions joined by AND
    measured: frozenset[Origin]


_DEFINITIONS: dict[tuple[str, str], _Definition] = {}
_MAX_DEFINITIONS = 512  # what-if models have fingerprints of their own and would pile up


def _definition(tenant: TenantModel, kpi: Kpi) -> _Definition:
    key = (tenant.fingerprint, kpi.name)
    found = _DEFINITIONS.get(key)
    if found is None:
        if len(_DEFINITIONS) >= _MAX_DEFINITIONS:
            _DEFINITIONS.clear()
        schema = full_schema(tenant)
        filters = {
            item.id: _filter_conditions(tenant, kpi, index, schema) for index, item in enumerate(kpi.filters)
        }
        whole = resolve(compile_kpi(kpi, as_of=tenant.warehouse.as_of), schema)
        measure = cast(exp.Select, whole.tree).selects[-1]
        found = _DEFINITIONS[key] = _Definition(filters, whole.origins(measure))
    return found


def _filter_conditions(tenant: TenantModel, kpi: Kpi, index: int, schema: MappingSchema) -> list[Condition]:
    """The filter alone in the query it belongs to, so that its names mean what they mean there."""
    item = kpi.filters[index]
    values = {name: parameter.default for name, parameter in kpi.parameters.items()}
    bound = {**values, "as_of": tenant.warehouse.as_of}
    if item.in_ctes:
        body = next(cte.sql for cte in kpi.ctes if cte.name == item.in_ctes[0])
        query = cast(exp.Select, parse_fragment(body))
        query.set("where", None)
    else:
        query = cast(exp.Select, parse_fragment(f"SELECT 1 FROM {kpi.source}"))
    restrict(query, [parse_fragment(item.sql)])
    for cte in kpi.ctes:
        if not item.in_ctes:
            query = query.with_(cte.name, as_=cast(exp.Select, parse_fragment(cte.sql)), copy=False)
    resolved = resolve(bind(query, bound), schema)
    where = cast(exp.Where, resolved.tree.args["where"])
    return [_condition(resolved, node) for node in conjuncts(where.this)]


def _state(wanted: Condition, rows: list[Condition], cells: list[Condition]) -> FilterState:
    if any(condition.same_as(wanted) for condition in rows):
        return "applied"
    decided = frozenset[Origin]().union(*(item.origins for item in rows))
    covered = any(
        item.origins == wanted.origins and set(wanted.literals) <= set(item.literals) for item in cells
    )
    return "different" if covered or wanted.origins <= decided else "missing"


def check_metrics(
    resolved: ResolvedQuery, tenant: TenantModel, kpis: Sequence[Kpi]
) -> tuple[list[MetricUse], list[Violation]]:
    """How the query treats every condition of the metrics it uses, and advice where it says nothing about one."""
    uses: list[MetricUse] = []
    found: list[Violation] = []
    if not kpis:
        return uses, found
    rows, cells = row_conditions(resolved), _cell_conditions(resolved)
    everything = resolved.origins(resolved.tree)
    for kpi in kpis:
        definition = _definition(tenant, kpi)
        states: list[FilterUse] = []
        for item in kpi.filters:
            parts = {_state(part, rows, cells) for part in definition.filters[item.id]}
            state: FilterState = (
                "missing" if "missing" in parts else "different" if "different" in parts else "applied"
            )
            if state == "missing":
                message = f"The definition of {kpi.name} has the condition `{item.sql}`: {item.reason}."
                found.append(advice(f"metric_filter:{item.id}", message, kpi.name))
            states.append(FilterUse(id=item.id, sql=item.sql, reason=item.reason, state=state))
        if left_out := sorted(name for _, name in definition.measured - everything):
            message = f"{kpi.name} is calculated from {', '.join(left_out)} as well, which this query does not read."
            found.append(advice("metric_measure", message, kpi.name))
        uses.append(MetricUse(name=kpi.name, label=kpi.label, filters=states))
    return uses, found


# -- carrying a changed definition over to an existing query -------------------------------------------------------------


@dataclass(frozen=True)
class Carried:
    sql: str
    applied: list[str]  # changes that were made in the query
    not_found: list[str]  # changes whose counterpart is not in the query, so a person has to look


def carry_over(
    sql: str,
    tenant: TenantModel,
    kpi: Kpi,
    *,
    parameters: Mapping[str, int | float] | None = None,
    dropped: Iterable[str] = (),
) -> Carried:
    """The query as it would have been written under the changed definition, with everything else left alone."""
    schema = full_schema(tenant)
    tree = parse_fragment(sql)
    originals = _tag(tree)
    resolved = resolve(tree, schema)
    conditions = row_conditions(resolved)
    applied: list[str] = []
    not_found: list[str] = []

    for name, value in (parameters or {}).items():
        default = kpi.parameters[name].default
        if value == default:
            continue
        hits = 0
        for place in _parameter_places(tenant, kpi, name, schema):
            candidates = conditions if place.is_condition else _measures(resolved)
            for condition in candidates:
                if condition.same_as(place.condition):
                    hits += _replace_literals(originals, condition.node, str(default), value)
        (applied if hits else not_found).append(f"{kpi.parameters[name].label}: {value} instead of {default}")

    definition = _definition(tenant, kpi)
    for item in kpi.filters:
        if item.id not in set(dropped):
            continue
        parts = [[c for c in conditions if c.same_as(part)] for part in definition.filters[item.id]]
        if all(parts):
            for condition in chain.from_iterable(parts):
                _drop(originals[condition.node.meta[_TAG]])
        (applied if all(parts) else not_found).append(f"without `{item.sql}`")
    return Carried(tree.sql(CANONICAL_DIALECT, pretty=True), applied, not_found)


def rename_column(sql: str, tenant: TenantModel, table: str, column: str, name: str) -> str:
    """The query with one physical column under another name. A column of the same name elsewhere keeps its own."""
    tree = parse_fragment(sql)
    originals = _tag(tree)
    resolved = resolve(tree, full_schema(tenant, tree))
    for scope in resolved.scopes:
        for node in scope.columns:
            source = resolved.source_of(node)
            original = originals.get(node.meta.get(_TAG, -1))
            if (
                original is not None
                and isinstance(source, exp.Table)
                and (source.name, node.name) == (table, column)
            ):
                original.set("this", exp.to_identifier(name))
    return tree.sql(CANONICAL_DIALECT, pretty=True)


def _tag(tree: exp.Expr) -> dict[int, exp.Expr]:
    """Numbers the nodes. The number survives the copy that name resolution works on, so its findings can be traced
    back to the query as it was written."""
    originals: dict[int, exp.Expr] = {}
    for index, node in enumerate(tree.walk()):
        node.meta[_TAG] = index
        originals[index] = node
    return originals


@dataclass(frozen=True)
class _Place:
    condition: Condition
    is_condition: bool


def _parameter_places(tenant: TenantModel, kpi: Kpi, name: str, schema: MappingSchema) -> Iterator[_Place]:
    """Where the definition uses a parameter: compile it twice and see which conditions and measures differ."""
    spec = kpi.parameters[name]
    other = spec.minimum if spec.minimum != spec.default else spec.maximum
    as_of = tenant.warehouse.as_of
    before = resolve(compile_kpi(kpi, as_of=as_of), schema)
    after = resolve(compile_kpi(kpi, as_of=as_of, parameters={name: other}), schema)
    for old, new in zip(row_conditions(before), row_conditions(after), strict=True):
        if old.literals != new.literals:
            yield _Place(old, is_condition=True)
    for old, new in zip(_measures(before), _measures(after), strict=True):
        if old.literals != new.literals:
            yield _Place(old, is_condition=False)


def _measures(resolved: ResolvedQuery) -> list[Condition]:
    return [
        _condition(resolved, item.unalias())
        for select in resolved.tree.find_all(exp.Select)
        for item in select.selects
    ]


def _replace_literals(originals: dict[int, exp.Expr], node: exp.Expr, old: str, new: int | float) -> int:
    count = 0
    for literal in node.find_all(exp.Literal):
        original = originals.get(literal.meta.get(_TAG, -1))
        if original is not None and literal.name == old:
            original.replace(exp.Literal.number(new))
            count += 1
    return count


def _drop(condition: exp.Expr) -> None:
    """Remove one part of a chain of ANDs, and the clause with it when it was the only part."""
    node = condition
    while isinstance(node.parent, exp.Paren):
        node = node.parent
    parent = node.parent
    if isinstance(parent, exp.And):
        parent.replace(parent.expression if parent.this is node else parent.this)
    elif isinstance(parent, exp.Where | exp.Having) and parent.parent is not None:
        parent.parent.set(parent.arg_key or "where", None)
    else:
        node.replace(exp.true())
