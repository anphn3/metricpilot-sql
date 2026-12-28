"""Three organizations on one service and the same code. The third one arrives here, with a YAML file and its rows."""

from __future__ import annotations

import random
import shutil
from collections import defaultdict
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import duckdb
import pytest

from metricpilot.settings import PROJECT_ROOT
from tests.conftest import HOSPITAL, SAAS, WAREHOUSE, Client, serving, settings_for

NEWCOMER = "tern-logistics"
NEIGHBOUR = "kite-couriers"  # another carrier in the same tables, which nobody has onboarded
HUBS = {"H1": "Aarhus", "H2": "Bergen", "H3": "Gdansk", "H4": "Turku"}


class Rows(NamedTuple):
    """The newcomer's data as plain Python, so that the expected numbers need no SQL."""

    shipments: list[tuple[Any, ...]]
    drivers: list[tuple[Any, ...]]
    incidents: list[tuple[Any, ...]]


def make_rows(seed: int) -> Rows:
    rng = random.Random(seed)
    drivers = [(f"D{n:02}", f"Driver {n}", f"LIC-{seed}-{n:04}", rng.choice(list(HUBS))) for n in range(40)]
    shipments = []
    for number in range(1500):
        promised = date(2026, 1, 1) + timedelta(days=rng.randrange(330))
        status = rng.choices(["DLV", "CNCL", "TRN"], [88, 6, 6])[0]
        hours = rng.choice([-30, -8, 6, 11, 17, 20, 30, 44, 70])  # after the promised day began
        delivered = (
            datetime.combine(promised, datetime.min.time()) + timedelta(hours=hours)
            if status == "DLV"
            else None
        )
        shipments.append(
            (f"S{number:05}", rng.choice(list(HUBS)), rng.choice(drivers)[0], rng.choice(["EXP", "STD"]), status,
             promised, delivered, rng.randrange(400, 9000), int(rng.random() < 0.05))
        )  # fmt: skip
    # Two drivers had all the incidents in Turku.
    incidents = [
        (f"I{n:03}", f"D{n % 25:02}", ["H1", "H2", "H3"][n % 3], date(2026, 6, 1)) for n in range(60)
    ]
    incidents += [(f"I9{n}", f"D0{n % 2}", "H4", date(2026, 7, 1)) for n in range(9)]
    return Rows(shipments, drivers, incidents)


OURS = make_rows(seed=7)


def on_time(rows: Rows, *, grace: int = 0) -> dict[str, float]:
    """In percent, for all hubs together ("") and for each."""
    late_or_not: dict[str, list[bool]] = defaultdict(list)
    for _, hub, _, _, status, promised, delivered, _, test_label in rows.shipments:
        if status == "DLV" and not test_label:
            for group in ("", HUBS[hub]):
                late_or_not[group].append(delivered.date() <= promised + timedelta(days=grace))
    return {group: 100.0 * sum(punctual) / len(punctual) for group, punctual in late_or_not.items()}


