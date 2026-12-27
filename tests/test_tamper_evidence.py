"""Every stored record is changed behind the application's back, column by column, and has to be named afterwards."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator, Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from metricpilot.core.clock import utcnow
from metricpilot.core.jsonutil import sha256_hex
from metricpilot.governance.models import SEALED_TABLES, QueryRun, VerifiedQuery
from metricpilot.governance.seal import Sealer
from metricpilot.governance.store import Entry, RunRecorder, Store
from metricpilot.governance.verify import SealReport, verify_run, verify_tenant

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


class Ledger:
    """The database file, opened the way an intruder or a careless migration would."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def sql(self, statement: str, *values: Any) -> list[tuple[Any, ...]]:
        connection = sqlite3.connect(self.path)
        try:
            rows = connection.execute(statement, values).fetchall()
            connection.commit()
            return rows
        finally:
            connection.close()

    def change(self, table: str, column: str, where: str) -> None:
        [(before,)] = self.sql(f"SELECT {column} FROM {table} WHERE {where}")
        after = _different(before)
        assert after != before
        self.sql(f"UPDATE {table} SET {column} = ? WHERE {where}", after)


def _different(value: Any) -> Any:
    if value is None:
        return "null-no-more"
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
    return f"{value}x"


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[Store]:
    store = Store(f"sqlite+aiosqlite:///{(tmp_path / 'control.db').as_posix()}", Sealer(KEY))
    await store.create_schema()
    first = await finished_run(store, "run_1")
    await store.add_verified(
        approval(first, "vq_1"), entry("verified_query.approved", "vq_1", "verified_query")
    )
    await finished_run(store, "run_2")
    await store.record(entry("packet.exported", "run_2"))
    yield store
    await store.close()


@pytest.fixture
def ledger(tmp_path: Path, store: Store) -> Ledger:
    return Ledger(tmp_path / "control.db")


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
    ledger.change(table, column, where)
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
    ledger.sql(statement)
    report = await verify_tenant(store, TENANT)
    assert record in named(report), report.findings


async def test_a_copied_record_does_not_pass_for_a_new_one(store: Store, ledger: Ledger) -> None:
    columns = [column.name for column in VerifiedQuery.__table__.columns]
    chosen = ", ".join("'vq_forged'" if name == "id" else name for name in columns)
    ledger.sql(f"INSERT INTO verified_queries ({', '.join(columns)}) SELECT {chosen} FROM verified_queries")
    report = await verify_tenant(store, TENANT)
    assert named(report) == {("verified_query", "vq_forged")}


async def test_results_cannot_be_swapped_between_runs(store: Store, ledger: Ledger) -> None:
    ledger.sql("UPDATE query_runs SET result = ?, seal = (SELECT seal FROM query_runs WHERE id = 'run_2') WHERE id = 'run_1'",
               json.dumps({"columns": [], "rows": []}))  # fmt: skip
    report = await verify_tenant(store, TENANT)
    assert named(report) == {("run", "run_1")}


async def test_putting_back_an_earlier_version_contradicts_the_trail(tmp_path: Path) -> None:
    """The old row carries a valid seal of its own. Only the trail knows that it was finished differently."""
    path = tmp_path / "rollback.db"
    store, ledger = Store(f"sqlite+aiosqlite:///{path.as_posix()}", Sealer(KEY)), Ledger(path)
    await store.create_schema()
    run = await finished_run(store, "run_1")
    item = await store.add_verified(
        approval(run, "vq_1"), entry("verified_query.approved", "vq_1", "verified_query")
    )
    columns = ", ".join(column.name for column in VerifiedQuery.__table__.columns)
    [approved] = ledger.sql(f"SELECT {columns} FROM verified_queries")
    await store.retire_verified(item.id, entry("verified_query.retired", item.id, "verified_query"))
    assert (await verify_tenant(store, TENANT)).status == "intact"

    ledger.sql("DELETE FROM verified_queries")
    marks = ", ".join("?" for _ in approved)
    ledger.sql(f"INSERT INTO verified_queries ({columns}) VALUES ({marks})", *approved)
    report = await verify_tenant(store, TENANT)
    assert [(f.kind, f.id, f.problem) for f in report.findings] == [("verified_query", "vq_1", "contradicts")]
    await store.close()


async def test_later_writes_do_not_heal_a_broken_record(store: Store, ledger: Ledger) -> None:
    ledger.sql("UPDATE verified_queries SET sql = 'SELECT 2' WHERE id = 'vq_1'")
    await store.retire_verified("vq_1", entry("verified_query.retired", "vq_1", "verified_query"))
    ledger.sql(
        "UPDATE audit_heads SET length = length"
    )  # touching a row without changing it is not tampering
    report = await verify_tenant(store, TENANT)
    assert named(report) == {("verified_query", "vq_1")}

    ledger.sql("UPDATE audit_heads SET length = length + 1")
    await store.record(entry("packet.exported", "run_1"))
    assert ("audit_head", "head") in named(await verify_tenant(store, TENANT))


async def test_a_single_run_can_be_checked_on_its_own(store: Store, ledger: Ledger) -> None:
    ledger.sql("UPDATE audit_events SET actor = 'mallory' WHERE seq = 3")  # the end of run_2
    clean, _ = await verify_run(store, TENANT, "run_1")
    assert clean.status == "intact"
    report, stored = await verify_run(store, TENANT, "run_2")
    assert named(report) == {("audit_event", "3")}
    assert [run.id for run in stored.runs] == ["run_2"]


async def test_another_key_proves_nothing(store: Store, tmp_path: Path) -> None:
    other = Store(f"sqlite+aiosqlite:///{(tmp_path / 'control.db').as_posix()}", Sealer(b"guess"))
    report = await verify_tenant(other, TENANT)
    assert report.key_id != store.sealer.key_id
    assert {("run", "run_1"), ("run", "run_2"), ("audit_head", "head")} <= named(report)
    await other.close()


async def test_tenants_have_separate_trails(store: Store, ledger: Ledger) -> None:
    await finished_run(store, "run_x", tenant="south-clinic")
    ledger.sql("UPDATE query_runs SET question = 'changed' WHERE id = 'run_x'")
    assert (await verify_tenant(store, TENANT)).status == "intact"
    assert named(await verify_tenant(store, "south-clinic")) == {("run", "run_x")}


async def test_odd_text_is_sealed_as_it_is_stored(store: Store) -> None:
    """NUL, half a surrogate pair and NaN would come back from the database as something else."""
    recorder = await store.open_run(
        QueryRun(
            id="run_odd", tenant_id=TENANT, user_id="ana", role="analyst", question="a\x00b\ud800", revealed=False,
            status="RUNNING", created_at=utcnow(), config_fingerprint="c1", warehouse_fingerprint="w1", attempts=0,
            tables=[], columns=[], row_count=0, provider="", models=[], input_tokens=0, output_tokens=0, cost_usd=0.0,
            model_ms=0.0, latency_ms=0.0, step_count=0,
        )
    )  # fmt: skip
    await recorder.step("PLAN_SQL", attempt=1, status="failed", title="x\x00", offset_ms=1, latency_ms=1,
                        detail={"sql": "\x00", "score": float("nan")})  # fmt: skip
    await recorder.finish("FAILED", entry("run.failed", "run_odd"), generated_sql="SELECT '\x00'")
    assert (await verify_tenant(store, TENANT)).status == "intact"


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
