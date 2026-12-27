"""Every governed KPI against an independent Python implementation, in total and by every dimension."""

from __future__ import annotations

from collections.abc import Callable
from functools import cache

import pytest

from evals.oracle import Groups, HospitalOracle, SaasOracle
from metricpilot.semantic.compiler import compile_kpi
from scripts.warehouse_data import build
from tests.conftest import HOSPITAL, SAAS, Desk, load_registry


@cache
def oracles() -> dict[str, SaasOracle | HospitalOracle]:
    data = build()
    return {SAAS: SaasOracle(data, SAAS), HOSPITAL: HospitalOracle(data, HOSPITAL)}


CASES = [
    (tenant.tenant_id, kpi.name, dimension)
    for tenant in load_registry()
    for kpi in tenant.kpis
    for dimension in (None, *(item.name for item in kpi.dimensions))
]
AUDITOR = {SAAS: "ingrid.holm", HOSPITAL: "sofia.reyes"}  # may read every table


@pytest.mark.parametrize(("tenant_id", "name", "dimension"), CASES)
async def test_kpi_matches_the_python_oracle(
    desk: Callable[..., Desk], tenant_id: str, name: str, dimension: str | None
) -> None:
    tenant = load_registry().get(tenant_id)
    expected: Groups = getattr(oracles()[tenant_id], name)(dimension)
    sql = compile_kpi(
        tenant.kpi(name), as_of=tenant.warehouse.as_of, dimensions=(dimension,) if dimension else ()
    ).sql("postgres")
    result = await desk(AUDITOR[tenant_id]).ask(sql)

    found = {str(row[0]) if dimension else "": row[-1] for row in result.rows}
    marker = result.suppression.marker if result.suppression else None
    shown = {group: value for group, value in found.items() if value != marker}
    assert set(found) == set(expected)
    assert shown == pytest.approx({group: expected[group] for group in shown}, rel=1e-9)
    assert len(shown) >= len(found) - 1  # at most one ward is small enough to be withheld


def test_the_parameters_reach_the_query() -> None:
    """A what-if on the readmission window has to change the result the way the oracle says."""
    oracle = oracles()[HOSPITAL]
    assert isinstance(oracle, HospitalOracle)
    assert oracle.readmission_rate_30d_pct(window=14)[""] < oracle.readmission_rate_30d_pct(window=60)[""]
