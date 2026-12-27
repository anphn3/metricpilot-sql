"""Is a metric used the way it is defined, and can a changed definition be carried over to an approved query?"""

from __future__ import annotations

from collections.abc import Callable
from itertools import product

import pytest

from metricpilot.semantic.compiler import compile_kpi, parse_fragment
from metricpilot.semantic.config import Kpi, TenantModel
from metricpilot.sql.definition import carry_over
from tests.conftest import HOSPITAL, SAAS, Desk, load_registry

AUDITOR = {SAAS: "ingrid.holm", HOSPITAL: "sofia.reyes"}


def kpis() -> list[tuple[str, str]]:
    return [(tenant.tenant_id, kpi.name) for tenant in load_registry() for kpi in tenant.kpis]


def get(tenant_id: str, name: str) -> tuple[TenantModel, Kpi]:
    tenant = load_registry().get(tenant_id)
    return tenant, tenant.kpi(name)


def without(kpi: Kpi, filter_id: str) -> Kpi:
    return kpi.model_copy(update={"filters": tuple(item for item in kpi.filters if item.id != filter_id)})


@pytest.mark.parametrize(("tenant_id", "name"), kpis())
def test_a_compiled_metric_follows_its_own_definition(
    desk: Callable[..., Desk], tenant_id: str, name: str
) -> None:
    tenant, kpi = get(tenant_id, name)
    for dimension in [(), *((item.name,) for item in kpi.dimensions)]:
        sql = compile_kpi(kpi, as_of=tenant.warehouse.as_of, dimensions=dimension).sql("postgres")
        [use] = desk(AUDITOR[tenant_id]).check(sql).metrics
        assert {item.id: item.state for item in use.filters} == {item.id: "applied" for item in kpi.filters}


@pytest.mark.parametrize(
    ("tenant_id", "name", "filter_id"),
    [(t, n, item.id) for t, n in kpis() for item in get(t, n)[1].filters],
)
def test_leaving_out_a_condition_is_noticed(
    desk: Callable[..., Desk], tenant_id: str, name: str, filter_id: str
) -> None:
    tenant, kpi = get(tenant_id, name)
    sql = compile_kpi(without(kpi, filter_id), as_of=tenant.warehouse.as_of).sql("postgres")
    verdict = desk(AUDITOR[tenant_id]).check(sql)
    [use] = verdict.metrics
    state = {item.id: item.state for item in use.filters}
    assert state.pop(filter_id) != "applied"
    assert set(state.values()) == {"applied"}
    # A column that another condition of the query already decides about is not reported as forgotten.
    if "missing" in {item.state for item in use.filters}:
        assert any(item.code.endswith(f":{filter_id}") for item in verdict.advice)


@pytest.mark.parametrize(
    ("condition", "state"),
    [
        ("is_del = 0 AND acct_typ <> 'INTERNAL_QA'", "applied"),
        ("acct_typ = 'INTERNAL_QA' AND is_del = 0", "different"),  # the opposite, with the same words
        ("is_del = 0 AND acct_typ IN ('INTERNAL_QA')", "different"),
        ("is_del = 0", "missing"),
    ],
)
def test_the_opposite_of_a_condition_is_not_the_condition(
    desk: Callable[..., Desk], condition: str, state: str
) -> None:
    verdict = desk("maya.chen").check(f"SELECT COUNT(*) FROM tbl_org_acct_mstr WHERE {condition}")
    [use] = [item for item in verdict.table_filters if "INTERNAL_QA" in item.sql]
    assert use.state == state
    assert (state == "missing") is bool(verdict.advice)


def test_a_table_that_only_lends_a_name_needs_no_filter(desk: Callable[..., Desk]) -> None:
    sql = """SELECT d.dept_nm, COUNT(*) FROM his_enc_hdr AS e JOIN his_dept_ward AS d ON d.dept_id = e.dept_id
             WHERE e.enc_sts <> 'CANCELLED' GROUP BY d.dept_nm"""
    states = {(item.table, item.id): item.state for item in desk("linh.tran").check(sql).table_filters}
    assert {state for (table, _), state in states.items() if table == "his_dept_ward"} == {"not_needed"}


def test_conditions_are_recognised_whatever_the_query_calls_them(desk: Callable[..., Desk]) -> None:
    """Other aliases, a CTE, a derived table, a condition moved into the join: still the same metric."""
    verdict = desk("maya.chen").sandbox.check(
        """
        WITH live AS (
          SELECT sub.acct_id AS customer, sub.rcr_amt_cents / CASE WHEN sub.bill_frq_cd = 'A' THEN 1200.0 ELSE 100.0 END
                 * rate.usd_rt AS usd
          FROM tbl_sub_hdr_v2 sub
          JOIN tbl_fx_rt_dly rate ON rate.ccy_cd = sub.ccy_cd AND rate.rt_dt = DATE '2026-11-30' AND sub.sts_cd <> 'TRL'
          WHERE sub.is_del = 0 AND sub.strt_dt <= rate.rt_dt AND (sub.end_dt IS NULL OR sub.end_dt > rate.rt_dt))
        SELECT SUM(live.usd) AS total FROM live
        JOIN (SELECT acct_id AS id FROM tbl_org_acct_mstr WHERE is_del = 0 AND acct_typ <> 'INTERNAL_QA') real_ones
          ON real_ones.id = live.customer""",
        metrics=["mrr_usd"],
    )
    [use] = verdict.metrics
    assert {item.state for item in use.filters} == {"applied"}
    assert verdict.advice == []


