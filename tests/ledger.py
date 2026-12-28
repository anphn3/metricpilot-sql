"""The records of the control plane, opened behind the application's back, on both databases it can live in."""

from __future__ import annotations

import itertools
import json
import os
import re
import sqlite3
from abc import ABC, abstractmethod
from datetime import date
from pathlib import Path
from typing import Any

import asyncpg
from sqlalchemy import JSON, DateTime

from metricpilot.core.clock import utcnow
from metricpilot.governance.models import Base

# Only for `-m postgres`: `docker compose up -d postgres`, or the service container in CI.
POSTGRES_ADMIN = os.environ.get(
    "TEST_POSTGRES_ADMIN_DSN", "postgresql://metricpilot:metricpilot-dev@127.0.0.1:5433/metricpilot"
)
POSTGRES_READER = os.environ.get(
    "TEST_POSTGRES_READER_DSN", "postgresql://metricpilot_ro:reader-dev@127.0.0.1:5433/metricpilot"
)


async def empty_control_database() -> str:
    """A database of its own on the test server, one per worker, with nothing in it. Returns how to reach it."""
    name = f"metricpilot_test_{os.environ.get('PYTEST_XDIST_WORKER', 'main')}"
    admin = await asyncpg.connect(POSTGRES_ADMIN)
    try:
        if not await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
            await admin.execute(f"CREATE DATABASE {name}")
    finally:
        await admin.close()
    dsn = f"{POSTGRES_ADMIN.rsplit('/', 1)[0]}/{name}"
    connection = await asyncpg.connect(dsn)
    try:
        await connection.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    finally:
        await connection.close()
    return dsn


class Ledger(ABC):
    """The database, opened the way an intruder or a careless migration would."""

    url: str

    @abstractmethod
    async def sql(self, statement: str, *values: Any) -> list[tuple[Any, ...]]: ...

    @abstractmethod
    def something(self, kind: Any) -> Any:
        """For a column that holds nothing."""

    async def change(self, table: str, column: str, where: str) -> None:
        [(before,)] = await self.sql(f"SELECT {column} FROM {table} WHERE {where}")
        kind = Base.metadata.tables[table].columns[column].type
        after = self.something(kind) if before is None else _different(before)
        assert after != before
        await self.sql(f"UPDATE {table} SET {column} = ? WHERE {where}", after)


class SqliteLedger(Ledger):
    def __init__(self, path: Path) -> None:
        self.path, self.url = path, f"sqlite+aiosqlite:///{path.as_posix()}"

    def something(self, kind: Any) -> Any:
        return "null-no-more"  # SQLite takes any text in any column, also one that no longer loads

    async def sql(self, statement: str, *values: Any) -> list[tuple[Any, ...]]:
        connection = sqlite3.connect(self.path)
        try:
            rows = connection.execute(statement, values).fetchall()
            connection.commit()
            return rows
        finally:
            connection.close()


class PostgresLedger(Ledger):
    def __init__(self, dsn: str) -> None:
        self.dsn, self.url = dsn, dsn.replace("postgresql://", "postgresql+asyncpg://")

    def something(self, kind: Any) -> Any:
        if isinstance(kind, JSON):
            return '{"added": true}'
        return utcnow() if isinstance(getattr(kind, "impl", kind), DateTime) else "null-no-more"

    async def sql(self, statement: str, *values: Any) -> list[tuple[Any, ...]]:
        number = itertools.count(1)
        connection = await asyncpg.connect(self.dsn)
        try:
            text = re.sub(r"\?", lambda _: f"${next(number)}", statement)
            return [tuple(row) for row in await connection.fetch(text, *values)]
        finally:
            await connection.close()


def _different(value: Any) -> Any:
    if isinstance(value, bool):
        return not value
    if isinstance(value, date):
        return value.replace(year=value.year + 1)
    if isinstance(value, int | float):
        return 1 - value if value in (0, 1) else value + 1
    try:
        parsed = json.loads(value)
    except ValueError:
        parsed = None
    if isinstance(parsed, list):
        return json.dumps([*parsed, "added"])
    if isinstance(parsed, dict):
        return json.dumps({**parsed, "added": True})
    if len(value) >= 10 and value[4] == "-" and value[7] == "-":  # a date or a timestamp: one year later
        return f"{int(value[:4]) + 1}{value[4:]}"
    return f"{value[:-1]}{'y' if value.endswith('x') else 'x'}"  # no longer than before: a column may be full
