"""What-if runs against the seeded warehouse. The numbers after a change are checked against the Python oracle."""

from __future__ import annotations

from typing import Any

import pytest

from metricpilot.agent.memory import VerifiedQueries
from metricpilot.agent.simulator import MetricImpact, QueryImpact, Simulation, Simulator, WhatIf
from metricpilot.core.errors import AuthorizationError, NotFoundError, ValidationFailure
from metricpilot.governance.verify import verify_tenant
from tests.conftest import HOSPITAL, SAAS, Office, load_registry, view_of
from tests.test_kpi_oracle import oracles

READMISSION = "readmission_rate_30d_pct"
BY_WARD = "What is the 30-day readmission rate by department?"


async def simulate(office: Office, user: str, **change: Any) -> Simulation:
    return await Simulator(office.engine, office.store).run(view_of(user), WhatIf(**change))


async def approved(office: Office, user: str, question: str, *answers: str) -> str:
    run = await office.ask(user, question, *answers)
    assert run.status == "COMPLETED", run.stop
    return (await VerifiedQueries(office.store, office.engine).approve(view_of(user), run.id)).id


def changed_lines(impact: MetricImpact | QueryImpact) -> list[str]:
    return [f"{line.op} {line.text.strip()}" for line in impact.diff if line.op != "same"]


# -- a metric with another definition ------------------------------------------------------------------------------------


async def test_a_longer_window_gives_what_the_oracle_gives(office: Office) -> None:
    found = await simulate(
        office, "sofia.reyes", metric=READMISSION, parameters={"lookback_days": 60}, by="department"
    )
    [impact] = found.metrics
    oracle = oracles()[HOSPITAL]
    before, after = [oracle.readmission_rate_30d_pct(window=days)[""] for days in (30, 60)]  # type: ignore[union-attr]
    assert (impact.before, impact.after) == (pytest.approx(before), pytest.approx(after))
    assert impact.change == pytest.approx(after - before)
    assert (impact.effect, impact.message) == ("drifts", "From 9.4% to 11.3%, up 1.89 points.")
    wards = oracle.readmission_rate_30d_pct("department", window=60)  # type: ignore[union-attr]
    shown = {row.group[0]: row.after for row in impact.rows if isinstance(row.after, float)}
    assert len(shown) > 5
    assert shown == {name: pytest.approx(wards[name]) for name in shown}
    assert [column.label for column in impact.columns] == ["Department", "30-day unplanned readmission rate"]


async def test_the_diff_shows_every_place_that_changes_and_nothing_else(office: Office) -> None:
    found = await simulate(office, "linh.tran", metric=READMISSION, parameters={"lookback_days": 14})
    assert found.change == ["Readmission window in days: 14 instead of 30"]
    assert changed_lines(found.metrics[0]) == [
        "removed l.gap_days <= 30",
        "added l.gap_days <= 14",
        "removed AND e.dsch_ts < CAST('2026-11-30' AS DATE) - 30 * INTERVAL '1 DAY'",
        "added AND e.dsch_ts < CAST('2026-11-30' AS DATE) - 14 * INTERVAL '1 DAY'",
    ]
    found = await simulate(office, "linh.tran", metric=READMISSION, without_filters=["unplanned_only"])
    assert changed_lines(found.metrics[0]) == ["removed AND l.is_planned_readm = 0"]
    assert found.metrics[0].effect == "drifts"


async def test_a_difference_that_rounds_to_nothing_is_not_called_a_move(office: Office) -> None:
    found = await simulate(
        office, "linh.tran", metric="average_length_of_stay_days", without_filters=["exclude_test_patients"]
    )
    [impact] = found.metrics
    assert impact.change is not None
    assert 0 < abs(impact.change) < 0.005
    assert (impact.effect, impact.message) == (
        "drifts",
        "Still 4.53 days: the difference is too small to show.",
    )


async def test_a_development_over_time(office: Office) -> None:
    [impact] = (
        await simulate(office, "tomas.ruiz", metric="net_cash_collected_usd", without_filters=["succeeded_only"], by="month")
    ).metrics  # fmt: skip
    assert [column.grain for column in impact.columns] == ["month", None]
    assert len(impact.rows) == 12
    assert {str(row.group[0])[:7] for row in impact.rows} >= {"2025-12", "2026-11"}


async def test_small_groups_stay_hidden_on_both_sides(office: Office) -> None:
    found = await simulate(
        office, "linh.tran", metric=READMISSION, parameters={"lookback_days": 60}, by="department"
    )
    [row] = [row for row in found.metrics[0].rows if row.group == ["Palliative Care"]]
    assert (row.before, row.after, row.change) == ("<5 suppressed", "<5 suppressed", None)


# -- approved queries under a new definition -----------------------------------------------------------------------------


