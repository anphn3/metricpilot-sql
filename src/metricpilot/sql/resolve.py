"""Which physical column does this name really mean? Follows aliases, CTEs, derived tables and set operations.

Works on a qualified tree (every column carries its source's alias). `selected_sources` is used on purpose instead of
`sources`: the latter also lists CTEs a subquery never selects from, and a CTE that shares its name with an outer alias
would then shadow the table the name really refers to.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

Origin = tuple[str, str]  # physical table, column


@dataclass(frozen=True)
class Scan:
    """One use of a physical table."""

    scope: Scope
    alias: str
    node: exp.Table

    @property
    def table(self) -> str:
        return self.node.name


class ResolvedQuery:
    def __init__(self, tree: exp.Expr) -> None:
        self.tree = tree
        self.scopes: list[Scope] = list(
            traverse_scope(tree)
        )  # inner scopes come before the ones that use them
        self._by_query = {id(scope.expression): scope for scope in self.scopes}
        self.scans = [
            Scan(scope, alias, source)
            for scope in self.scopes
            for alias, (_, source) in scope.selected_sources.items()
            if isinstance(source, exp.Table)
        ]

    def source_of(self, column: exp.Column) -> exp.Table | Scope | None:
        """The nearest enclosing query that selects from the column's alias decides."""
        node: exp.Expr | None = column
        while node is not None:
            scope = self._by_query.get(id(node))
            if scope is not None and column.table in scope.selected_sources:
                source = scope.selected_sources[column.table][1]
                return source if isinstance(source, exp.Table | Scope) else None
            node = node.parent
        return None

    def origins(self, expression: exp.Expr) -> frozenset[Origin]:
        """Every physical column the expression depends on, however often it was renamed on the way."""
        return self._trace(expression, lambda item: item.find_all(exp.Column))

    def values(self, expression: exp.Expr) -> frozenset[Origin]:
        """Physical columns whose own values can come out of the expression. The id a row number is partitioned by is
        an origin of that number, but not one of its values."""
        return self._trace(expression, _value_columns)

    def _trace(
        self, expression: exp.Expr, columns: Callable[[exp.Expr], Iterable[exp.Column]]
    ) -> frozenset[Origin]:
        found: set[Origin] = set()
        seen: set[tuple[int, str]] = set()
        pending = list(columns(expression))
        while pending:
            column = pending.pop()
            source = self.source_of(column)
            if isinstance(source, exp.Table):
                found.add((source.name, column.name))
            elif isinstance(source, Scope) and (id(source.expression), column.name) not in seen:
                seen.add((id(source.expression), column.name))
                for projection in projections(source.expression, column.name):
                    pending.extend(columns(projection))
        return frozenset(found)

    def reads(self) -> dict[int, set[str]]:
        """Columns read from each scan, keyed by the id of its table node."""
        found: dict[int, set[str]] = {id(scan.node): set() for scan in self.scans}
        for column in self.tree.find_all(exp.Column):
            source = self.source_of(column)
            if isinstance(source, exp.Table):
                found[id(source)].add(column.name)
        return found

    def tables_below(self, scope: Scope) -> set[str]:
        """Physical tables that feed the FROM clause of a query, at any depth."""
        names: set[str] = set()
        pending = [scope]
        while pending:
            current = pending.pop()
            for _, source in current.selected_sources.values():
                if isinstance(source, exp.Table):
                    names.add(source.name)
                elif isinstance(source, Scope):
                    pending.append(source)
            pending.extend(current.set_operation_scopes or [])
        return names


def _value_columns(expression: exp.Expr) -> Iterator[exp.Column]:
    pending = [expression]
    while pending:
        node = pending.pop()
        if isinstance(node, exp.Column):
            yield node
        elif isinstance(node, exp.Window | exp.Filter):
            pending.append(node.this)  # how rows are ordered or chosen is not what they hold
        elif isinstance(node, exp.Case):
            pending += [branch.args["true"] for branch in node.args["ifs"]]
            pending += [node.args["default"]] if node.args.get("default") is not None else []
        elif isinstance(node, exp.Query):
            pending += node.selects
        elif not isinstance(
            node, exp.Predicate | exp.Count | exp.CountIf
        ):  # yes/no and "how many" carry no value
            pending.extend(node.iter_expressions())


def unwrap(query: exp.Expr) -> exp.Expr:
    return query.unnest() if isinstance(query, exp.Subquery) else query


def projections(query: exp.Expr, name: str) -> list[exp.Expr]:
    """The expression behind an output column; for a set operation, one per branch, matched by position."""
    query = unwrap(query)
    if isinstance(query, exp.SetOperation):
        names = output_names(query)
        return _at(query, names.index(name)) if name in names else []
    if isinstance(query, exp.Select):
        return [item for item in query.selects if item.alias_or_name == name]
    return []


def _at(query: exp.Expr, index: int) -> list[exp.Expr]:
    query = unwrap(query)
    if isinstance(query, exp.SetOperation):
        return [*_at(query.left, index), *_at(query.right, index)]
    if isinstance(query, exp.Select) and index < len(query.selects):
        return [query.selects[index]]
    return []


def output_names(query: exp.Expr) -> list[str]:
    query = unwrap(query)
    if isinstance(query, exp.SetOperation):
        return output_names(query.left)
    return [item.alias_or_name for item in query.selects] if isinstance(query, exp.Select) else []


def own_nodes(query: exp.Expr) -> Iterator[exp.Expr]:
    """The nodes that belong to this query and not to one nested in it. A nested query itself is yielded."""
    pending = list(query.iter_expressions())
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, exp.Query):
            pending.extend(node.iter_expressions())


def is_single_row(query: exp.Expr) -> bool:
    """True when the query returns one row at most, whatever the data: an aggregate without GROUP BY, or LIMIT 1."""
    query = unwrap(query)
    if not isinstance(query, exp.Select):
        return False
    limit = query.args.get("limit")
    if isinstance(limit, exp.Limit) and limit.expression.is_int and int(limit.expression.name) <= 1:
        return True
    return not query.args.get("group") and any(aggregates(item) for item in query.selects)


def aggregates(expression: exp.Expr) -> list[exp.Expr]:
    """Aggregate calls in the expression, without window functions and without anything inside a nested query."""
    found: list[exp.Expr] = []
    pending = [expression]
    while pending:
        node = pending.pop()
        if isinstance(node, exp.Query):
            continue
        if isinstance(node, exp.Window):
            # The function a window applies is not an aggregate of the group, but its arguments may contain some.
            function = node.this
            while isinstance(function, exp.Filter | exp.WithinGroup):
                function = function.this
            pending.extend(function.iter_expressions())
            pending.extend(child for child in node.iter_expressions() if child is not node.this)
            continue
        if isinstance(node, exp.AggFunc):
            found.append(node)
            continue
        pending.extend(node.iter_expressions())
    return found
