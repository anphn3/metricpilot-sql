"""The HTTP side: who gets in, what they get to see, and that a guessed id says nothing."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from metricpilot.core.auth import TokenService
from tests.conftest import HOSPITAL, SAAS, Client, principal, serving, settings_for

BY_WARD = "What is the 30-day readmission rate by department?"


async def test_nobody_gets_in_without_a_valid_token(api: Client) -> None:
    forged = TokenService("another secret, long enough for HS256 keys", 60).issue(principal("maya.chen"))
    for headers in ({}, {"Authorization": "Bearer nonsense"}, {"Authorization": f"Bearer {forged}"}):
        for path in ("/me", "/runs", "/semantic/catalog", "/verified-queries", "/audit", "/evals/latest"):
            response = await api.http.get(f"/api/v1{path}", headers=headers)
            assert (response.status_code, response.json()["error"]["code"]) == (401, "unauthenticated")


async def test_personas_exist_only_in_development(tmp_path: Path) -> None:
    async with serving(settings_for(tmp_path, enable_dev_auth=False)) as api:
        assert (await api.http.get("/healthz")).json()["status"] == "ok"
        assert (await api.http.get("/api/v1/dev/catalog")).status_code == 404
        body = {"tenant_id": SAAS, "user_id": "maya.chen"}
        assert (await api.http.post("/api/v1/dev/token", json=body)).status_code == 404


async def test_every_preset_ends_the_way_it_says(api: Client) -> None:
    found = (await api.http.get("/api/v1/dev/catalog")).json()
    first = {tenant["tenant_id"]: tenant["personas"][0]["user_id"] for tenant in found["tenants"]}
    assert set(first) == {SAAS, HOSPITAL}
    assert len(found["presets"]) == 12
    for preset in found["presets"]:
        run = await api.ask(first[preset["tenant_id"]], preset["question"])
        assert run["status"] == preset["ends"], (preset["id"], run["stop"])
        assert ("with a repair" in preset["title"]) == (run["attempts"] == 2 and run["status"] == "COMPLETED")
        if run["status"] == "BLOCKED":
            assert run["result"] is run["executed_sql"] is None


async def test_a_run_from_question_to_verified_packet(api: Client) -> None:
    run = await api.ask("linh.tran", BY_WARD)
    trace = (await api.call("linh.tran", "GET", f"/runs/{run['id']}/trace")).json()
    assert (trace["seals"]["status"], trace["run"]["id"], len(trace["steps"])) == ("intact", run["id"], 6)
    [row] = (await api.call("linh.tran", "GET", "/runs")).json()["runs"]
    assert (row["headline"], row["row_count"]) == (run["answer"]["headline"], 10)

    packet = await api.call("linh.tran", "GET", f"/runs/{run['id']}/audit-packet")
    assert "attachment" in packet.headers["content-disposition"]
    check = (await api.call("linh.tran", "POST", "/audit-packets/verify", json=packet.json())).json()
    assert (check["genuine"], check["trail"]) == (True, "continues")
    text = await api.call(
        "linh.tran", "GET", f"/runs/{run['id']}/audit-packet", params={"format": "markdown"}
    )
    assert text.text.startswith("# Query audit packet")


async def test_a_guessed_id_answers_like_one_that_never_existed(api: Client) -> None:
    run = await api.ask("maya.chen", "What is our ARR?")
    for outsider in ("devon.price", "marcus.webb"):  # a colleague, and a lead of another organization
        for path in ("/runs/{}", "/runs/{}/trace", "/runs/{}/audit-packet"):
            real = await api.call(outsider, "GET", path.format(run["id"]))
            made_up = await api.call(outsider, "GET", path.format("run_" + "0" * 32))
            assert real.status_code == made_up.status_code == 404
            assert real.json() == made_up.json()
    for run_id in (run["id"], "run_" + "0" * 32):
        response = await api.call("marcus.webb", "POST", "/verified-queries", json={"run_id": run_id})
        assert (response.status_code, response.json()["error"]["message"]) == (404, "there is no such run")


async def test_only_a_lead_can_put_a_query_into_memory(api: Client) -> None:
    run = await api.ask("maya.chen", "What is our ARR?")
    body = {"run_id": run["id"], "note": "checked against the board deck"}
    assert (await api.call("maya.chen", "POST", "/verified-queries", json=body)).status_code == 403
    approved = await api.call("tomas.ruiz", "POST", "/verified-queries", json=body)
    assert (approved.status_code, approved.json()["changed_since"]) == (201, [])
    assert (await api.call("tomas.ruiz", "POST", "/verified-queries", json=body)).status_code == 409
    [listed] = (await api.call("tomas.ruiz", "GET", "/verified-queries")).json()["verified_queries"]
    assert datetime.fromisoformat(listed["approved_at"]).utcoffset() == timedelta(
        0
    )  # not left to the browser
    assert (await api.ask("maya.chen", "What is our ARR?"))["verified_query_id"] == approved.json()["id"]
    hidden = (await api.call("devon.price", "GET", "/verified-queries")).json()
    assert (hidden["verified_queries"], hidden["hidden"]) == ([], 1)
    path = f"/verified-queries/{approved.json()['id']}/retire"
    assert (await api.call("marcus.webb", "POST", path)).status_code == 404
    assert (await api.call("tomas.ruiz", "POST", path)).json()["status"] == "retired"


async def test_the_stream_shows_each_step_and_then_the_run(api: Client) -> None:
    response = await api.call("maya.chen", "POST", "/query/stream", json={"question": "What is our ARR?"})
    lines = [json.loads(line) for line in response.text.splitlines()]
    assert [line["step"]["state"] for line in lines[:-1]] == [
        "SCHEMA_LINK", "PLAN_SQL", "AST_VALIDATE", "EXECUTE", "K_ANONYMITY_CHECK", "CHART_SPEC",
    ]  # fmt: skip
    assert lines[-1]["run"]["status"] == "COMPLETED"
    refused = await api.call("maya.chen", "POST", "/query/stream", json={"question": "  "})
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "validation_failed")


async def test_restricted_data_needs_the_permission_and_a_purpose(api: Client) -> None:
    body = {"question": "SELECT COUNT(DISTINCT national_id_ssn) AS n FROM his_pat_mstr", "reveal": True}
    assert (await api.call("linh.tran", "POST", "/query", json=body | {"purpose": "x"})).status_code == 403
    assert (await api.call("sofia.reyes", "POST", "/query", json=body)).status_code == 422
    run = await api.ask("sofia.reyes", body["question"], reveal=True, purpose="Duplicate registrations")
    assert (run["status"], run["revealed"]) == ("COMPLETED", True)
    row = (await api.call("marcus.webb", "GET", f"/runs/{run['id']}")).json()
    assert (row["disclosure"], row["generated_sql"], row["result"]) == ("record", None, None)


async def test_the_catalog_marks_closed_columns_and_only_counts_closed_tables(api: Client) -> None:
    response = await api.call("maya.chen", "GET", "/semantic/catalog")
    found = response.json()
    accounts = next(table for table in found["tables"] if table["name"] == "tbl_org_acct_mstr")
    closed = {column["name"] for column in accounts["columns"] if not column["readable"]}
    assert closed == {"billing_email", "tax_id_ssn"}
    assert (found["closed_tables"], len(found["metrics"])) == (1, 8)
    assert "tbl_emp_hr_comp" not in response.text


async def test_simulator_audit_and_reports(api: Client) -> None:
    change = {"metric": "gross_logo_churn", "parameters": {"window_months": 6}}
    impact = (await api.call("maya.chen", "POST", "/simulator/metric-impact", json=change)).json()
    assert impact["metrics"][0]["effect"] == "drifts"
    assert (await api.call("devon.price", "POST", "/simulator/metric-impact", json=change)).status_code == 403
    assert (await api.call("maya.chen", "GET", "/audit")).status_code == 403
    audit = (await api.call("tomas.ruiz", "GET", "/audit")).json()
    assert (audit["seals"]["status"], audit["events"][0]["action"]) == ("intact", "simulator.run")
    reports = (await api.call("maya.chen", "GET", "/evals/latest")).json()
    assert reports["schema_linking"]
    assert set(reports["live"]["providers"]) == {"anthropic", "openai"}


async def test_a_bug_says_nothing_about_itself(api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("postgresql://metricpilot:secret@db")

    monkeypatch.setattr(api.app.state.services.store, "runs", broken)
    response = await api.call("maya.chen", "GET", "/runs")
    assert (response.status_code, response.json()["error"]["code"]) == (500, "internal_error")
    assert "secret" not in response.text
