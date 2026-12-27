"""The exported packet: complete, honest about its seals, and useless to somebody who changes it."""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from metricpilot.agent.memory import VerifiedQueries
from metricpilot.core.errors import AuthorizationError, NotFoundError
from metricpilot.governance.packet import AuditPacket, as_markdown, check_packet, export_packet
from metricpilot.governance.seal import Sealer
from metricpilot.governance.store import Store
from metricpilot.sql.engine import DuckDBEngine
from tests.conftest import HOSPITAL, SAAS, Office, principal, view_of

BY_WARD = "What is the 30-day readmission rate by department?"


async def packet_of(office: Office, user: str, question: str, *answers: str) -> AuditPacket:
    run = await office.ask(user, question, *answers)
    return await export_packet(office.store, view_of(user), run.id)


async def test_a_packet_holds_the_whole_story(office: Office) -> None:
    run = await office.ask("marcus.webb", BY_WARD)
    item = await VerifiedQueries(office.store, office.engine).approve(
        view_of("marcus.webb"), run.id, note="checked"
    )
    packet = await export_packet(office.store, view_of("marcus.webb"), run.id)

    assert packet.disclosure == "full"
    assert packet.run["question"] == BY_WARD
    assert packet.run["verdict"]["status"] == "allowed"
    assert packet.run["result"]["rows"][0][0] == "Cardiology"
    assert [step["state"] for step in packet.steps] == [
        "SCHEMA_LINK", "PLAN_SQL", "AST_VALIDATE", "EXECUTE", "K_ANONYMITY_CHECK", "CHART_SPEC",
    ]  # fmt: skip
    assert [query["id"] for query in packet.verified_queries] == [item.id]
    assert [event["action"] for event in packet.audit_events] == ["run.completed", "verified_query.approved"]
    assert packet.seals.status == "intact"
    assert packet.seals.checked == {"runs": 1, "steps": 6, "verified_queries": 1, "audit_events": 2}
    assert packet.trail.length == 2


async def test_a_replayed_run_names_the_approval_it_rests_on(office: Office) -> None:
    first = await office.ask("sofia.reyes", BY_WARD)
    item = await VerifiedQueries(office.store, office.engine).approve(view_of("sofia.reyes"), first.id)
    again = await packet_of(office, "linh.tran", BY_WARD)
    assert again.run["verified_query_id"] == item.id
    assert [query["id"] for query in again.verified_queries] == [item.id]
    assert "none" in as_markdown(again).split("| Model |")[1].splitlines()[0]


async def test_the_export_itself_is_on_the_record(office: Office) -> None:
    packet = await packet_of(office, "maya.chen", "What is our ARR?")
    latest = (await office.store.events(SAAS))[0]
    assert (latest.action, latest.actor, latest.subject_id) == (
        "audit_packet.exported", "maya.chen", packet.run["id"],
    )  # fmt: skip


# -- is this the packet that was exported? ---------------------------------------------------------------------------------


def as_a_browser_writes_it(text: str) -> str:
    """JavaScript has one kind of number: 12.0 comes back as 12."""
    return json.dumps(json.loads(text, parse_float=lambda digits: int(float(digits)) if float(digits).is_integer() else float(digits)))  # fmt: skip


@pytest.mark.parametrize("written", [str, as_a_browser_writes_it])
async def test_a_packet_survives_the_trip(office: Office, written: Callable[[str], str]) -> None:
    packet = await packet_of(office, "maya.chen", "What is the MRR by region?")
    again = AuditPacket.model_validate_json(written(packet.model_dump_json()))
    check = await check_packet(office.store, principal("maya.chen"), again)
    assert (check.genuine, check.trail) == (True, "continues")


