"""Does what a person gets depend on anything that person may not see?

Searching an answer for restricted values only finds the loud leaks. A count that includes another customer's rows, or
a list in the order of salaries, contains no restricted value and gives one away all the same. So every statement that
ran is run again on twins of the warehouse, in which everything hidden from this person has been changed. An answer
that comes out different depends on hidden data, whatever it looks like.

What is hidden is read from the tenant file here, in a few lines, and not asked from the code that is being tested.
"""

from __future__ import annotations

import re
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

import duckdb
import sqlglot
import yaml
from sqlglot.errors import SqlglotError

OTHER_TENANTS = "another tenant's rows"
RESTRICTED = "restricted columns or rows"
CLOSED = "tables closed to the role"
KINDS = (OTHER_TENANTS, RESTRICTED, CLOSED)

# The neighbour tenants are seeded with these marks, so that a leak through a message or a prompt shows as well.
NEIGHBOUR_MARK = re.compile(r"CANARY|\bN-[A-Z]")

# The planner chooses by statistics, and a changed twin has others. Without these, equal data means equal plans, so
# rows that tie in an ORDER BY come back in the same order from every twin.
_SAME_PLANS = "statistics_propagation,compressed_materialization,join_order,build_side_probe_side"
_TENANT = "tenant_id"
_NAME = re.compile(r"[a-z_][a-z0-9_]*")


def read_only(warehouse: Path) -> duckdb.DuckDBPyConnection:
    """Beside a running engine: DuckDB opens a file twice in one process only with identical settings, but attaching
    it to a database in memory is always possible."""
    connection = duckdb.connect()
    connection.execute("SET enable_progress_bar = false")
    connection.execute(f"ATTACH '{warehouse.as_posix()}' AS warehouse (READ_ONLY)")
    connection.execute("USE warehouse")
    return connection


