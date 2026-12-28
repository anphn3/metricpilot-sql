"""Verified queries: who may approve, when one is used, and when it stops being trusted."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from metricpilot.agent.memory import VerifiedQueries, changed_since
from metricpilot.core.errors import AuthorizationError, ConflictError, NotFoundError, ValidationFailure
from metricpilot.governance.disclosure import Level, discloses
from metricpilot.governance.models import QueryRun, VerifiedQuery
from metricpilot.governance.verify import verify_tenant
from metricpilot.semantic.config import TenantModel, TenantRegistry
from metricpilot.sql.resultset import ResultSet
from tests.conftest import HOSPITAL, SAAS, Office, load_registry, principal, view_of
from tests.ledger import SqliteLedger

# A question the offline model gets wrong or refuses: the warehouse has no word for it that the model could find.
HARD = "How many patients have hypertension?"
HYPERTENSION = """SELECT COUNT(DISTINCT e.pat_id) AS patients
FROM his_diag_icd AS x
JOIN his_enc_hdr AS e ON e.enc_id = x.enc_id
JOIN his_pat_mstr AS p ON p.pat_id = e.pat_id
WHERE x.icd10_cd LIKE 'I10%' AND e.enc_sts <> 'CNCL' AND p.is_test_pat = 0"""
INDUSTRY = """SELECT ind_cd AS industry, COUNT(*) AS accounts FROM tbl_org_acct_mstr
WHERE is_del = 0 AND acct_typ <> 'INTERNAL_QA' GROUP BY ind_cd"""


def memory(office: Office) -> VerifiedQueries:
    return VerifiedQueries(office.store, office.engine)


async def approve(
    office: Office, asker: str, approver: str, question: str, sql: str, **more: Any
) -> VerifiedQuery:
    run = await office.ask(asker, question, sql)
    assert run.status == "COMPLETED", run.stop
    return await memory(office).approve(view_of(approver), run.id, **more)


async def change_table(office: Office, tenant_id: str, table: str, **changes: Any) -> TenantModel:
    """The same warehouse under a changed semantic layer."""
    tenant = load_registry().get(tenant_id)
    tables = tuple(item.model_copy(update=changes) if item.name == table else item for item in tenant.tables)
    changed = tenant.model_copy(update={"tables": tables})
    office.registry = TenantRegistry([changed, *(t for t in load_registry() if t.tenant_id != tenant_id)])
    return changed


# -- the approval gate ---------------------------------------------------------------------------------------------------


async def test_an_approval_names_everyone_involved_and_what_it_rests_on(office: Office) -> None:
    item = await approve(
        office, "maya.chen", "tomas.ruiz", "Accounts by industry", INDUSTRY, note=" Board deck "
    )
    assert (item.asked_by, item.approved_by, item.approved_role) == (
        "maya.chen",
        "tomas.ruiz",
        "finance_lead",
    )
    assert (item.edited, item.note, item.sql) == (False, "Board deck", INDUSTRY)
    assert item.tables == ["tbl_org_acct_mstr"]
    assert set(item.dependencies) == {"table:tbl_org_acct_mstr"}
    report = await verify_tenant(office.store, SAAS)
    assert report.status == "intact"
    assert "verified_query.approved" in {event.action for event in await office.store.events(SAAS)}


@pytest.mark.parametrize("user", ["maya.chen", "devon.price"])
async def test_approving_and_retiring_need_the_permission(office: Office, user: str) -> None:
    run = await office.ask(user, "How many accounts?", "SELECT COUNT(*) AS n FROM tbl_org_acct_mstr WHERE is_del = 0 "
                           "AND acct_typ <> 'INTERNAL_QA'")  # fmt: skip
    with pytest.raises(AuthorizationError):
        await memory(office).approve(view_of(user), run.id)
    item = await memory(office).approve(view_of("tomas.ruiz"), run.id)
    with pytest.raises(AuthorizationError):
        await memory(office).retire(principal(user), item.id)


async def test_an_edit_is_checked_and_run_as_the_approver(office: Office) -> None:
    run = await office.ask("maya.chen", "Accounts by industry", INDUSTRY)
    lead = view_of("tomas.ruiz")
    with pytest.raises(ValidationFailure) as caught:
        await memory(office).approve(lead, run.id, sql="SELECT billing_email FROM tbl_org_acct_mstr")
    assert caught.value.details["codes"] == ["restricted_column"]
    with pytest.raises(ValidationFailure):
        await memory(office).approve(lead, run.id, sql="DELETE FROM tbl_org_acct_mstr")
    item = await memory(office).approve(lead, run.id, sql=f"{INDUSTRY} ORDER BY accounts DESC")
    assert item.edited


async def test_only_a_finished_open_run_can_be_approved(office: Office) -> None:
    blocked = await office.ask("maya.chen", "Drop it", "DROP TABLE tbl_org_acct_mstr")
    with pytest.raises(ConflictError):
        await memory(office).approve(view_of("tomas.ruiz"), blocked.id)
    question = "What is the 30-day readmission rate by department?"
    revealed = await office.ask("sofia.reyes", question, reveal=True, purpose="Case review")
    with pytest.raises(ConflictError):
        await memory(office).approve(view_of("sofia.reyes"), revealed.id)
    with pytest.raises(NotFoundError):
        await memory(office).approve(
            view_of("tomas.ruiz"), revealed.id
        )  # another tenant's run does not exist
    with pytest.raises(NotFoundError):
        await memory(office).approve(view_of("tomas.ruiz"), "run_nope")


async def test_a_question_has_one_approved_answer_at_a_time(office: Office) -> None:
    first = await approve(office, "maya.chen", "tomas.ruiz", "Accounts by industry", INDUSTRY)
    again = await office.ask("maya.chen", "accounts by industry?")
    assert again.verified_query_id == first.id
    with pytest.raises(ConflictError):
        await memory(office).approve(view_of("ingrid.holm"), again.id)
    await memory(office).retire(principal("ingrid.holm"), first.id)
    assert (await memory(office).approve(view_of("ingrid.holm"), again.id)).id != first.id


# -- use -----------------------------------------------------------------------------------------------------------------


async def test_the_same_question_is_answered_without_a_model(office: Office) -> None:
    item = await approve(office, "maya.chen", "tomas.ruiz", "Accounts by industry", INDUSTRY)
    run = await office.ask("maya.chen", "  ACCOUNTS by industry? ")
    assert (run.status, run.verified_query_id, run.generated_sql) == ("COMPLETED", item.id, INDUSTRY)
    assert (run.models, run.input_tokens, run.cost_usd) == ([], 0, 0.0)
    assert run.verdict is not None
    assert "tenant_filter" in {
        rewrite["kind"] for rewrite in run.verdict["rewrites"]
    }  # it still goes through the guard
    assert run.result is not None
    assert ResultSet.model_validate(run.result).fingerprint == item.result_hash


async def test_an_approved_example_teaches_what_the_schema_does_not_say(office: Office) -> None:
    """Better recall is the point of the memory: the same words find the right tables and the right code afterwards."""
    before = await office.ask("linh.tran", HARD)
    assert before.status == "BLOCKED"
    await approve(
        office, "sofia.reyes", "sofia.reyes", "How many patients with hypertension do we have?", HYPERTENSION
    )
    after = await office.ask("linh.tran", HARD)
    assert after.status == "COMPLETED", after.stop
    assert (
        after.verified_query_id is None
    )  # other words, so the model wrote it, with the example in front of it
    assert after.generated_sql is not None
    assert "I10" in after.generated_sql
    [link] = [step for step in await office.store.steps(after.id) if step.state == "SCHEMA_LINK"]
    assert len(link.detail["verified_examples"]) == 1
    assert {"his_diag_icd", "his_enc_hdr"} <= {table["name"] for table in link.detail["tables"]}


async def test_an_example_is_not_shown_to_people_who_cannot_read_its_tables(office: Office) -> None:
    await approve(
        office, "sofia.reyes", "sofia.reyes", "How many patients with hypertension do we have?", HYPERTENSION
    )
    run = await office.ask("kenji.mori", HARD, {"cannot_answer": "There are no diagnoses."})
    assert "his_diag_icd" not in office.llm.requests[0].prompt
    [link] = [step for step in await office.store.steps(run.id) if step.state == "SCHEMA_LINK"]
    assert link.detail["verified_examples"] == []
    exact = await office.ask(
        "kenji.mori", "How many patients with hypertension do we have?", {"cannot_answer": "-"}
    )
    assert exact.verified_query_id is None


async def test_opening_restricted_data_never_replays_an_approval(office: Office) -> None:
    question = "What is the 30-day readmission rate by department?"
    run = await office.ask("sofia.reyes", question)
    await memory(office).approve(view_of("sofia.reyes"), run.id)
    opened = await office.ask("sofia.reyes", question, reveal=True, purpose="Case review")
    assert opened.verified_query_id is None


# -- staleness -----------------------------------------------------------------------------------------------------------


async def test_a_changed_definition_makes_the_approval_stale(office: Office) -> None:
    question = "Accounts by industry"
    item = await approve(office, "maya.chen", "tomas.ruiz", question, INDUSTRY)
    old = next(table for table in load_registry().get(SAAS).tables if table.name == "tbl_org_acct_mstr")
    changed = await change_table(office, SAAS, "tbl_org_acct_mstr", default_filters=old.default_filters[:1])
    assert changed_since(item, changed) == ["table:tbl_org_acct_mstr"]
    run = await office.ask("maya.chen", question, INDUSTRY)
    assert run.verified_query_id is None  # the model was asked again
    [link] = [step for step in await office.store.steps(run.id) if step.state == "SCHEMA_LINK"]
    assert (link.detail["stale_verified_queries"], link.detail["verified_examples"]) == (1, [])


async def test_a_change_elsewhere_leaves_the_approval_alone(office: Office) -> None:
    item = await approve(office, "maya.chen", "tomas.ruiz", "Accounts by industry", INDUSTRY)
    changed = await change_table(office, SAAS, "tbl_supp_tkt_log", description="Reworded")
    assert changed.fingerprint != load_registry().get(SAAS).fingerprint
    assert changed_since(item, changed) == []
    assert (await office.ask("maya.chen", "Accounts by industry")).verified_query_id == item.id


async def test_a_metric_that_is_redefined_or_gone_makes_it_stale(office: Office) -> None:
    run = await office.ask("linh.tran", "What is the average length of stay by department?")
    item = await memory(office).approve(view_of("sofia.reyes"), run.id)
    assert "kpi:average_length_of_stay_days" in item.dependencies
    tenant = load_registry().get(HOSPITAL)
    kept = tuple(kpi for kpi in tenant.kpis if kpi.name != "average_length_of_stay_days")
    assert changed_since(item, tenant.model_copy(update={"kpis": kept})) == [
        "kpi:average_length_of_stay_days"
    ]
    reworded = tuple(kpi.model_copy(update={"filters": kpi.filters[:-1]}) for kpi in tenant.kpis)
    assert "kpi:average_length_of_stay_days" in changed_since(
        item, tenant.model_copy(update={"kpis": reworded})
    )


async def test_a_retired_query_is_not_used(office: Office) -> None:
    item = await approve(office, "maya.chen", "tomas.ruiz", "Accounts by industry", INDUSTRY)
    retired = await memory(office).retire(principal("tomas.ruiz"), item.id)
    assert (retired.status, retired.retired_by) == ("retired", "tomas.ruiz")
    assert (await office.ask("maya.chen", "Accounts by industry", INDUSTRY)).verified_query_id is None
    assert (await verify_tenant(office.store, SAAS)).status == "intact"
    with pytest.raises(NotFoundError):
        await memory(office).retire(principal("sofia.reyes"), item.id)


# -- whose runs one gets to see ------------------------------------------------------------------------------------------


# -- approvals that somebody edited in the database ----------------------------------------------------------------------

COPY = ", ".join(column.name for column in VerifiedQuery.__table__.columns)


@pytest.mark.parametrize(
    "edit",
    [
        "UPDATE verified_queries SET sql = 'SELECT 0 AS accounts'",
        "UPDATE verified_queries SET question = 'How many accounts are there?'",
        "UPDATE verified_queries SET approved_by = 'ingrid.holm'",
        "UPDATE verified_queries SET metrics = '{broken'",
    ],
)
async def test_an_edited_approval_is_not_an_approval(office: Office, tmp_path: Path, edit: str) -> None:
    """Whoever can write to the database must not be able to put words into an approver's mouth."""
    await approve(office, "maya.chen", "tomas.ruiz", "Accounts by industry", INDUSTRY)
    await SqliteLedger(tmp_path / "control.db").sql(edit)
    for question in ("Accounts by industry", "How many accounts are there?"):
        run = await office.ask("maya.chen", question, INDUSTRY)  # a model writes the query again
        assert (run.status, run.verified_query_id) == ("COMPLETED", None)
        [linked] = [step for step in await office.store.steps(run.id) if step.state == "SCHEMA_LINK"]
        assert linked.detail["altered_verified_queries"] == 1