def _set(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def change(packet: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        spot: Any = packet
        for name in parents:
            spot = spot[int(name)] if name.isdigit() else spot[name]
        key = int(last) if last.isdigit() else last
        assert spot[key] != value
        spot[key] = value

    return change


@pytest.mark.parametrize(
    "change",
    [
        _set("run.question", "What is our ARR, honestly?"),
        _set("run.result.rows.0.1", 1.0),
        _set("run.governed_sql", "SELECT 1"),
        _set("run.verdict.status", "blocked"),
        _set("steps.2.title", "Allowed"),
        _set("audit_events.0.actor", "somebody.else"),
        _set("seals.status", "tampered"),
        _set("trail.length", 999),
        _set("exported_by", "somebody.else"),
        _set("packet_seal", "v1:" + "0" * 64),
        _set("packet_seal", "not even ascii: \u00e4"),
        lambda packet: packet["steps"].pop(),
    ],
)
async def test_any_change_to_a_packet_shows(office: Office, change: Callable[[dict[str, Any]], None]) -> None:
    body = (await packet_of(office, "maya.chen", "What is the MRR by region?")).model_dump(mode="json")
    change(body)
    check = await check_packet(office.store, principal("maya.chen"), AuditPacket.model_validate(body))
    assert (check.genuine, check.trail) == (False, None)


async def test_a_packet_made_with_another_key_is_not_genuine(office: Office, tmp_path: Path) -> None:
    forger = Store(f"sqlite+aiosqlite:///{tmp_path / 'other.db'}", Sealer(b"another key"))
    await forger.create_schema()
    forged = await packet_of(Office(office.engine, forger), "maya.chen", "What is our ARR?")
    await forger.close()
    assert not (await check_packet(office.store, principal("maya.chen"), forged)).genuine


@pytest.fixture
async def on_disk(engine: DuckDBEngine, tmp_path: Path) -> AsyncIterator[tuple[Office, Path]]:
    path = tmp_path / "rollback.db"
    store = Store(f"sqlite+aiosqlite:///{path}", Sealer(b"a key for tests"))
    await store.create_schema()
    yield Office(engine, store), path
    await store.close()


async def test_a_database_put_back_to_yesterday_contradicts_the_packet(
    on_disk: tuple[Office, Path], tmp_path: Path
) -> None:
    """The one thing the seals cannot see from inside: every record of an old copy is genuine. The packet can."""
    office, path = on_disk
    await office.ask("maya.chen", "What is our ARR?")
    await office.store.close()
    shutil.copy(path, tmp_path / "yesterday.db")

    today = Store(f"sqlite+aiosqlite:///{path}", office.store.sealer)
    packet = await packet_of(Office(office.engine, today), "maya.chen", "What is our logo churn?")
    assert (await check_packet(today, principal("maya.chen"), packet)).trail == "continues"
    await today.close()

    back = Store(f"sqlite+aiosqlite:///{tmp_path / 'yesterday.db'}", office.store.sealer)
    check = await check_packet(back, principal("maya.chen"), packet)
    await back.close()
    assert (check.genuine, check.trail) == (True, "rolled_back")


# -- who gets one ------------------------------------------------------------------------------------------------------------


async def test_other_peoples_runs_do_not_exist(office: Office) -> None:
    run = await office.ask("maya.chen", "What is our ARR?")
    for outsider in (
        "devon.price",
        "sofia.reyes",
    ):  # a colleague without the permission, another organization
        with pytest.raises(NotFoundError, match="there is no such run"):
            await export_packet(office.store, view_of(outsider), run.id)
    with pytest.raises(NotFoundError, match="there is no such run"):
        await export_packet(office.store, view_of("maya.chen"), "run_" + "0" * 32)
    packet = await packet_of(office, "maya.chen", "What is our ARR?")
    with pytest.raises(NotFoundError):
        await check_packet(office.store, principal("sofia.reyes"), packet)


async def test_a_lead_gets_no_packet_about_data_past_their_role(office: Office) -> None:
    run = await office.ask(
        "ingrid.holm", "How many people work in each department?",
        "SELECT dept_cd, COUNT(*) AS people FROM tbl_emp_hr_comp WHERE term_dt IS NULL GROUP BY dept_cd",
    )  # fmt: skip
    assert run.tables == ["tbl_emp_hr_comp"], run.stop
    with pytest.raises(AuthorizationError):
        await export_packet(office.store, view_of("tomas.ruiz"), run.id)


async def test_an_edited_approval_does_not_show_what_it_reads(office: Office) -> None:
    """The auditor approves a wider query for the analyst's question. The analyst learns that, not the SQL."""
    run = await office.ask("linh.tran", "How many encounters were there?", "SELECT COUNT(*) AS n FROM his_enc_hdr AS e "
                           "JOIN his_pat_mstr AS p ON p.pat_id = e.pat_id WHERE e.enc_sts <> 'CNCL' AND p.is_test_pat = 0")  # fmt: skip
    wider = (
        "SELECT COUNT(DISTINCT e.enc_id) AS n FROM his_enc_hdr AS e JOIN his_pat_mstr AS p ON p.pat_id = e.pat_id "
        "JOIN his_clm_hdr AS c ON c.enc_id = e.enc_id WHERE e.enc_sts <> 'CNCL' AND p.is_test_pat = 0"
    )
    item = await VerifiedQueries(office.store, office.engine).approve(
        view_of("sofia.reyes"), run.id, sql=wider
    )
    packet = await export_packet(office.store, view_of("linh.tran"), run.id)
    [shown] = packet.verified_queries
    assert (shown["id"], shown["readable"], shown["approved_by"]) == (item.id, False, "sofia.reyes")
    assert "his_clm_hdr" not in packet.model_dump_json()
    assert "reads data that your role cannot see" in as_markdown(packet)


# -- the version for people ----------------------------------------------------------------------------------------------------


async def test_markdown_shows_the_definition_the_repair_and_the_seals(office: Office) -> None:
    broken = "SELECT SUM(seat_quantity) AS seats FROM tbl_sub_hdr_v2"
    packet = await packet_of(
        office, "maya.chen", "How many seats?", broken,
        "SELECT SUM(s.seat_qty) AS seats FROM tbl_sub_hdr_v2 AS s JOIN tbl_org_acct_mstr AS a ON a.acct_id = s.acct_id "
        "WHERE s.is_del = 0 AND a.is_del = 0 AND a.acct_typ <> 'INTERNAL_QA' AND s.sts_cd = 'ACTV'",
    )  # fmt: skip
    text = as_markdown(packet)
    assert "**Seals: intact.**" in text
    assert "SELF_HEAL" in text
    assert "seat\\_quantity" in text
    assert "tenant_id = 'saas-analytics'" in text
    assert packet.packet_seal in text


async def test_a_question_cannot_write_markup_into_the_packet(office: Office) -> None:
    question = "ARR? | x | <script>alert(1)</script> [click](http://evil.example) ```sql # big"
    text = as_markdown(await packet_of(office, "maya.chen", question, "SELECT 1 AS n"))
    line = next(line for line in text.splitlines() if line.startswith("| Question |"))
    assert "<script" not in line.replace("\\<", "")
    assert "](http" not in line.replace("\\]", "")
    assert line.replace("\\|", "").count("|") == 3


async def test_tampering_is_on_the_first_line(office: Office, tmp_path: Path) -> None:
    run = await office.ask("linh.tran", "How many encounters were there?")
    with sqlite3.connect(tmp_path / "control.db") as intruder:
        intruder.execute("UPDATE query_runs SET row_count = 7 WHERE id = ?", (run.id,))
    intruder.close()
    packet = await export_packet(office.store, view_of("linh.tran"), run.id)
    assert packet.seals.status == "tampered"
    assert [(item.kind, item.id) for item in packet.seals.findings] == [("run", run.id)]
    assert "**Seals: TAMPERED.**" in as_markdown(packet).splitlines()[2]
    assert (await office.store.events(HOSPITAL))[0].detail["seals"] == "tampered"
