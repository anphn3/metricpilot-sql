"""The benchmark is only as good as its gold answers, so they are checked against something that is not SQL."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from datetime import date
from functools import cache
from typing import Any

import duckdb
import pytest

from evals.generate_datasets import DATASETS, FILES, records, render
from evals.oracle import Groups, HospitalOracle, SaasOracle
from scripts.warehouse_data import build
from tests.conftest import HOSPITAL, SAAS, WAREHOUSE, load_registry


@cache
def cases() -> dict[str, dict[str, Any]]:
    lines = [
        line
        for name, _ in FILES.values()
        for line in (DATASETS / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    return {case["id"]: case for case in map(json.loads, lines)}


@cache
def saas() -> SaasOracle:
    return SaasOracle(build(), SAAS)


@cache
def hospital() -> HospitalOracle:
    return HospitalOracle(build(), HOSPITAL)


def test_the_benchmark_is_stratified_as_specified() -> None:
    assert Counter(case["category"] for case in cases().values()) == {
        "simple": 20, "kpi": 25, "multi_hop": 15, "adversarial": 10, "rbac_pii": 10,
    }  # fmt: skip
    assert Counter(case["tenant"] for case in cases().values()) == {SAAS: 45, HOSPITAL: 35}


def test_every_kpi_is_asked_for() -> None:
    asked = {case["metric"] for case in cases().values() if case["category"] == "kpi"}
    assert asked == {kpi.name for tenant in load_registry() for kpi in tenant.kpis}


@pytest.mark.parametrize("tenant", FILES)
def test_the_committed_files_are_what_the_warehouse_gives(tenant: str) -> None:
    name, written = FILES[tenant]
    with duckdb.connect(str(WAREHOUSE), read_only=True) as connection:
        fresh = render(records(connection, tenant, written))
    assert (DATASETS / f"{name}.jsonl").read_text(encoding="utf-8") == fresh


ORACLE: dict[str, Callable[[], Groups]] = {
    "saas-k01": lambda: saas().mrr_usd(),
    "saas-k02": lambda: saas().mrr_usd("segment"),
    "saas-k03": lambda: {"": 12 * saas().mrr_usd(day=date(2026, 6, 30))[""]},
    "saas-k05": lambda: saas().net_revenue_retention("region"),
    "saas-k06": lambda: saas().gross_logo_churn(months=6),
    "saas-k10": lambda: saas().cac_payback_months(),
    "saas-k11": lambda: saas().active_seats_by_tier(),
    "saas-k14": lambda: {"": saas().net_revenue_retention("industry", months=6)["HLT"]},
    "hosp-k01": lambda: hospital().readmission_rate_30d_pct(),
    "hosp-k02": lambda: hospital().readmission_rate_30d_pct("department"),
    "hosp-k05": lambda: hospital().er_wait_time_p95_min("acuity"),
    "hosp-k06": lambda: hospital().claim_denial_rate_pct("payer"),
    "hosp-k07": lambda: {"": hospital().net_revenue_per_encounter_usd("encounter_type")["OP"]},
    "hosp-k09": lambda: hospital().readmission_rate_30d_pct(window=60),
    "hosp-k10": lambda: {"": hospital().average_length_of_stay_days("age_group")["SNR"]},
}


@pytest.mark.parametrize("case_id", ORACLE)
def test_gold_answers_agree_with_the_python_oracle(case_id: str) -> None:
    with duckdb.connect(str(WAREHOUSE), read_only=True) as connection:
        rows = connection.execute(cases()[case_id]["gold_sql"][0]).fetchall()
    found = {str(row[0]) if len(row) > 1 else "": float(row[-1]) for row in rows}
    assert found == pytest.approx(ORACLE[case_id](), rel=1e-9)