async def test_each_approved_query_is_told_what_happens_to_it(office: Office) -> None:
    drifting = await approved(office, "sofia.reyes", BY_WARD)
    other = await approved(office, "sofia.reyes", "What is the average length of stay by department?")
    own_way = await approved(
        office,
        "sofia.reyes",
        "Readmission rate, my way",
        """WITH back AS (SELECT DISTINCT l.idx_enc_id FROM his_readm_lnk AS l JOIN his_enc_hdr AS r ON r.enc_id = l.readm_enc_id
             WHERE l.gap_days BETWEEN 1 AND 30 AND l.is_planned_readm = 0 AND r.enc_sts <> 'CNCL')
           SELECT 100.0 * COUNT(b.idx_enc_id) / COUNT(*) AS readmission_rate_30d_pct FROM his_enc_hdr AS e
           JOIN his_pat_mstr AS p ON p.pat_id = e.pat_id LEFT JOIN back AS b ON b.idx_enc_id = e.enc_id
           WHERE e.enc_typ = 'IP' AND e.enc_sts = 'DSCH' AND e.dsch_disp_cd <> 'EXP' AND p.is_test_pat = 0
             AND e.dsch_ts < DATE '2026-10-31'""",
    )
    found = await simulate(office, "sofia.reyes", metric=READMISSION, parameters={"lookback_days": 60})
    by_id = {item.id: item for item in found.verified_queries}
    assert {name: by_id[name].effect for name in by_id} == {
        drifting: "drifts",
        other: "unaffected",
        own_way: "review",
    }

    drift = by_id[drifting]
    assert (drift.changed_rows, drift.total_rows) == (9, 10)
    assert drift.needs_approval
    assert "added l.gap_days <= 60" in changed_lines(drift)
    ward = next(row for row in drift.rows if row.group == ["Oncology"])
    assert ward.after == pytest.approx(
        oracles()[HOSPITAL].readmission_rate_30d_pct("department", window=60)["Oncology"]  # type: ignore[union-attr]
    )
    assert "Readmission window in days: 60 instead of 30" in by_id[own_way].message
    assert not by_id[other].needs_approval


async def test_a_change_that_makes_no_difference_says_so(office: Office) -> None:
    """A stay that is still running has no discharge date, so the average never counted it in the first place."""
    await approved(office, "sofia.reyes", "What is the average length of stay by department?")
    found = await simulate(
        office, "sofia.reyes", metric="average_length_of_stay_days", without_filters=["discharged_only"]
    )
    [metric], [query] = found.metrics, found.verified_queries
    assert (metric.effect, metric.message) == ("unaffected", "The change makes no difference to this metric.")
    assert (query.effect, query.changed_rows, query.rows) == ("unaffected", 0, [])
    assert query.total_rows > 5
    assert query.needs_approval  # the rows are the same, but nobody has approved this definition


# -- a column that goes away ---------------------------------------------------------------------------------------------


async def test_dropping_a_column_names_everything_that_reads_it(office: Office) -> None:
    broken = await approved(office, "sofia.reyes", BY_WARD)
    fine = await approved(office, "sofia.reyes", "What is the average length of stay by department?")
    found = await simulate(office, "sofia.reyes", without_column="his_readm_lnk.is_planned_readm")
    assert [(item.name, item.effect) for item in found.metrics] == [(READMISSION, "breaks")]
    assert found.metrics[0].before == pytest.approx(9.4167, abs=1e-4)
    assert {item.id: item.effect for item in found.verified_queries} == {broken: "breaks", fine: "unaffected"}
    assert found.verified_queries[0].id == broken  # the urgent ones first
    assert changed_lines(found.verified_queries[0]) == ["removed AND l.is_planned_readm = 0"]


async def test_the_same_name_in_another_table_is_not_marked(office: Office) -> None:
    found = await simulate(office, "tomas.ruiz", without_column="tbl_org_acct_mstr.is_del")
    impact = next(item for item in found.metrics if item.name == "arr_usd")
    assert impact.effect == "breaks"
    lines = [line.text for line in impact.diff if "is_del" in line.text]
    assert len(lines) > 1
    assert changed_lines(impact) == ["removed AND a.is_del = 0"]


async def test_losing_only_a_breakdown_is_not_breaking(office: Office) -> None:
    found = await simulate(office, "linh.tran", without_column="his_enc_hdr.pay_cls_cd")
    stay = next(item for item in found.metrics if item.name == "average_length_of_stay_days")
    assert (stay.effect, stay.message) == ("review", "Still works, but not broken down by payer class.")


async def test_losing_only_the_date_is_not_unaffected(office: Office) -> None:
    """The date of a metric is in its SQL only when somebody asks about a period, and so it was overlooked."""
    found = await simulate(office, "linh.tran", without_column="his_enc_hdr.adm_ts")
    volume = next(item for item in found.metrics if item.name == "encounter_volume_by_dept")
    assert (volume.effect, volume.message) == ("review", "Still works, but not broken down by period.")


