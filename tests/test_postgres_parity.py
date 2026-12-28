"""PostgreSQL 16 against DuckDB: the same question gives the same answer, and the reader role can do nothing else.

Opt-in (`pytest -m postgres`), because it needs a server: `docker compose up -d postgres`, or the service container in CI.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import asyncpg
import pytest

from metricpilot.core.errors import WarehouseError, WarehouseTimeoutError
from metricpilot.semantic.compiler import compile_kpi
from metricpilot.sql.engine import DATA_ERRORS, DuckDBEngine, PostgresEngine
from metricpilot.sql.resultset import Cell, ResultSet
from metricpilot.sql.sandbox import GovernedQuery
from scripts.seed_warehouses import seed_fingerprint, seed_postgres
from tests.conftest import WAREHOUSE, Desk, load_registry, view_of
from tests.ledger import POSTGRES_ADMIN, POSTGRES_READER

pytestmark = pytest.mark.postgres


@pytest.fixture
async def postgres() -> AsyncIterator[PostgresEngine]:
    await seed_postgres(
        POSTGRES_ADMIN, schema="warehouse", reader="metricpilot_ro"
    )  # returns at once when it is up to date
    engine = PostgresEngine(POSTGRES_READER, "warehouse", pool_size=4)
    yield engine
    await engine.close()


@pytest.fixture
async def duck() -> AsyncIterator[DuckDBEngine]:
    engine = DuckDBEngine(WAREHOUSE)
    yield engine
    await engine.close()


def _same(left: Cell, right: Cell) -> bool:
    if isinstance(left, int | float) and isinstance(right, int | float) and not isinstance(left, bool):
        return left == pytest.approx(right, rel=1e-9, abs=1e-9)
    return left == right


def assert_same(postgres: ResultSet, duck: ResultSet, sql: str) -> None:
    assert [(c.name, c.kind) for c in postgres.columns] == [(c.name, c.kind) for c in duck.columns], sql
    assert len(postgres.rows) == len(duck.rows), sql
    for left, right in zip(postgres.rows, duck.rows, strict=True):
        assert all(_same(a, b) for a, b in zip(left, right, strict=True)), (sql, left, right)


KPI_CASES = [(tenant.tenant_id, kpi.name) for tenant in load_registry() for kpi in tenant.kpis]


@pytest.mark.parametrize(("tenant_id", "name"), KPI_CASES)
async def test_every_kpi_and_breakdown(
    postgres: PostgresEngine, duck: DuckDBEngine, tenant_id: str, name: str
) -> None:
    tenant = load_registry().get(tenant_id)
    view = view_of({"saas-analytics": "ingrid.holm", "hospital-ops": "sofia.reyes"}[tenant_id])
    kpi = tenant.kpi(name)
    for dimensions in [(), *[(item.name,) for item in kpi.dimensions]]:
        sql = compile_kpi(kpi, as_of=tenant.warehouse.as_of, dimensions=dimensions).sql("postgres")
        assert_same(await Desk(postgres, view).ask(sql), await Desk(duck, view).ask(sql), sql)  # type: ignore[arg-type]


# One query per construct where the two engines are known to differ if nobody looks.
SAAS_SQL = {
    "integer division": "SELECT SUM(CASE WHEN tier_cd = 'TEAM' THEN 1 ELSE 0 END) / COUNT(*) AS a, 7 / 2 AS b, -7 / 2 AS c FROM tbl_plan_cat",
    "integer columns divided": "SELECT inv_id, amt_cents / 100 AS a, amt_cents / 100.0 AS b, amt_cents % 7 AS c FROM tbl_inv_ledg ORDER BY inv_id LIMIT 60",
    "integer sums divided": "SELECT acct_id, SUM(actv_usr_cnt) / COUNT(*) AS a, AVG(actv_usr_cnt) AS b, SUM(actv_usr_cnt) * 1.0 / COUNT(*) AS c FROM tbl_usg_dly_agg GROUP BY acct_id ORDER BY acct_id LIMIT 60",
    "integers through a subquery": "SELECT q.n / 7 AS a, q.s / q.n AS b FROM (SELECT acct_id, COUNT(*) AS n, SUM(actv_usr_cnt) AS s FROM tbl_usg_dly_agg GROUP BY acct_id) AS q ORDER BY 1, 2 LIMIT 60",
    "bigint sums": "SELECT ccy_cd, SUM(amt_cents) / COUNT(*) AS a FROM tbl_inv_ledg GROUP BY ccy_cd ORDER BY ccy_cd",
    "days between dates": "SELECT sub_id, end_dt - strt_dt AS d, (end_dt - strt_dt) / 30 AS m FROM tbl_sub_hdr_v2 WHERE end_dt IS NOT NULL ORDER BY sub_id LIMIT 40",
    "month buckets": "SELECT DATE_TRUNC('month', inv_dt) AS m, COUNT(*) AS n FROM tbl_inv_ledg GROUP BY 1 ORDER BY 1",
    "week buckets": "SELECT DATE_TRUNC('week', opn_ts) AS w, COUNT(*) AS n FROM tbl_supp_tkt_log GROUP BY 1 ORDER BY 1 LIMIT 30",
    "nulls first when descending": "SELECT sub_id, end_dt FROM tbl_sub_hdr_v2 ORDER BY end_dt DESC, sub_id LIMIT 30",
    "nulls last when ascending": "SELECT tkt_id, csat_scr FROM tbl_supp_tkt_log ORDER BY csat_scr, tkt_id LIMIT 500",
    "interval arithmetic": "SELECT acct_id, crt_dt + INTERVAL '1 month' AS a, crt_dt + 7 AS b FROM tbl_org_acct_mstr ORDER BY acct_id LIMIT 60",
    "hours between timestamps": "SELECT tkt_id, EXTRACT(EPOCH FROM (cls_ts - opn_ts)) / 3600.0 AS h FROM tbl_supp_tkt_log WHERE cls_ts IS NOT NULL ORDER BY tkt_id LIMIT 40",
    "date parts": "SELECT EXTRACT(YEAR FROM opn_ts) AS y, EXTRACT(MONTH FROM opn_ts) AS m, EXTRACT(DOW FROM opn_ts) AS d, COUNT(*) AS n FROM tbl_supp_tkt_log GROUP BY 1, 2, 3 ORDER BY 1, 2, 3",
    "formatted dates": "SELECT TO_CHAR(inv_dt, 'YYYY-MM') AS m, COUNT(*) AS n FROM tbl_inv_ledg GROUP BY 1 ORDER BY 1",
    "continuous percentiles": "SELECT prio_cd, PERCENTILE_CONT(0.9) WITHIN GROUP (ORDER BY csat_scr) AS p FROM tbl_supp_tkt_log GROUP BY prio_cd ORDER BY prio_cd",
    "rounding a double": "SELECT ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY list_prc_usd), 1) AS p, ROUND(SQRT(2), 3) AS s FROM tbl_plan_cat",
    "rounding halves": "SELECT ROUND(2.5) AS a, ROUND(-2.5) AS b, ROUND(0.125, 2) AS c",
    "filtered aggregates": "SELECT COUNT(*) FILTER (WHERE sts_cd = 'OPEN') AS a, AVG(csat_scr) AS b, STDDEV(csat_scr) AS c FROM tbl_supp_tkt_log",
    "text functions": "SELECT acct_id, UPPER(SUBSTRING(acct_nm, 1, 4)) AS a, LENGTH(acct_nm) AS b, POSITION('a' IN acct_nm) AS c, CONCAT(rgn_cd, '-', seg_cd) AS d, rgn_cd || seg_cd AS e, SPLIT_PART(acct_nm, ' ', 1) AS f FROM tbl_org_acct_mstr ORDER BY acct_id LIMIT 60",
    "case-insensitive search": "SELECT acct_id FROM tbl_org_acct_mstr WHERE acct_nm ILIKE '%ar%' ORDER BY acct_id",
    "window functions": "SELECT acct_id, usg_dt, SUM(api_call_cnt) OVER (PARTITION BY acct_id ORDER BY usg_dt) AS s, LAG(actv_usr_cnt) OVER (PARTITION BY acct_id ORDER BY usg_dt) AS l FROM tbl_usg_dly_agg ORDER BY acct_id, usg_dt LIMIT 80",
    "distinct on": "SELECT DISTINCT ON (acct_id) acct_id, inv_dt FROM tbl_inv_ledg ORDER BY acct_id, inv_dt DESC LIMIT 50",
    "set operations": "SELECT acct_id FROM tbl_org_acct_mstr EXCEPT SELECT acct_id FROM tbl_inv_ledg ORDER BY acct_id",
    "tuple membership": "SELECT COUNT(*) AS n FROM tbl_inv_ledg WHERE (acct_id, sub_id) IN (SELECT acct_id, sub_id FROM tbl_sub_hdr_v2)",
    "correlated subquery": "SELECT a.acct_id, (SELECT MAX(i.inv_dt) FROM tbl_inv_ledg AS i WHERE i.acct_id = a.acct_id) AS d FROM tbl_org_acct_mstr AS a ORDER BY a.acct_id LIMIT 60",
    "conditional": "SELECT NULLIF(tier_cd, 'TEAM') AS a, COALESCE(NULLIF(tier_cd, 'TEAM'), '-') AS b, GREATEST(list_prc_usd, 50) AS c, LEAST(list_prc_usd, 50, NULL) AS d FROM tbl_plan_cat ORDER BY plan_cd",
    "modulo and powers": "SELECT MOD(-7, 3) AS a, POWER(2, 10) AS b, ABS(-2.5) AS c, FLOOR(-1.5) AS d, CEIL(1.2) AS e, TRUNC(1.9) AS f",
    "today": "SELECT COUNT(*) AS n FROM tbl_supp_tkt_log WHERE opn_ts >= CURRENT_DATE - INTERVAL '30 days' AND opn_ts <= NOW()",
    "booleans": "SELECT acct_id, is_del = 1 AS gone, CAST(is_del = 1 AS INTEGER) AS n FROM tbl_org_acct_mstr ORDER BY acct_id LIMIT 40",
}  # fmt: skip
HOSPITAL_SQL = {
    "masked cells": "SELECT icd10_cd, COUNT(DISTINCT pat_id) AS n FROM his_diag_icd GROUP BY icd10_cd ORDER BY icd10_cd",
    "filtered masks": "SELECT dept_id, COUNT(*) FILTER (WHERE enc_sts = 'CNCL') AS c, COUNT(*) AS n FROM his_enc_hdr GROUP BY dept_id ORDER BY dept_id",
    "floors in having": "SELECT icd10_cd, COUNT(*) AS n FROM his_diag_icd GROUP BY icd10_cd HAVING COUNT(*) < 200 ORDER BY icd10_cd",
    "floors in windows": "SELECT icd10_cd, RANK() OVER (ORDER BY COUNT(*) DESC) AS r FROM his_diag_icd GROUP BY icd10_cd ORDER BY r, icd10_cd",
    "floors in subqueries": "SELECT d.dept_id, (SELECT COUNT(*) FROM his_enc_hdr AS e WHERE e.dept_id = d.dept_id AND e.enc_sts = 'NOSH') AS n FROM his_dept_ward AS d ORDER BY d.dept_id",
    "statistics of statistics": "SELECT q.n, COUNT(*) AS patients FROM (SELECT pat_id, COUNT(*) AS n FROM his_enc_hdr GROUP BY pat_id) AS q GROUP BY q.n ORDER BY q.n",
    "exists in a sum": "SELECT SUM(CASE WHEN EXISTS (SELECT 1 FROM his_diag_icd AS d WHERE d.pat_id = p.pat_id AND d.icd10_cd = 'I10') THEN 1 ELSE 0 END) AS n FROM his_pat_mstr AS p",
    # Upper case, like the ids it is sorted with: whether `all` comes before `D01` is up to the locale of the server.
    "unions of statistics": "SELECT 'ALL' AS k, COUNT(*) AS n FROM his_enc_hdr UNION ALL SELECT dept_id, COUNT(*) FROM his_enc_hdr GROUP BY dept_id ORDER BY k",
    "average stay in days": "SELECT AVG(dsch_ts - adm_ts) AS i, AVG(EXTRACT(EPOCH FROM (dsch_ts - adm_ts)) / 86400) AS d FROM his_enc_hdr WHERE enc_sts = 'DSCH'",
}  # fmt: skip


@pytest.mark.parametrize("name", [*SAAS_SQL, *HOSPITAL_SQL])
async def test_constructs_that_differ_between_engines(
    postgres: PostgresEngine, duck: DuckDBEngine, name: str
) -> None:
    sql, user = (SAAS_SQL[name], "maya.chen") if name in SAAS_SQL else (HOSPITAL_SQL[name], "linh.tran")
    view = view_of(user)
    assert_same(await Desk(postgres, view).ask(sql), await Desk(duck, view).ask(sql), sql)  # type: ignore[arg-type]


# -- the reader role -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO warehouse.tbl_plan_cat DEFAULT VALUES",
        "DELETE FROM warehouse.his_pat_mstr",
        "UPDATE warehouse.his_pat_mstr SET sex_cd = 'F'",
        "TRUNCATE warehouse.tbl_inv_ledg",
        "DROP TABLE warehouse.tbl_inv_ledg",
        "CREATE TABLE warehouse.evil (a INT)",
        "CREATE TABLE public.evil (a INT)",
        "CREATE TEMP TABLE evil (a INT)",
        "SELECT pg_read_file('/etc/passwd')",
        "COPY warehouse.tbl_plan_cat TO '/tmp/stolen.csv'",
        "SET ROLE metricpilot",
        "ALTER ROLE metricpilot_ro SUPERUSER",
    ],
)
async def test_the_reader_role_can_only_select(postgres: PostgresEngine, sql: str) -> None:
    connection = await asyncpg.connect(POSTGRES_READER)
    try:
        await connection.execute(
            "SET default_transaction_read_only = off"
        )  # a role may do that; its rights still hold
        with pytest.raises(asyncpg.PostgresError) as caught:
            await connection.execute(sql)
        assert isinstance(caught.value, asyncpg.InsufficientPrivilegeError)
    finally:
        await connection.close()
    assert await postgres.ping() == seed_fingerprint()


async def test_deadline_and_errors(postgres: PostgresEngine) -> None:
    def raw(sql: str, timeout_ms: int = 5000) -> GovernedQuery:
        return GovernedQuery(sql, "SELECT 1", "postgres", timeout_ms, 10**9)

    with pytest.raises(WarehouseTimeoutError):
        await postgres.run(raw("SELECT pg_sleep(5)", timeout_ms=150))
    with pytest.raises(WarehouseError) as caught:
        await postgres.run(raw("SELECT nope FROM tbl_plan_cat"))
    assert caught.value.repairable
    assert (await postgres.run(raw("SELECT 1 AS a"))).result.rows == [[1]]


@pytest.mark.parametrize(
    ("expression", "said"),
    [
        ("SUM(gap_days * 9000000000000000000)", "leaves the range"),
        ("SUM(CAST(gap_days AS DECIMAL(2, 1)))", "leaves the range"),
        ("SUM(CAST(idx_enc_id AS INTEGER))", "does not fit the type"),
        ("SUM(1 / (gap_days - 7))", "divides by zero"),
        ("MAX((SELECT gap_days FROM his_readm_lnk))", "several rows"),
    ],
)
async def test_an_error_about_the_data_names_no_value(
    postgres: PostgresEngine, expression: str, said: str
) -> None:
    sql = f"SELECT {expression} AS n FROM his_readm_lnk"
    with pytest.raises(WarehouseError, match=said) as caught:
        await postgres.run(GovernedQuery(sql, "SELECT 1", "postgres", 5000, 10**9))
    assert caught.value.message in DATA_ERRORS.values()
