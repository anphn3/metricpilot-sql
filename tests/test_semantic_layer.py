"""The declarative model: bad files fail at load time, definitions compile, and nobody sees more than their role."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import suppress
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from metricpilot.core.auth import principal_for
from metricpilot.core.errors import AuthenticationError, ConfigError
from metricpilot.semantic.access import AccessView
from metricpilot.semantic.compiler import Period, compile_kpi, month_ends
from metricpilot.semantic.config import TenantRegistry, load_tenant
from metricpilot.settings import PROJECT_ROOT
from tests.conftest import HOSPITAL, SAAS, load_registry, view_of

HOSPITAL_FILE = PROJECT_ROOT / "configs" / "tenants" / "hospital_ops.yaml"
CARRIER_FILE = PROJECT_ROOT / "tests" / "fixtures" / "tern_logistics.yaml"


@pytest.fixture(scope="module")
def raw() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(HOSPITAL_FILE.read_text(encoding="utf-8"))
    return loaded


def _table(document: dict[str, Any], name: str) -> dict[str, Any]:
    found: dict[str, Any] = next(item for item in document["tables"] if item["name"] == name)
    return found


def _kpi(document: dict[str, Any], name: str) -> dict[str, Any]:
    found: dict[str, Any] = next(item for item in document["kpis"] if item["name"] == name)
    return found


BREAKS: dict[str, tuple[Callable[[dict[str, Any]], Any], str]] = {
    "a KPI reads a column that does not exist": (
        lambda d: _kpi(d, "average_length_of_stay_days").update(measure="AVG(e.no_such_col)"),
        "average_length_of_stay_days",
    ),
    "a KPI fragment does not parse": (
        lambda d: _kpi(d, "average_length_of_stay_days").update(measure="AVG((("),
        "average_length_of_stay_days",
    ),
    "a default filter names an unknown column": (
        lambda d: _table(d, "his_enc_hdr")["default_filters"][0].update(sql="nope = 1"),
        "his_enc_hdr filter",
    ),
    "a default filter gives a restricted column away": (
        lambda d: _table(d, "his_pat_mstr")["default_filters"][0].update(sql="vip_flag = 0"),
        "vip_flag is restricted",
    ),
    "a role may read a table that is not declared": (
        lambda d: d["roles"][0]["tables"].append("his_secret"),
        "unknown table",
    ),
    "a user has a role that is not declared": (lambda d: d["users"][0].update(role="boss"), "unknown role"),
    "a join points nowhere": (lambda d: d["joins"][0].update(right="his_nowhere"), "unknown table"),
    "the tenant column is declared like any other": (
        lambda d: _table(d, "his_enc_hdr")["columns"].append(
            {"name": "tenant_id", "type": "text", "description": "x"}
        ),
        "the sandbox owns that column",
    ),
    "a protected table lacks its subject": (
        lambda d: d["k_anonymity"]["tables"]["his_enc_hdr"].update(subject="patient"),
        "does not declare",
    ),
    "a key is misspelled": (lambda d: d["guardrails"].update(max_row=10), "max_row"),
    "a parameter's default is outside its range": (
        lambda d: _kpi(d, "readmission_rate_30d_pct")["parameters"]["lookback_days"].update(default=400),
        "default must lie",
    ),
}


PROSE = {"description", "label", "reason", "synonyms", "caveats", "display_name", "title", "industry"}


def _places(node: Any, kind: str = "") -> Iterator[tuple[str, Any, Any, str]]:
    """What kind of place, the container, the key and the text of everything that can name a table or a column."""
    for key, value in node.items() if isinstance(node, dict) else enumerate(node):
        place = f"{kind}.{key}" if isinstance(node, dict) else kind
        if key in PROSE or place in (".tables.name", ".tables.columns.name"):  # these declare the names
            continue
        if isinstance(value, dict | list):
            yield from _places(value, place)
        elif isinstance(value, str):
            yield place, node, key, value


@pytest.mark.parametrize("path", [HOSPITAL_FILE, CARRIER_FILE], ids=lambda path: path.stem)
def test_no_misspelled_name_loads(tmp_path: Path, path: Path) -> None:
    """One typo in every kind of place. A metric with a typo in its FROM used to be there for nobody, and one with a
    typo in its date broke when somebody asked about a month."""
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    tables = {table["name"] for table in document["tables"]}
    columns = {column["name"] for table in document["tables"] for column in table["columns"]}
    broken, tried, loaded = tmp_path / "broken.yaml", set(), []
    for kind, node, key, text in _places(document):
        for name in re.findall(r"\b[a-z]\w+\b", text):
            if name not in tables | columns or (kind, name in tables) in tried:
                continue
            tried.add((kind, name in tables))
            node[key] = re.sub(rf"\b{name}\b", f"{name}_zz", text, count=1)
            broken.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
            node[key] = text
            with suppress(ConfigError):
                load_tenant(broken)
                loaded.append((kind, name))
    assert len(tried) > 15
    assert loaded == []


@pytest.mark.parametrize("name", BREAKS)
def test_a_broken_tenant_file_does_not_load(tmp_path: Path, raw: dict[str, Any], name: str) -> None:
    breaks, message = BREAKS[name]
    document = deepcopy(raw)
    breaks(document)
    path = tmp_path / "broken.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_tenant(path)


def test_a_changed_copy_forgets_what_the_original_had_cached() -> None:
    """The simulator works on changed copies. With the old fingerprint they would get the old definitions."""
    tenant = load_registry().get(HOSPITAL)
    before, tables = tenant.fingerprint, tenant.tables_by_name
    changed = tenant.model_copy(update={"tables": tenant.tables[:-1], "kpis": tenant.kpis[:-1]})
    assert changed.fingerprint != before == tenant.fingerprint
    assert set(tables) - set(changed.tables_by_name) == {tenant.tables[-1].name}
    assert tenant.kpis[-1].name not in changed.kpis_by_name


def test_the_unbroken_copy_loads(tmp_path: Path, raw: dict[str, Any]) -> None:
    path = tmp_path / "copy.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    assert load_tenant(path).fingerprint == load_registry().get(HOSPITAL).fingerprint


def test_two_tenants_and_their_shape() -> None:
    registry = load_registry()
    saas, hospital = registry.get(SAAS), registry.get(HOSPITAL)
    assert (len(saas.tables), len(saas.kpis)) == (10, 8)
    assert (len(hospital.tables), len(hospital.kpis)) == (9, 7)
    with pytest.raises(ConfigError):
        registry.get("nobody")
    with pytest.raises(ConfigError, match="declared twice"):
        TenantRegistry([saas, saas])


# -- compiling -----------------------------------------------------------------------------------------------------------


def test_a_period_is_half_open_and_filters_by_the_kpi_date() -> None:
    tenant = load_registry().get(HOSPITAL)
    sql = compile_kpi(
        tenant.kpi("average_length_of_stay_days"),
        as_of=tenant.warehouse.as_of,
        period=Period(date(2026, 10, 1), date(2026, 11, 1)),
        grain="month",
        dimensions=["department"],
    ).sql("postgres")
    assert "e.dsch_ts >= CAST('2026-10-01' AS DATE)" in sql
    assert "e.dsch_ts < CAST('2026-11-01' AS DATE)" in sql
    assert sql.index("AS period") < sql.index("AS department") < sql.index("AS average_length_of_stay_days")


def test_a_snapshot_kpi_over_months_reads_month_ends() -> None:
    assert month_ends(Period(date(2026, 1, 1), date(2026, 4, 1)), "month") == [
        date(2026, 1, 31),
        date(2026, 2, 28),
        date(2026, 3, 31),
    ]
    assert month_ends(Period(date(2025, 1, 1), date(2026, 1, 1)), "quarter")[-1] == date(2025, 12, 31)
    tenant = load_registry().get(SAAS)
    sql = compile_kpi(
        tenant.kpi("mrr_usd"),
        as_of=tenant.warehouse.as_of,
        period=Period(date(2026, 9, 1), date(2026, 11, 1)),
        grain="month",
    ).sql("postgres")
    assert "fx.rt_dt IN (CAST('2026-09-30' AS DATE), CAST('2026-10-31' AS DATE))" in sql


def test_a_dimension_can_filter_without_breaking_down() -> None:
    tenant = load_registry().get(SAAS)
    query = compile_kpi(
        tenant.kpi("mrr_usd"), as_of=tenant.warehouse.as_of, where={"plan_tier": ["TEAM", "O'NEIL"]}
    )
    sql = query.sql("postgres")
    assert "JOIN tbl_plan_cat AS p" in sql
    assert "p.tier_cd IN ('TEAM', 'O''NEIL')" in sql  # a value is a literal, whatever it holds
    assert "GROUP BY" not in sql


def test_parameters_are_checked_by_name() -> None:
    tenant = load_registry().get(HOSPITAL)
    kpi = tenant.kpi("readmission_rate_30d_pct")
    sql = compile_kpi(kpi, as_of=tenant.warehouse.as_of, parameters={"lookback_days": 14}).sql("postgres")
    assert "l.gap_days <= 14" in sql
    with pytest.raises(ConfigError, match="no parameter"):
        compile_kpi(kpi, as_of=tenant.warehouse.as_of, parameters={"window": 14})
    with pytest.raises(ConfigError, match="no dimension"):
        compile_kpi(kpi, as_of=tenant.warehouse.as_of, dimensions=["postcode"])


# -- who sees what -------------------------------------------------------------------------------------------------------


def test_a_role_only_sees_its_tables_and_the_kpis_they_support() -> None:
    analyst, finance = view_of("linh.tran"), view_of("marcus.webb")
    assert "his_clm_hdr" not in analyst.tables
    assert "claim_denial_rate_pct" not in analyst.kpis
    assert "claim_denial_rate_pct" in finance.kpis
    assert "er_wait_time_p95_min" not in finance.kpis
    assert all(join.left in analyst.tables and join.right in analyst.tables for join in analyst.joins)
    support = view_of("devon.price")
    assert set(support.kpis) == set()  # no KPI can be computed from accounts, tickets and usage alone


def test_a_metric_whose_date_is_closed_is_closed(tmp_path: Path, raw: dict[str, Any]) -> None:
    """Its definition names the column, so it would be in the prompt of somebody who may not read it."""
    name = "net_revenue_per_encounter_usd"
    assert name in view_of("marcus.webb").kpis
    document = deepcopy(raw)
    next(c for c in _table(document, "his_proc_chg")["columns"] if c["name"] == "chg_dt")["clearance"] = 3
    path = tmp_path / "closed.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    tenant = load_tenant(path)
    assert name not in AccessView(tenant, principal_for(tenant, "marcus.webb")).kpis


def test_restricted_columns_are_listed_as_hidden_until_revealed() -> None:
    auditor, revealed = view_of("sofia.reyes"), view_of("sofia.reyes", reveal=True)
    assert {c.name for c in auditor.hidden_columns("his_pat_mstr")} == {
        "pat_nm", "national_id_ssn", "phone_num", "home_addr", "dob", "vip_flag",
    }  # fmt: skip
    assert revealed.hidden_columns("his_pat_mstr") == ()
    assert auditor.visible_columns("no_such_table") == ()


def test_a_view_belongs_to_one_tenant() -> None:
    registry = load_registry()
    outsider = principal_for(registry.get(SAAS), "maya.chen")
    with pytest.raises(ValueError, match="own tenant"):
        AccessView(registry.get(HOSPITAL), outsider)
    with pytest.raises(AuthenticationError):
        principal_for(registry.get(SAAS), "linh.tran")