def test_a_claimed_metric_is_checked_even_under_another_name(desk: Callable[..., Desk]) -> None:
    sql = """SELECT SUM(s.rcr_amt_cents) / 100.0 AS total FROM tbl_sub_hdr_v2 s
             WHERE s.is_del = 0 AND s.sts_cd <> 'TRL'"""
    verdict = desk("maya.chen").sandbox.check(sql, metrics=["mrr_usd", "no_such_metric"])
    [use] = verdict.metrics
    assert {item.id: item.state for item in use.filters} == {
        "exclude_trials": "applied",
        "exclude_deleted_subscriptions": "applied",
        "exclude_deleted_accounts": "missing",
        "exclude_internal_accounts": "missing",
    }
    codes = {item.code for item in verdict.advice}
    assert {"metric_filter:exclude_internal_accounts", "metric_measure"} <= codes
    [measure] = [item for item in verdict.advice if item.code == "metric_measure"]
    assert "bill_frq_cd, usd_rt" in measure.message


def test_a_conditional_count_does_not_stand_in_for_a_filter(desk: Callable[..., Desk]) -> None:
    """`CASE WHEN status = 'DENY'` mentions the status, but pending claims are still in the denominator."""
    tenant, kpi = get(HOSPITAL, "claim_denial_rate_pct")
    sql = compile_kpi(without(kpi, "decided_only"), as_of=tenant.warehouse.as_of).sql("postgres")
    verdict = desk("marcus.webb").check(sql)
    assert "metric_filter:decided_only" in {item.code for item in verdict.advice}


# -- carrying a change over ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("tenant_id", "name"), kpis())
def test_a_dropped_condition_is_dropped_from_an_existing_query(tenant_id: str, name: str) -> None:
    tenant, kpi = get(tenant_id, name)
    as_of = tenant.warehouse.as_of
    sql = compile_kpi(kpi, as_of=as_of).sql("postgres")
    for item in kpi.filters:
        carried = carry_over(sql, tenant, kpi, dropped=[item.id])
        assert carried.not_found == []
        assert parse_fragment(carried.sql) == parse_fragment(
            compile_kpi(without(kpi, item.id), as_of=as_of).sql("postgres")
        )


@pytest.mark.parametrize(
    ("tenant_id", "name", "parameter"),
    [(t, n, parameter) for t, n in kpis() for parameter in get(t, n)[1].parameters],
)
def test_a_changed_parameter_reaches_an_existing_query(tenant_id: str, name: str, parameter: str) -> None:
    tenant, kpi = get(tenant_id, name)
    as_of = tenant.warehouse.as_of
    dimensions = [(), *((item.name,) for item in kpi.dimensions)]
    for dimension, value in product(
        dimensions, (kpi.parameters[parameter].minimum, kpi.parameters[parameter].maximum)
    ):
        sql = compile_kpi(kpi, as_of=as_of, dimensions=dimension).sql("postgres")
        carried = carry_over(sql, tenant, kpi, parameters={parameter: value})
        wanted = compile_kpi(kpi, as_of=as_of, dimensions=dimension, parameters={parameter: value})
        assert carried.not_found == []
        assert parse_fragment(carried.sql) == parse_fragment(wanted.sql("postgres"))


def test_only_the_number_that_belongs_to_the_definition_changes() -> None:
    """The 30 in `gap_days <= 30` is the window. The 30 somebody added about something else is not."""
    tenant, kpi = get(HOSPITAL, "readmission_rate_30d_pct")
    query = compile_kpi(kpi, as_of=tenant.warehouse.as_of).where("LENGTH(e.enc_id) < 30")
    carried = carry_over(query.sql("postgres"), tenant, kpi, parameters={"lookback_days": 14})
    assert "LENGTH(e.enc_id) < 30" in carried.sql
    assert "l.gap_days <= 14" in carried.sql
    assert "- 14 * INTERVAL '1 DAY'" in carried.sql


def test_a_query_written_another_way_is_left_for_a_person() -> None:
    tenant, kpi = get(HOSPITAL, "readmission_rate_30d_pct")
    sql = "SELECT AVG(gap_days) FROM his_readm_lnk WHERE is_planned_readm = 0"
    carried = carry_over(sql, tenant, kpi, parameters={"lookback_days": 14}, dropped=["alive_at_discharge"])
    assert carried.applied == []
    assert len(carried.not_found) == 2
    assert parse_fragment(carried.sql) == parse_fragment(sql)
