"""Refuses queries that multiply rows before the database has to find out the hard way.

Structure first (this module), the planner's own estimate second (the engine's EXPLAIN), the statement timeout last.
"""

from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from metricpilot.semantic.compiler import conjuncts
from metricpilot.semantic.config import Guardrails
from metricpilot.sql.resolve import ResolvedQuery, is_single_row
from metricpilot.sql.verdict import Violation, denied

_OUTER = ""  # stands for the row of the enclosing query in a correlated subquery


def check_cost(resolved: ResolvedQuery, limits: Guardrails) -> list[Violation]:
    found: list[Violation] = []
    joins = sum(len(scope.expression.args.get("joins") or []) for scope in resolved.scopes)
    if joins > limits.max_joins:
        found.append(denied("too_many_joins", f"{joins} joins; the limit is {limits.max_joins}."))
    depth = max(_depth(scope.expression) for scope in resolved.scopes)
    if depth > limits.max_subquery_depth:
        found.append(
            denied(
                "too_deep",
                f"Queries are nested {depth} levels deep; the limit is {limits.max_subquery_depth}.",
            )
        )
    for scope in resolved.scopes:
        if isinstance(scope.expression, exp.Select) and (loose := _unconnected(resolved, scope)):
            names = " and ".join(sorted(loose))
            found.append(
                denied(
                    "cartesian_join",
                    f"Nothing links {names} to the other tables, so every row would be paired with every other. "
                    "Join on a key: ON a.key = b.key.",
                    names,
                )
            )
    return found


def _depth(query: exp.Expr) -> int:
    depth, node = 1, query.parent
    while node is not None:
        depth += isinstance(node, exp.Select)
        node = node.parent
    return depth


def _unconnected(resolved: ResolvedQuery, scope: Scope) -> set[str]:
    """Aliases that no equality between two sources ties to the rest. One-row sources cannot multiply anything."""
    aliases = {
        alias
        for alias, (_, source) in scope.selected_sources.items()
        if not (isinstance(source, Scope) and is_single_row(source.expression))
    }
    correlated = any(
        column.table and column.table not in scope.selected_sources and resolved.source_of(column) is not None
        for column in scope.expression.find_all(exp.Column)
        if column.find_ancestor(exp.Query) is scope.expression
    )
    nodes = aliases | ({_OUTER} if correlated else set())
    if len(nodes) < 2:
        return set()
    where = scope.expression.args.get("where")
    conditions = [where.this] if where else []
    conditions += [
        join.args["on"] for join in scope.expression.args.get("joins") or [] if join.args.get("on")
    ]

    # In the order of the FROM clause, so that of two equally large groups the first one is kept, every time.
    groups = {name: {name} for name in (*scope.selected_sources, _OUTER) if name in nodes}
    for condition in conditions:
        for part in conjuncts(condition):
            if not isinstance(part, exp.EQ):
                continue  # an OR or a comparison does not pin one side to the other
            left, right = (_sources(side, scope) & nodes for side in (part.this, part.expression))
            if len(left) == 1 and len(right) == 1 and left != right:
                merged = groups[next(iter(left))] | groups[next(iter(right))]
                for name in merged:
                    groups[name] = merged
    largest = max(groups.values(), key=lambda group: (len(group), _OUTER in group))
    loose = nodes - largest
    if _OUTER in loose:  # correlated, but not by a key: the subquery would be a full scan per outer row
        loose = (loose - {_OUTER}) or aliases
    return loose


def _sources(expression: exp.Expr, scope: Scope) -> set[str]:
    if expression.find(exp.Query):
        return set()
    return {c.table if c.table in scope.selected_sources else _OUTER for c in expression.find_all(exp.Column)}
