"""Runs governed queries, read-only, with a deadline. DuckDB for a laptop and CI, Postgres 16 for a shared warehouse.

Both locks are independent of the sandbox: DuckDB opens the file read-only with file access, extensions and settings
frozen; Postgres is reached through a role that has SELECT on one schema and nothing else, inside a READ ONLY
transaction.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import duckdb

from metricpilot.core.errors import (
    ConfigError,
    WarehouseError,
    WarehouseTimeoutError,
    WarehouseUnavailableError,
)
from metricpilot.settings import Settings
from metricpilot.sql.dialect import Dialect
from metricpilot.sql.resultset import ResultSet, build_result
from metricpilot.sql.sandbox import GovernedQuery

logger = logging.getLogger(__name__)

_DUCKDB_CONFIG: dict[str, str | bool | int | float | list[str]] = {
    "enable_external_access": "false",
    "autoinstall_known_extensions": "false",
    "autoload_known_extensions": "false",
    "allow_community_extensions": "false",
    "threads": "4",
    "memory_limit": "1GB",
}


@dataclass(frozen=True)
class Execution:
    result: ResultSet
    elapsed_ms: float
    plan_rows: int  # the planner's largest row estimate


class WarehouseEngine(Protocol):
    dialect: Dialect

    async def run(self, query: GovernedQuery) -> Execution:
        """EXPLAIN first; a plan over the limit is refused before a row is read."""

    async def ping(self) -> str:
        """The fingerprint of the seeded data, for health checks and run records."""

    async def close(self) -> None: ...


def _settled(result: ResultSet, query: GovernedQuery) -> ResultSet:
    return result if query.ordered else result.in_order()


def _too_expensive(estimate: int, query: GovernedQuery) -> WarehouseError:
    return WarehouseError(
        f"The planner expects {estimate:,} rows in one step; the limit is {query.max_plan_rows:,}. "
        "Filter earlier or join on a more selective key.",
        details={"kind": "too_expensive", "plan_rows": estimate},
    )


def _timed_out(query: GovernedQuery) -> WarehouseTimeoutError:
    return WarehouseTimeoutError(f"The query was stopped after {query.timeout_ms / 1000:g} s.")


class DuckDBEngine:
    dialect: Dialect = "duckdb"

    def __init__(self, path: Path, pool_size: int = 8) -> None:
        if not path.is_file():
            raise ConfigError(f"no warehouse at {path}; run `python -m scripts.seed_warehouses`")
        try:
            self._connection = duckdb.connect(str(path), read_only=True, config=_DUCKDB_CONFIG)
            self._connection.execute("SET lock_configuration = true")
        except duckdb.Error as exc:
            raise WarehouseUnavailableError(f"cannot open the warehouse: {exc}") from exc
        self._slots = asyncio.Semaphore(pool_size)

    async def run(self, query: GovernedQuery) -> Execution:
        async with self._slots:
            started = time.perf_counter()
            estimate, names, rows = await asyncio.to_thread(self._execute, query)
            elapsed = (time.perf_counter() - started) * 1000
        return Execution(_settled(build_result(names, rows), query), elapsed, estimate)

    def _execute(self, query: GovernedQuery) -> tuple[int, list[str], list[tuple[Any, ...]]]:
        cursor = self._connection.cursor()
        done = threading.Event()

        def stop_when_late() -> None:
            pause = query.timeout_ms / 1000
            while not done.wait(pause):
                cursor.interrupt()  # and again: a call that falls between two statements stops neither
                pause = 0.02

        watchdog = threading.Thread(target=stop_when_late, daemon=True)
        watchdog.start()
        try:
            explained = cursor.execute(f"EXPLAIN (FORMAT JSON) {query.plan_sql}").fetchall()
            plan = json.loads(explained[0][1])
            estimate = _largest(
                plan, "children", lambda node: node.get("extra_info", {}).get("Estimated Cardinality")
            )
            if estimate > query.max_plan_rows:
                raise _too_expensive(estimate, query)
            cursor.execute(query.sql)
            return estimate, [column[0] for column in cursor.description], cursor.fetchall()
        except duckdb.InterruptException as exc:
            raise _timed_out(query) from exc
        except duckdb.Error as exc:
            message = _without_data(_first_line(exc), query.sql)
            raise WarehouseError(message, details={"kind": type(exc).__name__}) from exc
        finally:
            done.set()
            watchdog.join()  # it must not touch the cursor once that is closed
            cursor.close()

    async def ping(self) -> str:
        def read() -> str:
            row = self._connection.cursor().execute("SELECT fingerprint FROM mp_seed_meta").fetchone()
            return str(row[0]) if row else ""

        return await asyncio.to_thread(read)

    async def close(self) -> None:
        self._connection.close()


class PostgresEngine:
    dialect: Dialect = "postgres"

    def __init__(self, dsn: str, schema: str, pool_size: int = 8) -> None:
        self._dsn, self._schema, self._size = dsn, schema, pool_size
        self._pool: Any = None
        self._starting = asyncio.Lock()

    async def _connected(self) -> Any:
        import asyncpg

        async with self._starting:
            if self._pool is None:
                try:
                    self._pool = await asyncpg.create_pool(
                        self._dsn,
                        min_size=1,
                        max_size=self._size,
                        server_settings={
                            "search_path": self._schema,
                            "default_transaction_read_only": "on",
                            "timezone": "UTC",
                            "application_name": "metricpilot",
                        },
                    )
                except (OSError, asyncpg.PostgresError) as exc:
                    raise WarehouseUnavailableError(
                        f"cannot reach the warehouse: {_first_line(exc)}"
                    ) from exc
        return self._pool

    async def run(self, query: GovernedQuery) -> Execution:
        import asyncpg

        pool = await self._connected()
        started = time.perf_counter()
        try:
            async with pool.acquire() as connection, connection.transaction(readonly=True):
                await connection.execute(f"SET LOCAL statement_timeout = {int(query.timeout_ms)}")
                plan = json.loads(await connection.fetchval(f"EXPLAIN (FORMAT JSON) {query.plan_sql}"))
                estimate = _largest(
                    [item["Plan"] for item in plan], "Plans", lambda node: node.get("Plan Rows")
                )
                if estimate > query.max_plan_rows:
                    raise _too_expensive(estimate, query)
                statement = await connection.prepare(query.sql)
                records = await statement.fetch()
                names = [attribute.name for attribute in statement.get_attributes()]
        except asyncpg.QueryCanceledError as exc:
            raise _timed_out(query) from exc
        except asyncpg.PostgresConnectionError as exc:
            raise WarehouseUnavailableError(f"lost the warehouse connection: {_first_line(exc)}") from exc
        except asyncpg.PostgresError as exc:
            message = _without_data(_first_line(exc), query.sql)
            raise WarehouseError(message, details={"kind": type(exc).__name__}) from exc
        elapsed = (time.perf_counter() - started) * 1000
        result = build_result(names, [tuple(record) for record in records])
        return Execution(_settled(result, query), elapsed, estimate)

    async def ping(self) -> str:
        pool = await self._connected()
        async with pool.acquire() as connection:
            return str(await connection.fetchval("SELECT fingerprint FROM mp_seed_meta"))

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()


def _largest(nodes: list[dict[str, Any]], children: str, estimate: Callable[[dict[str, Any]], Any]) -> int:
    largest = 0
    pending = list(nodes)
    while pending:
        node = pending.pop()
        digits = re.sub(r"\D", "", str(estimate(node) or ""))
        largest = max(largest, int(digits) if digits else 0)
        pending.extend(node.get(children) or [])
    return largest


def _first_line(exc: BaseException) -> str:
    """Enough for the model to fix its query. Position markers and hints with file paths stay out."""
    lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
    return lines[0][:400] if lines else type(exc).__name__


_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])")


def _without_data(message: str, sql: str) -> str:
    """`Could not convert string 'Rosa Diaz' to INT32` would carry a cell to the model and into the trace. Whatever
    a message quotes stays only if the query says it too."""
    return _QUOTED.sub(lambda match: match[0] if match[0].strip("'\"") in sql else "…", message)


def build_engine(settings: Settings) -> WarehouseEngine:
    if settings.warehouse_engine == "postgres":
        assert settings.warehouse_postgres_dsn is not None  # Settings refuses to load without it
        dsn = settings.warehouse_postgres_dsn.get_secret_value()
        return PostgresEngine(dsn, settings.warehouse_postgres_schema, settings.warehouse_pool_size)
    return DuckDBEngine(settings.warehouse_duckdb_path, settings.warehouse_pool_size)