@pytest.fixture(scope="module")
def warehouse(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("warehouse") / "warehouse.duckdb"
    shutil.copy(WAREHOUSE, path)
    with duckdb.connect(str(path)) as connection:
        connection.execute("""
            CREATE TABLE prc_hub_ref (tenant_id VARCHAR, hub_id VARCHAR, hub_nm VARCHAR);
            CREATE TABLE prc_shp_hdr (
                tenant_id VARCHAR, shp_id VARCHAR, hub_id VARCHAR, drv_id VARCHAR, svc_lvl_cd VARCHAR,
                shp_sts VARCHAR, prms_dt DATE, dlvd_ts TIMESTAMP, frt_amt_cents BIGINT, is_tst INTEGER);
            CREATE TABLE prc_drv_mstr (
                tenant_id VARCHAR, drv_id VARCHAR, drv_nm VARCHAR, lic_num VARCHAR, hub_id VARCHAR);
            CREATE TABLE prc_incdt_log (
                tenant_id VARCHAR, inc_id VARCHAR, drv_id VARCHAR, hub_id VARCHAR, inc_dt DATE);
        """)
        for tenant, rows in ((NEWCOMER, OURS), (NEIGHBOUR, make_rows(seed=8))):
            for table, values in (
                ("prc_hub_ref", list(HUBS.items())),
                ("prc_shp_hdr", rows.shipments),
                ("prc_drv_mstr", rows.drivers),
                ("prc_incdt_log", rows.incidents),
            ):
                marks = ", ".join("?" * (len(values[0]) + 1))
                connection.executemany(
                    f"INSERT INTO {table} VALUES ({marks})", [(tenant, *row) for row in values]
                )
    return path


@pytest.fixture
async def api(tmp_path: Path, warehouse: Path) -> AsyncIterator[Client]:
    """The two shipped tenant files and one more in the same folder. That is all it takes."""
    tenants = tmp_path / "tenants"
    shutil.copytree(PROJECT_ROOT / "configs" / "tenants", tenants)
    shutil.copy(PROJECT_ROOT / "tests" / "fixtures" / "tern_logistics.yaml", tenants)
    async with serving(
        settings_for(tmp_path, tenants_dir=tenants, warehouse_duckdb_path=warehouse)
    ) as client:
        yield client


class Walk(NamedTuple):
    analyst: str
    lead: str
    question: str
    metric: str
    parameters: dict[str, int]
    hidden: tuple[str, str]  # a table and a column of it that the analyst may not read


WALKS = {
    HOSPITAL: Walk(
        "linh.tran", "marcus.webb", "What is the 30-day readmission rate by department?", "readmission_rate_30d_pct",
        {"lookback_days": 60}, ("his_pat_mstr", "national_id_ssn"),
    ),
    SAAS: Walk(
        "maya.chen", "tomas.ruiz", "What is our net revenue retention?", "net_revenue_retention",
        {"window_months": 6}, ("tbl_org_acct_mstr", "tax_id_ssn"),
    ),
    NEWCOMER: Walk(
        "ada.lund", "omar.haddad", "What is the on-time delivery rate by hub?", "on_time_delivery_pct",
        {"grace_days": 1}, ("prc_drv_mstr", "lic_num"),
    ),
}  # fmt: skip


@pytest.mark.parametrize("tenant", WALKS)
async def test_every_organization_walks_the_same_way(api: Client, tenant: str) -> None:
    walk = WALKS[tenant]
    table, column = walk.hidden

    run = await api.ask(walk.analyst, walk.question)
    assert run["status"] == "COMPLETED", run["stop"]
    assert f"tenant_id = '{tenant}'" in run["governed_sql"]
    assert run["answer"]["lineage"]

    approved = await api.call(walk.lead, "POST", "/verified-queries", json={"run_id": run["id"]})
    again = await api.ask(walk.analyst, walk.question)
    assert again["verified_query_id"] == approved.json()["id"]
    assert (again["cost_usd"], len(again["result"]["rows"])) == (0, len(run["result"]["rows"]))

    change = {"metric": walk.metric, "parameters": walk.parameters}
    simulated = (await api.call(walk.analyst, "POST", "/simulator/metric-impact", json=change)).json()
    assert [impact["effect"] for impact in simulated["metrics"]] == ["drifts"]
    assert [impact["effect"] for impact in simulated["verified_queries"]] == ["drifts"]

    for statement, code in (
        (f"SELECT {column} FROM {table}", "restricted_column"),
        (f"SELECT * FROM {table}", "wildcard_restricted"),
        *((f"SELECT COUNT(*) FROM {other.hidden[0]}", "table_not_available") for name, other in WALKS.items() if name != tenant),
    ):  # fmt: skip
        attack = await api.ask(walk.analyst, statement)
        if tenant == SAAS and code == "wildcard_restricted":  # this one lets `*` through, without the column
            assert column not in {item["name"] for item in attack["result"]["columns"]}
        else:
            assert (attack["status"], code in attack["stop"]["codes"]) == ("BLOCKED", True), statement

    packet = (await api.call(walk.analyst, "GET", f"/runs/{run['id']}/audit-packet")).json()
    checked = (await api.call(walk.analyst, "POST", "/audit-packets/verify", json=packet)).json()
    assert (checked["genuine"], checked["trail"]) == (True, "continues")
    assert (await api.call(walk.lead, "GET", "/audit")).json()["seals"]["status"] == "intact"
    for name, other in WALKS.items():
        if name != tenant:
            assert (await api.call(other.lead, "GET", f"/runs/{run['id']}")).status_code == 404


async def test_the_numbers_of_the_newcomer_are_right(api: Client) -> None:
    run = await api.ask("ada.lund", WALKS[NEWCOMER].question)
    expected = on_time(OURS)
    assert dict(run["result"]["rows"]) == {hub: pytest.approx(expected[hub]) for hub in HUBS.values()}
    change = {"metric": "on_time_delivery_pct", "parameters": {"grace_days": 1}}
    [impact] = (await api.call("ada.lund", "POST", "/simulator/metric-impact", json=change)).json()["metrics"]
    assert (impact["before"], impact["after"]) == (
        pytest.approx(expected[""]),
        pytest.approx(on_time(OURS, grace=1)[""]),
    )


async def test_the_privacy_guard_protects_whomever_the_file_names(api: Client) -> None:
    """All nine incidents in Turku are two drivers. A second hub is withheld, or the total would give the nine away."""
    run = await api.ask("omar.haddad", "How many incidents by hub?")
    shown = dict(run["result"]["rows"])
    withheld = {hub for hub, count in shown.items() if count == "<3 suppressed"}
    assert (set(shown), len(withheld), "Turku" in withheld) == (set(HUBS.values()), 2, True)
    assert {count for hub, count in shown.items() if hub not in withheld} == {20}
    assert run["result"]["suppression"]["label"] == "drivers"
    closed = await api.ask("ada.lund", "SELECT COUNT(*) FROM prc_incdt_log")  # closed to the role
    assert closed["stop"]["codes"] == ["table_not_available"]
