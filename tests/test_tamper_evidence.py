"""Every stored record is changed behind the application's back, column by column, and has to be named afterwards.

The control plane lives in SQLite here and in Postgres under docker compose, so every test runs on both (`-m postgres`).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
import sqlite3
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from sqlalchemy import JSON, DateTime

from metricpilot.core.clock import utcnow
from metricpilot.core.errors import NotFoundError
from metricpilot.core.jsonutil import sha256_hex
from metricpilot.governance.models import SEALED_TABLES, Base, QueryRun, VerifiedQuery
from metricpilot.governance.seal import Sealer
from metricpilot.governance.store import Entry, RunRecorder, Store
from metricpilot.governance.verify import SealReport, verify_run, verify_tenant
from tests.conftest import empty_control_database

pytestmark = pytest.mark.tampers

TENANT = "north-clinic"
KEY = b"a key the database does not hold"
RESULT = {"columns": [{"name": "rate", "kind": "number"}], "rows": [[9.4]]}


def entry(action: str, subject: str, kind: str = "run") -> Entry:
    return Entry(TENANT, "ana", "analyst", action, kind, subject)


async def finished_run(store: Store, run_id: str, *, tenant: str = TENANT) -> QueryRun:
    recorder = await store.open_run(
        QueryRun(
            id=run_id, tenant_id=tenant, user_id="ana", role="analyst", question="How many beds are free?", revealed=False,
            status="RUNNING", created_at=utcnow(), config_fingerprint="c1", warehouse_fingerprint="w1", attempts=0,
            tables=[], columns=[], row_count=0, provider="", models=[], input_tokens=0, output_tokens=0, cost_usd=0.0,
            model_ms=0.0, latency_ms=0.0, step_count=0,
        )
    )  # fmt: skip
    for number, state in enumerate(("SCHEMA_LINK", "PLAN_SQL", "EXECUTE"), 1):
        await add_step(recorder, state, number)
    return await recorder.finish(
        "COMPLETED",
        Entry(tenant, "ana", "analyst", "run.completed", "run", run_id),
        attempts=1,
        generated_sql="SELECT 1",
        governed_sql="SELECT 1 LIMIT 500",
        executed_sql="SELECT 1 LIMIT 500",
        verdict={"status": "allowed"},
        tables=["beds"],
        columns=["beds.free"],
        result=RESULT,
        result_hash=sha256_hex(RESULT),
        row_count=1,
        answer={"summary": "9.4%"},
        cost_usd=0.001,
        latency_ms=12.5,
    )


async def add_step(recorder: RunRecorder, state: str, number: int) -> None:
    await recorder.step(
        state, attempt=1, status="ok", title=f"Step {number}", offset_ms=number * 1.5, latency_ms=2.0,
        detail={"number": number, "ratio": 0.25},
    )  # fmt: skip


def approval(run: QueryRun, query_id: str) -> VerifiedQuery:
    return VerifiedQuery(
        id=query_id, tenant_id=run.tenant_id, question=run.question, sql="SELECT 1", note="checked", edited=False,
        source_run_id=run.id, asked_by="ana", approved_by="omar", approved_role="lead", approved_at=utcnow(),
        metrics=["free_beds"], tables=["beds"], columns=["beds.free"], dependencies={"table:beds": "abc"},
        config_fingerprint="c1", as_of=date(2026, 11, 30), result_hash=run.result_hash or "", status="active",
    )  # fmt: skip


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
        return utcnow() if isinstance(kind, DateTime) else "null-no-more"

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


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
async def ledger(request: pytest.FixtureRequest, tmp_path: Path) -> Ledger:
    if request.param == "sqlite":
        return SqliteLedger(tmp_path / "control.db")
    return PostgresLedger(await empty_control_database())


@pytest.fixture
async def store(ledger: Ledger) -> AsyncIterator[Store]:
    store = Store(ledger.url, Sealer(KEY))
    await store.create_schema()
    first = await finished_run(store, "run_1")
    await store.add_verified(
        approval(first, "vq_1"), entry("verified_query.approved", "vq_1", "verified_query")
    )
    await finished_run(store, "run_2")
    await store.record(entry("packet.exported", "run_2"))
    yield store
    await store.close()


def named(report: SealReport) -> set[tuple[str, str]]:
    return {(finding.kind, finding.id) for finding in report.findings}


async def test_untouched_records_are_intact(store: Store) -> None:
    report = await verify_tenant(store, TENANT)
    assert report.status == "intact", report.findings
    assert report.checked == {"runs": 2, "steps": 6, "verified_queries": 1, "audit_events": 4}
    single, _ = await verify_run(store, TENANT, "run_1")
    assert single.status == "intact", single.findings


TARGETS: dict[str, tuple[str, tuple[str, str]]] = {
    "query_runs": ("id = 'run_1'", ("run", "run_1")),
    "run_steps": ("run_id = 'run_1' AND seq = 2", ("step", "run_1/2")),
    "verified_queries": ("id = 'vq_1'", ("verified_query", "vq_1")),
    "audit_events": ("seq = 2", ("audit_event", "2")),
    "audit_heads": (f"tenant_id = '{TENANT}'", ("audit_head", "head")),
}
KEYS = {"id", "tenant_id", "run_id", "seq"}
COLUMNS = [
    (table.__tablename__, column.name)
    for table in SEALED_TABLES
    for column in table.__table__.columns
    if column.name not in KEYS
]


@pytest.mark.parametrize(("table", "column"), COLUMNS)
async def test_changing_any_column_names_exactly_that_record(
    store: Store, ledger: Ledger, table: str, column: str
) -> None:
    where, record = TARGETS[table]
    await ledger.change(table, column, where)
    report = await verify_tenant(store, TENANT)
    assert report.status == "tampered"
    # Overwriting a seal also breaks the link to it, so the record that follows may be named as well.
    assert record in named(report)
    if column != "seal":
        assert named(report) == {record}


@pytest.mark.parametrize(
    ("statement", "record"),
    [
        ("UPDATE query_runs SET id = 'run_9' WHERE id = 'run_1'", ("run", "run_1")),
        ("UPDATE query_runs SET tenant_id = 'other' WHERE id = 'run_1'", ("run", "run_1")),
        ("UPDATE run_steps SET run_id = 'run_2', seq = 9 WHERE run_id = 'run_1' AND seq = 2", ("step", "run_1/2")),
        ("UPDATE run_steps SET seq = 7 WHERE run_id = 'run_1' AND seq = 3", ("step", "run_1/3")),
        ("UPDATE verified_queries SET id = 'vq_9' WHERE id = 'vq_1'", ("verified_query", "vq_1")),
        ("UPDATE audit_events SET seq = 90 WHERE seq = 3", ("audit_event", "3")),
        ("DELETE FROM query_runs WHERE id = 'run_1'", ("run", "run_1")),
        ("DELETE FROM run_steps WHERE run_id = 'run_1' AND seq = 1", ("step", "run_1/1")),
        ("DELETE FROM run_steps WHERE run_id = 'run_1' AND seq = 2", ("step", "run_1/2")),
        ("DELETE FROM run_steps WHERE run_id = 'run_1' AND seq = 3", ("step", "run_1/3")),
        ("DELETE FROM verified_queries WHERE id = 'vq_1'", ("verified_query", "vq_1")),
        ("DELETE FROM audit_events WHERE seq = 1", ("audit_event", "1")),
        ("DELETE FROM audit_events WHERE seq = 3", ("audit_event", "3")),
        ("DELETE FROM audit_events WHERE seq = 4", ("audit_event", "4")),
        ("DELETE FROM audit_heads", ("audit_head", "head")),
    ],
)  # fmt: skip
async def test_moving_and_deleting_records_is_noticed(
    store: Store, ledger: Ledger, statement: str, record: tuple[str, str]
) -> None:
    await ledger.sql(statement)
    report = await verify_tenant(store, TENANT)
    assert record in named(report), report.findings


async def test_a_copied_record_does_not_pass_for_a_new_one(store: Store, ledger: Ledger) -> None:
    columns = [column.name for column in VerifiedQuery.__table__.columns]
    chosen = ", ".join("'vq_forged'" if name == "id" else name for name in columns)
    await ledger.sql(
        f"INSERT INTO verified_queries ({', '.join(columns)}) SELECT {chosen} FROM verified_queries"
    )
    report = await verify_tenant(store, TENANT)
    assert named(report) == {("verified_query", "vq_forged")}


async def test_results_cannot_be_swapped_between_runs(store: Store, ledger: Ledger) -> None:
    await ledger.sql("UPDATE query_runs SET result = ?, seal = (SELECT seal FROM query_runs WHERE id = 'run_2') WHERE id = 'run_1'",
               json.dumps({"columns": [], "rows": []}))  # fmt: skip
    report = await verify_tenant(store, TENANT)
    assert named(report) == {("run", "run_1")}


async def test_putting_back_an_earlier_version_contradicts_the_trail(store: Store, ledger: Ledger) -> None:
    """The old row carries a valid seal of its own. Only the trail knows that it was finished differently."""
    columns = ", ".join(column.name for column in VerifiedQuery.__table__.columns)
    [approved] = await ledger.sql(f"SELECT {columns} FROM verified_queries")
    await store.retire_verified("vq_1", entry("verified_query.retired", "vq_1", "verified_query"))
    assert (await verify_tenant(store, TENANT)).status == "intact"

    await ledger.sql("DELETE FROM verified_queries")
    marks = ", ".join("?" for _ in approved)
    await ledger.sql(f"INSERT INTO verified_queries ({columns}) VALUES ({marks})", *approved)
    report = await verify_tenant(store, TENANT)
    assert [(f.kind, f.id, f.problem) for f in report.findings] == [("verified_query", "vq_1", "contradicts")]


async def test_later_writes_do_not_heal_a_broken_record(store: Store, ledger: Ledger) -> None:
    await ledger.sql("UPDATE verified_queries SET sql = 'SELECT 2' WHERE id = 'vq_1'")
    await store.retire_verified("vq_1", entry("verified_query.retired", "vq_1", "verified_query"))
    await ledger.sql(
        "UPDATE audit_heads SET length = length"
    )  # touching a row without changing it is not tampering
    report = await verify_tenant(store, TENANT)
    assert named(report) == {("verified_query", "vq_1")}

    await ledger.sql("UPDATE audit_heads SET length = length + 1")
    await store.record(entry("packet.exported", "run_1"))
    assert ("audit_head", "head") in named(await verify_tenant(store, TENANT))


async def test_a_single_run_can_be_checked_on_its_own(store: Store, ledger: Ledger) -> None:
    await ledger.sql("UPDATE audit_events SET actor = 'mallory' WHERE seq = 3")  # the end of run_2
    clean, _ = await verify_run(store, TENANT, "run_1")
    assert clean.status == "intact"
    report, stored = await verify_run(store, TENANT, "run_2")
    assert named(report) == {("audit_event", "3")}
    assert [run.id for run in stored.runs] == ["run_2"]


async def test_another_key_proves_nothing(store: Store, ledger: Ledger) -> None:
    other = Store(ledger.url, Sealer(b"guess"))
    report = await verify_tenant(other, TENANT)
    assert report.key_id != store.sealer.key_id
    assert {("run", "run_1"), ("run", "run_2"), ("audit_head", "head")} <= named(report)
    await other.close()


async def test_tenants_have_separate_trails(store: Store, ledger: Ledger) -> None:
    await finished_run(store, "run_x", tenant="south-clinic")
    await ledger.sql("UPDATE query_runs SET question = 'changed' WHERE id = 'run_x'")
    assert (await verify_tenant(store, TENANT)).status == "intact"
    assert named(await verify_tenant(store, "south-clinic")) == {("run", "run_x")}


async def test_odd_values_are_sealed_as_they_are_stored(store: Store) -> None:
    """NUL, half a surrogate pair and NaN have no place in a database, and JSONB would rewrite -0.0 and 1e16."""
    recorder = await store.open_run(
        QueryRun(
            id="run_odd", tenant_id=TENANT, user_id="ana", role="analyst", question="a\x00b\ud800", revealed=True,
            purpose="for the\x00 board",
            status="RUNNING", created_at=utcnow(), config_fingerprint="c1", warehouse_fingerprint="w1", attempts=0,
            tables=[], columns=[], row_count=0, provider="", models=[], input_tokens=0, output_tokens=0, cost_usd=0.0,
            model_ms=0.0, latency_ms=0.0, step_count=0,
        )
    )  # fmt: skip
    await recorder.step("PLAN_SQL", attempt=1, status="failed", title="x\x00", offset_ms=1, latency_ms=1,
                        detail={"sql": "\x00", "score": float("nan")})  # fmt: skip
    rows = {"columns": [], "rows": [[-0.0, 1e16, 1e22, 1e-7, 0.1 + 0.2, 10**30, float("inf"), "\u2028\x00"]]}
    run = await recorder.finish(
        "COMPLETED",
        entry("run.completed", "run_odd"),
        generated_sql="SELECT '\x00'",
        result=rows,
        result_hash=sha256_hex(rows),
    )
    item = approval(run, "vq_odd")
    item.note = "seen\x00"
    await store.add_verified(item, entry("verified_query.approved", "vq_odd", "verified_query"))
    report = await verify_tenant(store, TENANT)
    assert report.status == "intact", report.findings


async def test_an_id_no_database_can_hold_is_an_id_that_does_not_exist(store: Store) -> None:
    for odd in ("run_1\x00", "\x00", "run_\ud800"):
        with pytest.raises(NotFoundError):
            await store.run(TENANT, odd)
        with pytest.raises(NotFoundError):
            await store.verified_query(TENANT, odd)
        with pytest.raises(NotFoundError):
            await store.retire_verified(odd, entry("verified_query.retired", odd, "verified_query"))
        _, stored = await verify_run(store, TENANT, odd)
        assert not stored.runs


async def test_the_first_entries_of_a_trail_may_come_all_at_once(store: Store) -> None:
    await asyncio.gather(*(finished_run(store, f"new_{n}", tenant="new-clinic") for n in range(25)))
    report = await verify_tenant(store, "new-clinic")
    assert report.status == "intact", report.findings
    assert (report.checked["runs"], report.checked["audit_events"]) == (25, 25)


HEAD = f"FROM audit_heads WHERE tenant_id = '{TENANT}'"
FORGED = (
    "INSERT INTO audit_events SELECT tenant_id, 5, at, 'mallory', role, action, subject_kind, subject_id, detail, seal "
    "FROM audit_events WHERE seq = 4"
)


@pytest.mark.parametrize("damage", ["marker removed", "older marker put back", "entry forged behind the end"])
async def test_the_trail_goes_on_after_damage_and_keeps_the_mark(
    store: Store, ledger: Ledger, damage: str
) -> None:
    """The entry after the damage used to collide with one that was there, and no question could be answered any more."""
    [older] = await ledger.sql(f"SELECT length, last_seal, seal {HEAD}")
    await store.record(entry("packet.exported", "run_1"))
    if damage == "marker removed":
        await ledger.sql(f"DELETE {HEAD}")
    elif damage == "older marker put back":
        await ledger.sql("UPDATE audit_heads SET length = ?, last_seal = ?, seal = ?", *older)
    else:
        await ledger.sql(FORGED.replace(" 5,", " 6,"))
    assert (await verify_tenant(store, TENANT)).status == "tampered"
    for number in (3, 4):
        run = await finished_run(store, f"run_{number}")
        assert run.status == "COMPLETED"
        report = await verify_tenant(store, TENANT)
        forged = {("audit_event", "6")} if damage.startswith("entry") else set()
        assert named(report) == {("audit_head", "head")} | forged
        assert (await verify_run(store, TENANT, run.id))[0].status == "intact"


async def test_abandoned_runs_are_closed_and_stay_intact(
    store: Store, ledger: Ledger, monkeypatch: Any
) -> None:
    long_ago = utcnow() - timedelta(hours=1)
    monkeypatch.setattr("metricpilot.governance.store._ABANDONED_AFTER", timedelta(minutes=10))
    make: Callable[[str, Any], QueryRun] = lambda run_id, when: QueryRun(  # noqa: E731
        id=run_id, tenant_id=TENANT, user_id="ana", role="analyst", question="?", revealed=False, status="RUNNING",
        created_at=when, config_fingerprint="c1", warehouse_fingerprint="w1", attempts=0, tables=[], columns=[],
        row_count=0, provider="", models=[], input_tokens=0, output_tokens=0, cost_usd=0.0, model_ms=0.0,
        latency_ms=0.0, step_count=0,
    )  # fmt: skip
    await store.open_run(make("run_dead", long_ago))
    await store.open_run(make("run_live", utcnow()))
    assert await store.close_abandoned_runs() == 1
    assert (await store.run(TENANT, "run_dead")).status == "FAILED"
    assert (await store.run(TENANT, "run_live")).status == "RUNNING"
    assert (await verify_tenant(store, TENANT)).status == "intact"

    await store.open_run(make("run_bent", long_ago))
    await store.open_run(make("run_late", long_ago))
    bent = "{broken" if isinstance(ledger, SqliteLedger) else "5"  # Postgres takes nothing but JSON there
    await ledger.sql("UPDATE query_runs SET tables = ? WHERE id = 'run_bent'", bent)
    await store.close_abandoned_runs()  # the service starts, and the other run gets its end
    assert (await store.run(TENANT, "run_late")).status == "FAILED"
    assert named(await verify_tenant(store, TENANT)) == {("run", "run_bent")}