async def test_a_retired_approval_cannot_be_brought_back_to_life(office: Office, tmp_path: Path) -> None:
    """The row put back is genuine, seal and all. The trail knows that it was retired since."""
    ledger = SqliteLedger(tmp_path / "control.db")
    item = await approve(office, "maya.chen", "tomas.ruiz", "Accounts by industry", INDUSTRY)
    [row] = await ledger.sql(f"SELECT {COPY} FROM verified_queries")
    await memory(office).retire(principal("tomas.ruiz"), item.id)
    await ledger.sql("DELETE FROM verified_queries")
    await ledger.sql(f"INSERT INTO verified_queries ({COPY}) VALUES ({', '.join('?' for _ in row)})", *row)
    assert [found.id for found in await office.store.verified(SAAS)] == [item.id]
    run = await office.ask("maya.chen", "Accounts by industry", INDUSTRY)
    assert run.verified_query_id is None


async def test_an_edited_run_cannot_be_approved(office: Office, tmp_path: Path) -> None:
    run = await office.ask("maya.chen", "Accounts by industry", INDUSTRY)
    await SqliteLedger(tmp_path / "control.db").sql("UPDATE query_runs SET generated_sql = 'SELECT 0 AS n'")
    with pytest.raises(ConflictError, match="changed after it was written"):
        await memory(office).approve(view_of("tomas.ruiz"), run.id)


