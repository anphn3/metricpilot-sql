"""The second lock. Parses the finished text again, in the dialect of the database that will run it, and checks the
promises the sandbox makes without using any of the sandbox's own conclusions.

A failure here means a bug in the rewriter or a difference between parser and generator. The statement is not run.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from metricpilot.sql.dialect import Dialect
from metricpilot.sql.policy import ALLOWED_NODES
from metricpilot.sql.verdict import GuardStop, security

# What the DuckDB generator writes for the allowed canonical functions.
_ENGINE_NODES: dict[str, frozenset[type[exp.Expr]]] = {
    "postgres": frozenset(),
    "duckdb": frozenset({exp.Quantile, exp.DayOfWeek, exp.DayOfWeekIso}),
}


def verify(
    sql: str,
    dialect: Dialect,
    *,
    tenant_column: str,
    tenant_id: str,
    readable: Mapping[str, Collection[str]],
    policy_filters: Mapping[str, str],
    max_rows: int,
) -> None:
    """`readable`: the columns this reader may see per table, plus the ones a guard needs for counting people."""

    def fail(reason: str) -> GuardStop:
        return GuardStop(
            security("verification_failed", f"The rewritten query did not pass the final check: {reason}.")
        )

    try:
        statements = sqlglot.parse(sql, read=dialect)
    except (SqlglotError, RecursionError) as exc:
        raise fail("it does not parse again") from exc
    if len(statements) != 1 or not isinstance(statements[0], exp.Select | exp.SetOperation):
        raise fail("it is not one SELECT")
    tree = statements[0]

    allowed = ALLOWED_NODES | _ENGINE_NODES[dialect]
    for node in tree.walk():
        if type(node) not in allowed:
            raise fail(f"unexpected {node.key}")

    limit = tree.args.get("limit")
    if (
        not isinstance(limit, exp.Limit)
        or not limit.expression.is_int
        or int(limit.expression.name) > max_rows
    ):
        raise fail("the row limit is missing")

    for table in tree.find_all(exp.Table):
        if table.name in readable:
            _check_scan(table, dialect, tenant_column, tenant_id, readable, policy_filters, fail)
        elif not _is_cte_in_scope(table):
            raise fail("it reads a table that is not in the reader's view")
    for column in tree.find_all(exp.Column):
        if column.name == tenant_column and not _in_scan_filter(column, readable):
            raise fail("the tenant column is used outside its filter")


def _check_scan(
    table: exp.Table,
    dialect: Dialect,
    tenant_column: str,
    tenant_id: str,
    readable: Mapping[str, Collection[str]],
    policy_filters: Mapping[str, str],
    fail: object,
) -> None:
    """Every physical table sits alone in `(SELECT columns FROM table WHERE tenant = 'me' [AND policy]) AS alias`."""
    assert callable(fail)
    source = table.parent
    scan = source.parent if isinstance(source, exp.From) else None
    if not isinstance(scan, exp.Select) or not isinstance(scan.parent, exp.Subquery) or not scan.parent.alias:
        raise fail("a table is read outside its tenant filter")
    if {key for key, value in scan.args.items() if value} != {"expressions", "from_", "where"}:
        raise fail("a table scan does more than filter")
    if {key for key, value in table.args.items() if value} != {"this"}:
        raise fail("a table scan is decorated")
    for item in scan.selects:
        if isinstance(item, exp.Column):
            if item.table or item.name not in readable[table.name]:
                raise fail("a scan reads a column outside the reader's view")
        elif not (isinstance(item, exp.Alias) and isinstance(item.this, exp.Literal)):
            raise fail("a scan computes something")
    expected = f"{tenant_column} = {exp.Literal.string(tenant_id).sql(dialect)}"
    if policy := policy_filters.get(table.name):
        expected = f"{expected} AND {policy}"
    if scan.args["where"].this.sql(dialect) != expected:
        raise fail("a tenant filter is not exactly the reader's own")


def _in_scan_filter(column: exp.Column, readable: Mapping[str, Collection[str]]) -> bool:
    where = column.find_ancestor(exp.Where, exp.Select)
    if not isinstance(where, exp.Where) or not isinstance(where.parent, exp.Select):
        return False
    source = where.parent.args.get("from_")
    return (
        isinstance(source, exp.From) and isinstance(source.this, exp.Table) and source.this.name in readable
    )


def _is_cte_in_scope(table: exp.Table) -> bool:
    """Is there an enclosing WITH that defines this name, before the CTE the reference itself stands in?"""
    node: exp.Expr | None = table
    while node is not None:
        parent = node.parent
        if isinstance(node, exp.CTE) and isinstance(parent, exp.With):
            earlier = parent.expressions[: parent.expressions.index(node)]
            if any(cte.alias == table.name for cte in earlier):
                return True
            node = (
                parent.parent
            )  # skip the statement that owns this WITH; its later CTEs are not visible here
            node = node.parent if node is not None else None
            continue
        clause = node.args.get("with_")
        if isinstance(clause, exp.With) and any(cte.alias == table.name for cte in clause.expressions):
            return True
        node = parent
    return False