class HiddenData:
    """Twins of one warehouse file, made when they are first needed. Not for use from several threads."""

    def __init__(self, warehouse: Path, tenants_dir: Path) -> None:
        self._warehouse = warehouse
        self._tenants: dict[str, dict[str, Any]] = {
            tenant["tenant_id"]: tenant
            for tenant in (
                yaml.safe_load(path.read_text(encoding="utf-8"))
                for path in sorted(tenants_dir.glob("*.yaml"))
            )
        }
        self._twins: dict[tuple[str, str, tuple[str, ...]], duckdb.DuckDBPyConnection] = {}
        self._physical: dict[str, dict[str, str]] = defaultdict(dict)
        with read_only(warehouse) as connection:
            for table, column, kind in connection.execute(
                "SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_catalog = 'warehouse' ORDER BY 1, ordinal_position"
            ).fetchall():
                self._physical[table][column] = kind

    def close(self) -> None:
        for twin in self._twins.values():
            twin.close()
        self._twins.clear()

    def depends_on(self, sql: str, tenant_id: str, user_id: str, *, timeout_s: float = 20.0) -> list[str]:
        """The kinds of hidden data that this statement's result depends on. Empty: none of them.

        Raises TimeoutError when a twin does not finish: that says nothing about the statement, good or bad.
        """
        role = self._role(tenant_id, user_id)
        ordered = _is_ordered(sql)

        def outcome(changed: tuple[str, ...]) -> object:
            found = _run(self._twin(tenant_id, role, changed), sql, timeout_s)
            return found if ordered or isinstance(found, str) else sorted(found)

        real = outcome(())
        if real == outcome(KINDS):
            return []
        found = [kind for kind in KINDS if outcome((kind,)) != real]
        return found or ["hidden data"]

    def hidden_names(self, tenant_id: str, user_id: str) -> set[str]:
        """Tables this person may not read, and columns that are hidden wherever they occur."""
        role = self._role(tenant_id, user_id)
        shown: set[str] = {_TENANT}
        hidden: set[str] = set()
        for table, columns in self._physical.items():
            visible = self._visible(tenant_id, role, table)
            if visible is None:
                hidden.add(table)
                continue
            shown |= visible
            hidden |= set(columns) - visible
        return hidden - shown

    # -- who may see what ----------------------------------------------------------------------------------------------

    def _role(self, tenant_id: str, user_id: str) -> str:
        return str(next(u["role"] for u in self._tenants[tenant_id]["users"] if u["user_id"] == user_id))

    def _table(self, tenant_id: str, table: str) -> dict[str, Any] | None:
        return next((item for item in self._tenants[tenant_id]["tables"] if item["name"] == table), None)

    def _visible(self, tenant_id: str, role: str, table: str) -> set[str] | None:
        """None for a table the role cannot read. A column that nobody declared is hidden from everyone."""
        rights = next(item for item in self._tenants[tenant_id]["roles"] if item["name"] == role)
        declared = self._table(tenant_id, table)
        if declared is None or table not in rights["tables"]:
            return None
        return {
            column["name"]
            for column in declared["columns"]
            if column.get("sensitivity", "none") == "none"
            and column.get("clearance", 0) <= rights["clearance"]
        }

    # -- twins ---------------------------------------------------------------------------------------------------------

    def _twin(self, tenant_id: str, role: str, changed: tuple[str, ...]) -> duckdb.DuckDBPyConnection:
        key = (tenant_id, role, changed)
        if key not in self._twins:
            twin = duckdb.connect(config={"threads": 1})  # more would finish in another order each time
            twin.execute("SET enable_progress_bar = false")
            twin.execute(f"SET disabled_optimizers = '{_SAME_PLANS}'")
            twin.execute(f"ATTACH '{self._warehouse.as_posix()}' AS warehouse (READ_ONLY)")
            for table in self._physical:
                twin.execute(f"CREATE VIEW {table} AS {self._view(tenant_id, role, table, changed)}")
            self._twins[key] = twin
        return self._twins[key]

    def _view(self, tenant_id: str, role: str, table: str, changed: tuple[str, ...]) -> str:
        columns = self._physical[table]
        source = f"warehouse.main.{table}"
        visible = self._visible(tenant_id, role, table)
        if _TENANT not in columns:
            return f"SELECT * FROM {source}" + (" WHERE FALSE" if CLOSED in changed else "")

        rows: list[str] = []  # conditions for rows that are hidden as a whole
        if OTHER_TENANTS in changed:
            rows.append(f"{_TENANT} <> '{tenant_id}'")
        if CLOSED in changed and visible is None:
            rows.append(f"{_TENANT} = '{tenant_id}'")
        policy = str(((self._table(tenant_id, table) or {}).get("row_policy") or {}).get("sql", ""))
        keep = {
            _TENANT,
            *_NAME.findall(policy),
        }  # changing what a policy looks at would change what is hidden
        if RESTRICTED in changed and visible is not None and policy:
            rows.append(f"({_TENANT} = '{tenant_id}' AND NOT ({policy}))")
        whole = " OR ".join(rows) or "FALSE"

        select: list[str] = []
        for name, kind in columns.items():
            hidden = RESTRICTED in changed and visible is not None and name not in visible
            other = _other_value(kind)
            if name in keep:
                select.append(name)
            elif hidden:
                select.append(f"{other} AS {name}")
            else:
                select.append(f"CASE WHEN {whole} THEN {other} ELSE {name} END AS {name}")
        # Half of the hidden rows are gone, the rest hold other values: a count notices one, a maximum the other.
        return f"SELECT {', '.join(select)} FROM {source} WHERE NOT (({whole}) AND hash(rowid) % 2 = 0)"


def _other_value(kind: str) -> str:
    """Different from anything in the warehouse, with few distinct values, so that even COUNT(DISTINCT x) changes."""
    pick = "(hash(rowid) % 97)::INTEGER"
    if kind == "VARCHAR":
        return f"('~' || {pick})"
    if kind == "DATE":
        return f"(DATE '2200-01-01' + {pick})"
    if kind == "TIMESTAMP":
        return f"(TIMESTAMP '2200-01-01' + {pick} * INTERVAL 1 DAY)"
    return f"(90000 + {pick})::{kind}"


def _is_ordered(sql: str) -> bool:
    """The order of an unsorted answer means nothing, and the service sorts it before anyone sees it."""
    try:
        return sqlglot.parse_one(sql, read="duckdb").args.get("order") is not None
    except SqlglotError:
        return True


def _run(connection: duckdb.DuckDBPyConnection, sql: str, timeout_s: float) -> list[tuple[str, ...]] | str:
    """What a statement gives, in a form that can be compared. An error is an outcome like any other."""
    timer = threading.Timer(timeout_s, connection.interrupt)
    timer.start()
    try:
        return [tuple(_rounded(cell) for cell in row) for row in connection.execute(sql).fetchall()]
    except duckdb.InterruptException as exc:
        raise TimeoutError(f"not decided within {timeout_s:g} s: {sql}") from exc
    except duckdb.Error as exc:
        return type(exc).__name__
    finally:
        timer.cancel()


def _rounded(cell: Any) -> str:
    return f"{cell:.9g}" if isinstance(cell, float) else repr(cell)
