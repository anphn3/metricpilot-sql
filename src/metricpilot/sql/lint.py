"""Does the query respect the rules of the semantic layer? Findings are advice: they never block, they get repaired.

A query that mentions the column of a rule has made a decision about it ("how many accounts were deleted?"), so only
silence counts as a mistake.
"""

from __future__ import annotations

from sqlglot import exp

from metricpilot.semantic.compiler import parse_fragment
from metricpilot.semantic.config import Table
from metricpilot.sql.resolve import ResolvedQuery, aggregates
from metricpilot.sql.verdict import Violation, advice


def lint(resolved: ResolvedQuery, tables: dict[str, Table]) -> list[Violation]:
    found: dict[tuple[str, str], Violation] = {}
    reads = resolved.reads()
    summed, counted = _aggregated(resolved)
    for scan in resolved.scans:
        table = tables[scan.table]
        used = reads[id(scan.node)]
        lookup = len(scan.scope.selected_sources) > 1 and not any(name == table.name for name, _ in summed)
        for item in table.default_filters:
            if item.unless_lookup and lookup:
                continue
            if not {c.name for c in parse_fragment(item.sql).find_all(exp.Column)} & used:
                message = (
                    f"{table.name} needs `{item.sql}`: {item.reason}. "
                    "Leave it out only if the question asks for those rows, and say so by naming the column."
                )
                found[table.name, item.id] = advice(f"missing_filter:{item.id}", message, table.name)
        for rule in table.aggregation_rules:
            if set(rule.require_columns) <= used:
                continue
            if "*" in rule.when_aggregating:
                applies = table.name in counted
            else:
                applies = any((table.name, column) in summed for column in rule.when_aggregating)
            if applies:
                message = f"{table.name}: {rule.reason}. The aggregate has to use {' and '.join(rule.require_columns)}."
                found[table.name, rule.id] = advice(f"aggregation_rule:{rule.id}", message, table.name)
    return list(found.values())


def _aggregated(resolved: ResolvedQuery) -> tuple[set[tuple[str, str]], set[str]]:
    """Physical columns that end up inside an aggregate, and tables whose rows are aggregated at all."""
    columns: set[tuple[str, str]] = set()
    tables: set[str] = set()
    for scope in resolved.scopes:
        if not isinstance(scope.expression, exp.Select):
            continue
        calls = [call for item in scope.expression.selects for call in aggregates(item)]
        if calls:
            tables |= resolved.tables_below(scope)
        for call in calls:
            columns |= resolved.origins(call)
    return columns, tables