def run_by(user: str, tables: dict[str, list[str]], *, revealed: bool = False) -> QueryRun:
    who = principal(user)
    columns = [f"{table}.{column}" for table, names in tables.items() for column in names]
    return QueryRun(id="run_1", tenant_id=who.tenant_id, user_id=user, role=who.role, tables=list(tables),
                    columns=columns, revealed=revealed)  # fmt: skip


@pytest.mark.parametrize(
    ("viewer", "run", "level"),
    [
        ("maya.chen", run_by("maya.chen", {"tbl_plan_cat": ["tier_cd"]}), "full"),
        ("maya.chen", run_by("tomas.ruiz", {"tbl_plan_cat": ["tier_cd"]}), None),
        ("devon.price", run_by("maya.chen", {"tbl_plan_cat": ["tier_cd"]}), None),
        ("tomas.ruiz", run_by("maya.chen", {"tbl_plan_cat": ["tier_cd"]}), "full"),
        ("ingrid.holm", run_by("tomas.ruiz", {"tbl_plan_cat": ["tier_cd"]}), "full"),
        ("tomas.ruiz", run_by("ingrid.holm", {"tbl_plan_cat": ["tier_cd"]}), "result"),
        ("tomas.ruiz", run_by("ingrid.holm", {"tbl_emp_hr_comp": ["dept_cd"]}), "record"),
        ("tomas.ruiz", run_by("ingrid.holm", {}), "record"),
        ("tomas.ruiz", run_by("ingrid.holm", {"tbl_plan_cat": ["tier_cd"]}, revealed=True), "record"),
        (
            "ingrid.holm",
            run_by("ingrid.holm", {"tbl_emp_hr_comp": ["exec_salary_usd"]}, revealed=True),
            "full",
        ),
        ("marcus.webb", run_by("linh.tran", {"his_diag_icd": ["icd10_cd"]}), "record"),
        ("sofia.reyes", run_by("linh.tran", {"his_diag_icd": ["icd10_cd"]}), "full"),
        ("sofia.reyes", run_by("ingrid.holm", {"tbl_plan_cat": ["tier_cd"]}), None),
        ("ingrid.holm", run_by("sofia.reyes", {}), None),
    ],
)
def test_looking_after_runs_is_not_reading_past_ones_role(
    viewer: str, run: QueryRun, level: Level | None
) -> None:
    who = principal(viewer)
    assert discloses(load_registry().get(who.tenant_id), who, run) == level