async def test_a_column_that_would_be_found_elsewhere_needs_a_person(office: Office) -> None:
    """Without a table in front of it, `is_del` would silently mean the other table's flag."""
    query = await approved(
        office,
        "tomas.ruiz",
        "Seats of live subscriptions",
        "SELECT SUM(seat_qty) AS seats FROM tbl_sub_hdr_v2 AS s WHERE s.sts_cd = 'ACTV' AND s.is_del = 0 AND EXISTS "
        "(SELECT 1 FROM tbl_org_acct_mstr WHERE tbl_org_acct_mstr.acct_id = s.acct_id AND is_del = 0 "
        "AND acct_typ <> 'INTERNAL_QA')",
    )
    found = await simulate(office, "tomas.ruiz", without_column="tbl_org_acct_mstr.is_del")
    [impact] = [item for item in found.verified_queries if item.id == query]
    assert impact.effect == "review"
    assert "another table" in impact.message


@pytest.mark.parametrize("column", ["his_enc_hdr.pat_id", "his_diag_icd.icd10_cd", "his_diag_icd.diag_id"])
async def test_a_column_that_protects_people_cannot_be_dropped(office: Office, column: str) -> None:
    with pytest.raises(ValidationFailure, match="privacy rule"):
        await simulate(office, "sofia.reyes", without_column=column)


# -- who, and what is left behind ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("user", "change", "error"),
    [
        ("devon.price", {"metric": "arr_usd", "without_filters": ["x"]}, AuthorizationError),
        ("maya.chen", {}, ValidationFailure),
        ("maya.chen", {"metric": "nope", "parameters": {"a": 1}}, NotFoundError),
        ("linh.tran", {"metric": "claim_denial_rate_pct", "without_filters": ["x"]}, NotFoundError),  # closed to the role
        ("maya.chen", {"metric": "gross_logo_churn"}, ValidationFailure),
        ("maya.chen", {"metric": "gross_logo_churn", "parameters": {"window_months": 12}}, ValidationFailure),
        ("maya.chen", {"metric": "gross_logo_churn", "parameters": {"window_months": 1000}}, ValidationFailure),
        ("maya.chen", {"metric": "gross_logo_churn", "parameters": {"window_months": 6.5}}, ValidationFailure),
        ("maya.chen", {"metric": "gross_logo_churn", "parameters": {"months": 6}}, ValidationFailure),
        ("maya.chen", {"metric": "gross_logo_churn", "without_filters": ["nope"]}, ValidationFailure),
        ("maya.chen", {"metric": "gross_logo_churn", "parameters": {"window_months": 6}, "by": "shoe_size"}, ValidationFailure),
        ("maya.chen", {"metric": "gross_logo_churn", "parameters": {"window_months": 6}, "by": "month"}, ValidationFailure),
        ("maya.chen", {"metric": "arr_usd", "without_column": "tbl_org_acct_mstr.is_del"}, ValidationFailure),
        ("maya.chen", {"without_column": "tbl_org_acct_mstr.nope"}, NotFoundError),
        ("maya.chen", {"without_column": "tbl_org_acct_mstr.billing_email"}, NotFoundError),  # restricted
        ("maya.chen", {"without_column": "tbl_emp_hr_comp.dept_cd"}, NotFoundError),  # closed table
        ("maya.chen", {"without_column": "tenant_id"}, NotFoundError),
    ],
)  # fmt: skip
async def test_what_a_simulation_refuses(
    office: Office, user: str, change: dict[str, Any], error: type[Exception]
) -> None:
    with pytest.raises(error):
        await simulate(office, user, **change)


async def test_queries_about_closed_data_are_counted_and_not_shown(office: Office) -> None:
    secret = "How many diagnoses are recorded?"
    await approved(office, "sofia.reyes", secret, "SELECT COUNT(*) AS n FROM his_diag_icd AS x JOIN his_enc_hdr AS e "
                   "ON e.enc_id = x.enc_id WHERE e.enc_sts <> 'CNCL'")  # fmt: skip
    found = await simulate(office, "marcus.webb", metric=READMISSION, parameters={"lookback_days": 60})
    assert (found.verified_queries, found.hidden_queries) == ([], 1)
    assert secret not in found.model_dump_json()


async def test_a_simulation_changes_nothing_but_the_audit_trail(office: Office) -> None:
    before = load_registry().get(SAAS).fingerprint
    found = await simulate(office, "maya.chen", metric="gross_logo_churn", parameters={"window_months": 6})
    assert (
        load_registry().get(SAAS).fingerprint == before == found.fingerprint_before != found.fingerprint_after
    )
    [event] = await office.store.events(SAAS)
    assert (event.action, event.actor) == ("simulator.run", "maya.chen")
    assert event.detail["change"] == ["Look-back in months: 6 instead of 12"]
    assert (await verify_tenant(office.store, SAAS)).status == "intact"
