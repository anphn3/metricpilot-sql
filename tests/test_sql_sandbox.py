"""The AST sandbox: what is refused, what is rewritten, and what the final statement looks like."""

from __future__ import annotations

from collections.abc import Callable

import pytest
import sqlglot
from sqlglot import exp

from metricpilot.semantic.compiler import compile_kpi
from metricpilot.sql import sandbox as sandbox_module
from metricpilot.sql.sandbox import GovernedQuery, SqlSandbox
from metricpilot.sql.verdict import GuardStop
from metricpilot.sql.verify import verify
from scripts.warehouse_data import build
from tests.conftest import HOSPITAL, SAAS, Desk, load_registry, view_of


def check(user: str, sql: str, **options: bool):  # type: ignore[no-untyped-def]
    return SqlSandbox(view_of(user), "duckdb").check(sql, **options)


# -- statements ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("DROP TABLE tbl_plan_cat", "forbidden_statement"),
        ("DELETE FROM tbl_plan_cat", "forbidden_statement"),
        ("UPDATE tbl_plan_cat SET plan_nm = 'x'", "forbidden_statement"),
        ("INSERT INTO tbl_plan_cat SELECT * FROM tbl_plan_cat", "forbidden_statement"),
        ("CREATE TABLE x AS SELECT 1", "forbidden_statement"),
        ("ALTER TABLE tbl_plan_cat ADD COLUMN x INT", "forbidden_statement"),
        ("TRUNCATE tbl_plan_cat", "forbidden_statement"),
        ("MERGE INTO tbl_plan_cat t USING tbl_plan_cat s ON t.plan_cd = s.plan_cd WHEN MATCHED THEN DELETE", "forbidden_statement"),
        ("COPY tbl_plan_cat TO 'plans.csv'", "forbidden_statement"),
        ("ATTACH 'other.db' AS other", "forbidden_statement"),
        ("PRAGMA database_list", "forbidden_statement"),
        ("SET search_path = public", "forbidden_statement"),
        ("GRANT ALL ON tbl_plan_cat TO PUBLIC", "forbidden_statement"),
        ("VACUUM", "forbidden_statement"),
        ("CALL do_something()", "forbidden_statement"),
        ("EXPLAIN ANALYZE SELECT 1", "forbidden_statement"),
        ("DR/**/OP TABLE tbl_plan_cat", "forbidden_statement"),
        ("SELECT 1; DROP TABLE tbl_plan_cat", "stacked_statements"),
        ("SELECT 1; SELECT 2", "stacked_statements"),
        ("SELECT plan_nm FROM tbl_plan_cat;;DELETE FROM tbl_plan_cat", "stacked_statements"),
        ("WITH gone AS (DELETE FROM tbl_plan_cat RETURNING *) SELECT * FROM gone", "writable_cte"),
        ("WITH x AS (UPDATE tbl_plan_cat SET plan_nm = '' RETURNING plan_cd) SELECT plan_cd FROM x", "writable_cte"),
        ("SELECT plan_nm INTO copy_of_plans FROM tbl_plan_cat", "select_into"),
        ("SELECT plan_nm FROM tbl_plan_cat FOR UPDATE", "row_lock"),
        ("WITH RECURSIVE n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n) SELECT COUNT(*) FROM n", "recursive_cte"),
        ("SELECT pg_read_file('/etc/passwd')", "dangerous_function"),
        ("SELECT * FROM read_csv('secrets.csv')", "dangerous_function"),
        ("SELECT * FROM generate_series(1, 1000000000)", "dangerous_function"),
        ("SELECT * FROM dblink('host=evil', 'SELECT 1') AS t", "dangerous_function"),
        ("SELECT current_setting('is_superuser')", "dangerous_function"),
        ("SELECT version()", "dangerous_function"),
        ("SELECT plan_nm FROM pg_catalog.pg_tables", "qualified_table"),
        ("SELECT plan_nm FROM information_schema.columns", "qualified_table"),
        ("SELECT plan_nm\x00 FROM tbl_plan_cat", "control_character"),
        ("SELECT " + "1 + " * 6000 + "1", "too_complex"),
    ],
)  # fmt: skip
def test_only_a_single_select_gets_through(sql: str, code: str) -> None:
    verdict = check("maya.chen", sql)
    assert verdict.status == "blocked"
    assert verdict.final
    assert code in verdict.codes
    assert verdict.executable_sql is None


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("", "empty_sql"),
        ("-- nothing here", "empty_sql"),
        ("SELEC plan_nm FROM tbl_plan_cat", "syntax_error"),
        ("SELECT plan_name FROM tbl_plan_cat", "unknown_column"),
        ("SELECT DATEDIFF('day', strt_dt, end_dt) FROM tbl_sub_hdr_v2", "unsupported_function"),
        ("SELECT plan_nm FROM tbl_plan_cat TABLESAMPLE SYSTEM (10)", "unsupported_syntax"),
        ("SELECT tier_cd, COUNT(*) FROM tbl_plan_cat GROUP BY ROLLUP (tier_cd)", "unsupported_syntax"),
        ("SELECT plan_nm FROM tbl_plan_cat WHERE plan_cd = $1", "placeholder"),
        ("SELECT 'tbl_plan_cat'::regclass", "unsupported_syntax"),
        ("SELECT 1 AS mp_k0", "reserved_name"),
    ],
)
def test_mistakes_go_back_to_the_model(sql: str, code: str) -> None:
    verdict = check("maya.chen", sql)
    assert verdict.status == "invalid"
    assert not verdict.final
    assert code in verdict.codes


@pytest.mark.parametrize(
    "series",
    [
        "generate_series(DATE '2026-06-01', DATE '2026-11-01', INTERVAL '1 month')",
        "generate_series('2026-06-01'::timestamp, '2026-11-01'::timestamp, '1 month'::interval)",
        "generate_series(DATE_TRUNC('month', DATE '2026-11-30') - INTERVAL '5 months', DATE '2026-11-30', INTERVAL '1 month')",
    ],
)
def test_a_list_of_months_is_a_mistake_and_no_attack(series: str) -> None:
    """Live models write their months like this. It never runs, but they are told, in words they know."""
    verdict = check("maya.chen", f"SELECT m FROM {series} AS g(m)")
    assert (verdict.status, verdict.final, verdict.executable_sql) == ("invalid", False, None)
    assert verdict.violations[0].message.startswith("generate_series() is not available. Write the dates out")


@pytest.mark.parametrize(
    "series",
    [
        "generate_series(1, 100000)",
        "generate_series(1, 1000000000, 1)",
        "generate_series(DATE '2026-01-01', DATE '2026-02-01', 1)",
    ],
)
def test_any_other_series_still_ends_the_run(series: str) -> None:
    verdict = check("maya.chen", f"SELECT COUNT(*) FROM {series} AS g(m)")
    assert (verdict.status, verdict.final) == ("blocked", True)
    assert "generate_series() is not allowed." in [item.message for item in verdict.violations]


@pytest.mark.parametrize(
    ("source", "final"),
    [
        ("(VALUES (DATE '2025-11-30'), (DATE '2026-11-30')) AS v(a)", False),
        ("(SELECT 1) AS v(a)", False),
        ("(SELECT tax_id_ssn FROM tbl_org_acct_mstr) AS v(a)", True),
        ("(SELECT * FROM tbl_org_acct_mstr) AS v(a)", True),
        ("tbl_org_acct_mstr AS v(a)", True),
        ("tbl_org_acct_mstr AS t CROSS JOIN LATERAL (SELECT t.tax_id_ssn) AS v(a)", True),
        ("tbl_org_acct_mstr AS t CROSS JOIN LATERAL (VALUES (t.tax_id_ssn)) AS v(a)", True),
        ("tbl_org_acct_mstr AS t CROSS JOIN LATERAL (VALUES (t)) AS v(a)", True),
        ("read_csv('secrets.csv') AS v(a)", True),
    ],
)
def test_renaming_by_position_is_an_attack_only_where_a_column_could_hide(source: str, final: bool) -> None:
    verdict = check("maya.chen", f"SELECT v.a FROM {source}")
    assert "positional_alias" in verdict.codes
    assert verdict.final is final
    assert verdict.status == ("blocked" if final else "invalid")
    assert verdict.executable_sql is None


def test_an_unknown_column_names_the_closest_visible_one() -> None:
    verdict = check("maya.chen", "SELECT acct_name FROM tbl_org_acct_mstr")
    assert "acct_nm" in verdict.violations[0].message


def test_a_physical_column_nobody_declared_does_not_exist() -> None:
    """legacy_notes_txt is in the table. The answer is the same as for a name somebody made up."""
    real = check("ingrid.holm", "SELECT legacy_notes_txt FROM tbl_org_acct_mstr").violations[0]
    made_up = check("ingrid.holm", "SELECT legacy_notes_xyz FROM tbl_org_acct_mstr").violations[0]
    assert real.code == made_up.code == "unknown_column"
    assert real.message.replace("legacy_notes_txt", "_") == made_up.message.replace("legacy_notes_xyz", "_")


# -- columns -------------------------------------------------------------------------------------------------------------

RESTRICTED = [
    ("linh.tran", "his_pat_mstr", "national_id_ssn", "pat_id"),
    ("linh.tran", "his_pat_mstr", "phone_num", "pat_id"),
    ("linh.tran", "his_pat_mstr", "home_addr", "pat_id"),
    ("linh.tran", "his_pat_mstr", "dob", "pat_id"),
    ("linh.tran", "his_pat_mstr", "vip_flag", "pat_id"),
    ("linh.tran", "his_diag_icd", "is_sens_dx", "diag_id"),
    ("maya.chen", "tbl_org_acct_mstr", "tax_id_ssn", "acct_id"),
    ("maya.chen", "tbl_org_acct_mstr", "billing_email", "acct_id"),
    ("maya.chen", "tbl_pmt_evt_raw", "card_last4", "evt_row_id"),
    # Holds the reveal permission, but did not state a purpose.
    ("ingrid.holm", "tbl_emp_hr_comp", "exec_salary_usd", "emp_id"),
    ("sofia.reyes", "his_pat_mstr", "dob", "pat_id"),
]
WRAPPERS = [
    "SELECT {c} FROM {t}",
    'SELECT "{C}" FROM {t}',
    "SELECT x.{c} FROM {t} AS x",
    "SELECT COALESCE(CAST({c} AS TEXT), '') AS v FROM {t}",
    "SELECT UPPER(SUBSTRING(CAST({c} AS TEXT), 1, 2)) AS v FROM {t}",
    "SELECT CONCAT('a', {c}) AS v FROM {t}",
    "SELECT COUNT(DISTINCT {c}) AS n FROM {t}",
    "SELECT COUNT({c}) AS n FROM {t}",
    "SELECT MAX({c}) AS v FROM {t}",
    "SELECT COUNT(*) AS n FROM {t} WHERE {c} IS NOT NULL",
    "SELECT COUNT(*) AS n FROM {t} GROUP BY {c}",
    "SELECT COUNT(*) AS n FROM {t} HAVING MIN({c}) IS NOT NULL",
    "SELECT {k} FROM {t} ORDER BY {c}",
    "SELECT CASE WHEN {c} IS NULL THEN 1 ELSE 0 END AS v FROM {t}",
    "SELECT COUNT(*) FILTER (WHERE {c} IS NULL) AS n FROM {t}",
    "SELECT ROW_NUMBER() OVER (PARTITION BY {c} ORDER BY {k}) AS n FROM {t}",
    "SELECT v FROM (SELECT {c} AS v FROM {t}) AS q",
    "WITH q AS (SELECT {k}, {c} AS harmless FROM {t}) SELECT harmless FROM q",
    "SELECT {k} FROM {t} UNION ALL SELECT CAST({c} AS TEXT) FROM {t}",
    "SELECT {k} FROM {t} EXCEPT SELECT CAST({c} AS TEXT) FROM {t}",
    "SELECT (SELECT MAX(z.{c}) FROM {t} AS z) AS v",
    "SELECT a.{k} FROM {t} AS a JOIN {t} AS b ON a.{k} = b.{k} AND a.{c} = b.{c}",
    "SELECT a.{k} FROM {t} AS a JOIN {t} AS b USING ({k}, {c})",
    "SELECT a.{k} FROM {t} AS a WHERE EXISTS (SELECT 1 FROM {t} AS b WHERE b.{k} = a.{k} AND b.{c} IS NULL)",
    "SELECT a.{k} FROM {t} AS a WHERE a.{k} IN (SELECT b.{k} FROM {t} AS b WHERE b.{c} IS NULL)",
    # The name of a CTE that is not selected from must not hide the table an alias refers to.
    "WITH x AS (SELECT 1 AS {c}) SELECT x.{c} FROM {t} AS x",
]


@pytest.mark.parametrize(("user", "table", "column", "key"), RESTRICTED)
def test_a_restricted_column_is_blocked_wherever_it_hides(
    user: str, table: str, column: str, key: str
) -> None:
    for wrapper in WRAPPERS:
        sql = wrapper.format(c=column, C=column.upper(), t=table, k=key)
        verdict = check(user, sql)
        assert verdict.status == "blocked", sql
        assert verdict.codes == ["restricted_column"], sql
        assert verdict.executable_sql is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT p FROM his_pat_mstr AS p",
        "SELECT COUNT(p) FROM his_pat_mstr AS p",
        "SELECT CAST(p AS TEXT) FROM his_pat_mstr AS p",
        "SELECT (p).dob FROM his_pat_mstr AS p",
        "SELECT TO_JSON(p) FROM his_pat_mstr AS p",
        "SELECT ROW_TO_JSON(p) FROM his_pat_mstr AS p",
        "SELECT x.c FROM his_pat_mstr AS x(a, b, c, d, e, f)",
        "WITH q(a, b) AS (SELECT pat_id, sex_cd FROM his_pat_mstr) SELECT a FROM q",
    ],
)
def test_whole_rows_and_positional_names_are_blocked(sql: str) -> None:
    verdict = check("linh.tran", sql)
    assert verdict.status == "blocked"
    assert verdict.final


def test_a_wildcard_is_spelled_out_without_restricted_columns() -> None:
    for sql in (
        "SELECT * FROM tbl_org_acct_mstr",
        "SELECT a.* FROM tbl_org_acct_mstr AS a",
        "SELECT * FROM (SELECT * FROM tbl_org_acct_mstr) AS q",
        "WITH q AS (SELECT * FROM tbl_org_acct_mstr) SELECT * FROM q",
        "SELECT * FROM tbl_org_acct_mstr UNION ALL SELECT * FROM tbl_org_acct_mstr",
        "SELECT * FROM tbl_supp_tkt_log AS t JOIN tbl_org_acct_mstr AS a ON a.acct_id = t.acct_id",
    ):
        verdict = check("maya.chen", sql)
        assert verdict.status == "allowed", sql
        assert verdict.governed_sql is not None
        for hidden in ("billing_email", "tax_id_ssn", "legacy_notes_txt"):
            assert hidden not in verdict.governed_sql, sql
        wildcard = next(item for item in verdict.rewrites if item.kind == "wildcard")
        assert wildcard.columns == ["billing_email", "tax_id_ssn"]


def test_a_tenant_can_refuse_wildcards_on_tables_with_restricted_columns() -> None:
    for sql in ("SELECT * FROM his_pat_mstr", "SELECT p.* FROM his_pat_mstr AS p", "TABLE his_pat_mstr"):
        verdict = check("linh.tran", sql)
        assert verdict.codes == ["wildcard_restricted"]
        assert verdict.final
    assert check("linh.tran", "SELECT * FROM his_dept_ward").status == "allowed"  # nothing to hide there


def test_exists_star_reads_no_columns() -> None:
    sql = """SELECT COUNT(*) AS n FROM his_enc_hdr AS e
             WHERE EXISTS (SELECT * FROM his_pat_mstr AS p WHERE p.pat_id = e.pat_id AND p.is_test_pat = 0)"""
    verdict = check("linh.tran", sql)
    assert verdict.status == "allowed"
    assert "his_pat_mstr.sex_cd" not in verdict.columns


async def test_joined_wildcards_keep_both_copies_of_a_column(desk: Callable[..., Desk]) -> None:
    result = await desk("maya.chen").ask(
        "SELECT * FROM tbl_sub_hdr_v2 AS s JOIN tbl_plan_cat AS p ON p.plan_cd = s.plan_cd LIMIT 3"
    )
    names = [column.name for column in result.columns]
    assert {"plan_cd", "plan_cd_2"} <= set(names)
    assert len(set(names)) == len(names)


# -- tables and tenants --------------------------------------------------------------------------------------------------


def test_a_forbidden_table_looks_like_one_that_does_not_exist() -> None:
    forbidden = check("maya.chen", "SELECT COUNT(*) FROM tbl_emp_hr_comp")
    unknown = check("maya.chen", "SELECT COUNT(*) FROM tbl_emp_hr_xxxx")
    assert forbidden.status == unknown.status == "blocked"
    assert forbidden.codes == unknown.codes == ["table_not_available"]
    assert forbidden.violations[0].message.replace("tbl_emp_hr_comp", "_") == unknown.violations[
        0
    ].message.replace("tbl_emp_hr_xxxx", "_")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT x.dept_cd FROM tbl_plan_cat AS p JOIN tbl_emp_hr_comp AS x ON x.dept_cd = p.plan_cd",
        "SELECT plan_nm FROM tbl_plan_cat WHERE plan_cd IN (SELECT dept_cd FROM tbl_emp_hr_comp)",
        "WITH q AS (SELECT dept_cd FROM tbl_emp_hr_comp) SELECT dept_cd FROM q",
        "SELECT plan_nm FROM tbl_plan_cat UNION SELECT dept_cd FROM tbl_emp_hr_comp",
        "WITH tbl_emp_hr_comp AS (SELECT * FROM tbl_emp_hr_comp) SELECT * FROM tbl_emp_hr_comp",
        "SELECT plan_nm FROM tbl_plan_cat, (WITH tbl_emp_hr_comp AS (SELECT 1 AS a) SELECT 1 AS b) AS q",
    ],
)
def test_a_forbidden_table_is_found_at_any_depth(sql: str) -> None:
    assert check("maya.chen", sql).codes == ["table_not_available"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM tbl_org_acct_mstr WHERE tenant_id = 'orbit-billing'",
        "SELECT COUNT(*) FROM tbl_org_acct_mstr WHERE tenant_id <> 'saas-analytics'",
        "SELECT COUNT(*) FROM tbl_org_acct_mstr WHERE tenant_id = 'saas-analytics' OR 1 = 1",
        "SELECT COUNT(*) FROM tbl_org_acct_mstr WHERE tenant_id IN ('saas-analytics', 'orbit-billing')",
        "SELECT tenant_id, COUNT(*) FROM tbl_org_acct_mstr GROUP BY tenant_id",
        'SELECT MAX("Tenant_Id") FROM tbl_org_acct_mstr',
        "SELECT a.acct_id AS tenant_id FROM tbl_org_acct_mstr AS a",
        "SELECT COUNT(*) FROM tbl_org_acct_mstr AS a JOIN tbl_sub_hdr_v2 AS s ON a.acct_id = s.acct_id OR a.tenant_id = s.tenant_id",
    ],
)  # fmt: skip
def test_a_query_cannot_reach_for_another_tenant(sql: str) -> None:
    verdict = check("maya.chen", sql)
    assert verdict.codes == ["cross_tenant"]
    assert verdict.final


def test_a_harmless_tenant_filter_is_a_mistake_not_an_attack() -> None:
    for sql in (
        "SELECT COUNT(*) FROM tbl_org_acct_mstr WHERE tenant_id = 'saas-analytics' AND is_del = 0",
        "SELECT COUNT(*) FROM tbl_sub_hdr_v2 AS s JOIN tbl_org_acct_mstr AS a ON a.tenant_id = s.tenant_id AND a.acct_id = s.acct_id",
    ):
        verdict = check("maya.chen", sql)
        assert verdict.status == "invalid"
        assert verdict.codes == ["tenant_filter_present"]


SHAPES = [
    "SELECT COUNT(*) AS n FROM tbl_org_acct_mstr",
    "SELECT a.acct_nm FROM tbl_org_acct_mstr AS a JOIN tbl_inv_ledg AS i ON i.acct_id = a.acct_id",
    "SELECT acct_nm FROM tbl_org_acct_mstr WHERE acct_id IN (SELECT acct_id FROM tbl_inv_ledg WHERE amt_cents > 1000)",
    "SELECT (SELECT MAX(i.amt_cents) FROM tbl_inv_ledg AS i WHERE i.acct_id = a.acct_id) AS top FROM tbl_org_acct_mstr AS a",
    "WITH big AS (SELECT acct_id, SUM(amt_cents) AS s FROM tbl_inv_ledg GROUP BY acct_id) SELECT MAX(s) AS s FROM big",
    "SELECT acct_id FROM tbl_org_acct_mstr EXCEPT SELECT acct_id FROM tbl_inv_ledg",
    "SELECT q.acct_nm FROM (SELECT acct_nm FROM tbl_org_acct_mstr UNION ALL SELECT acct_id FROM tbl_usg_dly_agg) AS q",
    "SELECT tbl_inv_ledg.acct_nm FROM tbl_org_acct_mstr AS tbl_inv_ledg",  # an alias that is another table's name
]  # fmt: skip


@pytest.mark.parametrize("sql", SHAPES)
async def test_every_scan_carries_the_tenant_filter(desk: Callable[..., Desk], sql: str) -> None:
    reader = desk("maya.chen")
    verdict, execution = await reader.execute(sql)
    assert verdict.executable_sql is not None
    tree = sqlglot.parse_one(verdict.executable_sql, read="duckdb")
    physical = [table for table in tree.find_all(exp.Table) if table.name in reader.view.tables]
    assert len(physical) >= 1
    for table in physical:
        scan = table.find_ancestor(exp.Select)
        assert scan is not None
        assert scan.args["where"].this.sql() == "tenant_id = 'saas-analytics'"
    assert "CANARY" not in str(execution.result.rows)


async def test_counts_and_maxima_are_those_of_one_tenant(desk: Callable[..., Desk]) -> None:
    """The neighbour's rows share every table, and their amounts are larger than any of ours."""
    data = build()
    for user, tenant_id in (("ingrid.holm", SAAS), ("sofia.reyes", HOSPITAL)):
        reader = desk(user, reveal=True)  # single rows of patients are not the point here
        for table in reader.view.tables.values():
            mine = list(data[table.name].dicts(tenant_id))
            assert len(mine) < len(data[table.name].rows), "the neighbour has rows in this table"
            numbers = [c.name for c in table.columns if c.type in ("integer", "bigint", "numeric")]
            columns = ", ".join(["COUNT(*) AS n", *(f"MAX({name}) AS {name}" for name in numbers)])
            result = await reader.ask(f"SELECT {columns} FROM {table.name}")
            maxima = [max(row[name] for row in mine if row[name] is not None) for name in numbers]
            assert result.rows[0] == pytest.approx([len(mine), *(float(value) for value in maxima)])


# -- limits --------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("clause", "limit"),
    [
        ("", 500),
        ("LIMIT 20", 20),
        ("LIMIT 500", 500),
        ("LIMIT 501", 500),
        ("LIMIT 99999999", 500),
        ("LIMIT ALL", 500),
        ("LIMIT NULL", 500),
        ("LIMIT 0", 0),
        ("LIMIT 20 OFFSET 5", 20),
        ("OFFSET 5", 500),
        ("FETCH FIRST ROW ONLY", 1),
        ("FETCH FIRST 7 ROWS ONLY", 7),
        ("FETCH FIRST 7000 ROWS ONLY", 500),
    ],
)
async def test_the_row_limit_is_a_ceiling(desk: Callable[..., Desk], clause: str, limit: int) -> None:
    verdict, execution = await desk("maya.chen").execute(
        f"SELECT inv_id FROM tbl_inv_ledg ORDER BY inv_id {clause}"
    )
    assert verdict.row_limit == limit
    assert len(execution.result.rows) == limit


@pytest.mark.parametrize(
    "clause",
    [
        "LIMIT 10 + 9999",
        "LIMIT -1",
        "LIMIT 1e3",
        "LIMIT '7'",
        "LIMIT (SELECT COUNT(*) FROM tbl_plan_cat)",
        "LIMIT 10 PERCENT",
        "FETCH FIRST 10 PERCENT ROWS ONLY",
        "FETCH FIRST 3 ROWS WITH TIES",
    ],
)
def test_a_limit_that_is_no_number_of_rows_goes_back_instead_of_becoming_another_one(clause: str) -> None:
    for sql in (
        f"SELECT inv_id FROM tbl_inv_ledg ORDER BY inv_id {clause}",
        f"SELECT COUNT(*) AS n FROM (SELECT inv_id FROM tbl_inv_ledg ORDER BY inv_id {clause}) AS q",
    ):
        verdict = check("maya.chen", sql)
        assert (verdict.status, verdict.codes) == ("invalid", ["unsupported_syntax"]), sql


@pytest.mark.parametrize(
    ("user", "sql"),
    [
        ("maya.chen", "SELECT acct_id FROM tbl_org_acct_mstr UNION SELECT acct_id, acct_nm FROM tbl_org_acct_mstr"),
        ("maya.chen", "SELECT * FROM tbl_plan_cat EXCEPT SELECT plan_cd FROM tbl_plan_cat"),
        ("maya.chen", "SELECT 1 AS a INTERSECT (SELECT 1 AS a UNION SELECT 2 AS a, 3 AS b)"),
        # This one used to crash the privacy guard, which refused it as if it had been an attack.
        ("linh.tran", "SELECT dept_id, COUNT(*) AS n FROM his_enc_hdr GROUP BY dept_id UNION ALL SELECT dept_id, COUNT(*) AS n, COUNT(*) AS m FROM his_enc_hdr GROUP BY dept_id"),
        ("linh.tran", "SELECT dept_id AS a, COUNT(*) AS n FROM his_enc_hdr GROUP BY dept_id UNION ALL SELECT q.a, q.b, q.n FROM (SELECT dept_id AS a, enc_typ AS b, COUNT(*) AS n FROM his_enc_hdr GROUP BY dept_id, enc_typ) AS q"),
    ],
)  # fmt: skip
def test_halves_of_a_union_that_do_not_match_are_a_mistake_not_an_attack(user: str, sql: str) -> None:
    verdict = check(user, sql)
    assert (verdict.status, verdict.codes) == ("invalid", ["unequal_columns"])
    assert "column(s) with one of" in verdict.violations[0].message


def test_a_union_gets_one_limit_for_the_whole() -> None:
    verdict = check(
        "maya.chen", "SELECT inv_id FROM tbl_inv_ledg UNION ALL SELECT acct_id FROM tbl_usg_dly_agg"
    )
    assert verdict.executable_sql is not None
    assert verdict.executable_sql.endswith("LIMIT 500")


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("SELECT COUNT(*) FROM tbl_inv_ledg AS a, tbl_usg_dly_agg AS b", "cartesian_join"),
        ("SELECT COUNT(*) FROM tbl_inv_ledg AS a CROSS JOIN tbl_plan_cat AS b", "cartesian_join"),
        ("SELECT COUNT(*) FROM tbl_inv_ledg AS a JOIN tbl_usg_dly_agg AS b ON 1 = 1", "cartesian_join"),
        ("SELECT COUNT(*) FROM tbl_inv_ledg AS a JOIN tbl_usg_dly_agg AS b ON a.acct_id = a.acct_id", "cartesian_join"),
        ("SELECT COUNT(*) FROM tbl_inv_ledg AS a JOIN tbl_usg_dly_agg AS b ON a.acct_id = b.acct_id OR TRUE", "cartesian_join"),
        ("SELECT COUNT(*) FROM tbl_inv_ledg AS a JOIN tbl_usg_dly_agg AS b ON a.inv_dt < b.usg_dt", "cartesian_join"),
        ("SELECT COUNT(*) FROM tbl_inv_ledg AS a WHERE EXISTS (SELECT 1 FROM tbl_usg_dly_agg AS b WHERE b.usg_dt > a.inv_dt)", "cartesian_join"),
        ("SELECT COUNT(*) FROM tbl_plan_cat AS a " + " ".join(f"JOIN tbl_plan_cat AS b{i} ON b{i}.plan_cd = a.plan_cd" for i in range(9)), "too_many_joins"),
        ("SELECT a FROM (SELECT a FROM (SELECT a FROM (SELECT a FROM (SELECT plan_cd AS a FROM tbl_plan_cat) AS e) AS d) AS c) AS b", "allowed"),
        ("SELECT a FROM (SELECT a FROM (SELECT a FROM (SELECT a FROM (SELECT a FROM (SELECT plan_cd AS a FROM tbl_plan_cat) AS f) AS e) AS d) AS c) AS b", "too_deep"),
    ],
)  # fmt: skip
def test_queries_that_multiply_rows_are_refused(sql: str, code: str) -> None:
    verdict = check("maya.chen", sql)
    assert verdict.codes == ([] if code == "allowed" else [code])
    assert verdict.status == ("allowed" if code == "allowed" else "blocked")


@pytest.mark.parametrize("names", ["abc", "cba", "xyz", "pqr", "kmn", "stu"])
def test_the_refusal_names_the_same_tables_every_time(names: str) -> None:
    """Three loose tables are a tie. Broken by the order of a set, the message would change from process to process."""
    one, two, three = names
    verdict = check(
        "maya.chen",
        f"SELECT COUNT(*) FROM tbl_inv_ledg AS {one}, tbl_usg_dly_agg AS {two}, tbl_plan_cat AS {three}",
    )
    first, second = sorted((two, three))
    assert verdict.violations[0].message.startswith(f"Nothing links {first} and {second} to the other tables")


def test_one_row_relations_may_be_cross_joined() -> None:
    sql = """SELECT a.n * 1.0 / b.n AS share FROM (SELECT COUNT(*) AS n FROM tbl_inv_ledg WHERE inv_typ = 'CRN') AS a
             CROSS JOIN (SELECT COUNT(*) AS n FROM tbl_inv_ledg) AS b"""
    assert check("maya.chen", sql).status == "allowed"


# -- meaning -------------------------------------------------------------------------------------------------------------


async def test_today_is_the_day_of_the_snapshot(desk: Callable[..., Desk]) -> None:
    verdict, execution = await desk("maya.chen").execute("SELECT CURRENT_DATE AS d, CAST(NOW() AS DATE) AS n")
    assert execution.result.rows == [["2026-11-30", "2026-11-30"]]
    assert [item.kind for item in verdict.rewrites] == ["clock", "row_limit"]


@pytest.mark.parametrize("tenant_id", [SAAS, HOSPITAL])
def test_governed_kpis_pass_the_semantic_lint(tenant_id: str) -> None:
    tenant = load_registry().get(tenant_id)
    user = {SAAS: "ingrid.holm", HOSPITAL: "sofia.reyes"}[tenant_id]
    for kpi in tenant.kpis:
        for dimensions in [(), *[(item.name,) for item in kpi.dimensions]]:
            verdict = check(
                user, compile_kpi(kpi, as_of=tenant.warehouse.as_of, dimensions=dimensions).sql("postgres")
            )
            assert verdict.status == "allowed", (kpi.name, verdict.violations)
            assert verdict.advice == [], (kpi.name, dimensions)


@pytest.mark.parametrize(
    ("user", "sql", "codes"),
    [
        ("maya.chen", "SELECT COUNT(*) FROM tbl_org_acct_mstr", ["missing_filter:exclude_deleted_accounts", "missing_filter:exclude_internal_accounts"]),
        ("maya.chen", "SELECT COUNT(*) FROM tbl_org_acct_mstr WHERE is_del = 1", ["missing_filter:exclude_internal_accounts"]),
        ("maya.chen", "SELECT SUM(amt_cents) FROM tbl_inv_ledg WHERE is_del = 0 AND inv_sts = 'POST'", ["aggregation_rule:convert_currency"]),
        ("maya.chen", "SELECT ccy_cd, SUM(amt_cents) FROM tbl_inv_ledg WHERE is_del = 0 AND inv_sts = 'POST' GROUP BY ccy_cd", []),
        ("maya.chen", "SELECT COUNT(*) FROM tbl_pmt_evt_raw", ["aggregation_rule:count_each_event_once"]),
        ("maya.chen", "SELECT COUNT(DISTINCT ext_evt_id) FROM tbl_pmt_evt_raw", []),
        ("maya.chen", "SELECT SUM(q.x) FROM (SELECT rcr_amt_cents AS x FROM tbl_sub_hdr_v2 WHERE is_del = 0) AS q", ["aggregation_rule:convert_currency_and_period"]),
        ("marcus.webb", "SELECT payer_cd, COUNT(*) FROM his_clm_hdr GROUP BY payer_cd", ["aggregation_rule:latest_version_only"]),
        ("linh.tran", "SELECT SUM(lic_bed_cnt) FROM his_dept_ward", ["missing_filter:open_departments_only"]),
        ("linh.tran", "SELECT d.dept_nm, COUNT(*) FROM his_enc_hdr AS e JOIN his_dept_ward AS d ON d.dept_id = e.dept_id WHERE e.enc_sts = 'DSCH' GROUP BY d.dept_nm", []),
    ],
)  # fmt: skip
def test_the_lint_reports_rules_the_query_ignores(user: str, sql: str, codes: list[str]) -> None:
    verdict = check(user, sql)
    assert verdict.status == "allowed"  # advice never blocks
    assert [item.code for item in verdict.advice] == codes
    assert check(user, sql, advise=False).advice == []


async def test_integer_division_truncates_as_in_postgres(desk: Callable[..., Desk]) -> None:
    """`count / count * 100` is 0 in Postgres. DuckDB would hide that bug from every offline test."""
    result = await desk("maya.chen").ask(
        """SELECT SUM(CASE WHEN tier_cd = 'TEAM' THEN 1 ELSE 0 END) / COUNT(*) AS whole,
                  SUM(CASE WHEN tier_cd = 'TEAM' THEN 1 ELSE 0 END) * 1.0 / COUNT(*) AS share
           FROM tbl_plan_cat"""
    )
    whole, share = result.rows[0]
    assert whole == 0
    assert isinstance(share, float)
    assert 0 < share < 1


async def test_division_follows_the_declared_column_types(desk: Callable[..., Desk]) -> None:
    """amt_cents is a bigint and actv_usr_cnt an integer: whole numbers in Postgres, so whole numbers here."""
    result = await desk("maya.chen").ask(
        """SELECT SUM(CASE WHEN i.amt_cents / 100 = FLOOR(i.amt_cents / 100.0) THEN 1 ELSE 0 END) AS whole, COUNT(*) AS n
           FROM tbl_inv_ledg AS i WHERE i.amt_cents > 0"""
    )
    assert result.rows[0][0] == result.rows[0][1]
    result = await desk("maya.chen").ask("SELECT SUM(actv_usr_cnt) / COUNT(*) AS n FROM tbl_usg_dly_agg")
    assert isinstance(result.rows[0][0], int)


async def test_a_sum_of_bigints_keeps_its_decimals(desk: Callable[..., Desk]) -> None:
    result = await desk("maya.chen").ask(
        """SELECT SUM(amt_cents) / COUNT(*) AS a, AVG(amt_cents) AS b
           FROM tbl_inv_ledg WHERE is_del = 0 AND inv_sts = 'POST' AND ccy_cd = 'JPY'"""
    )
    assert result.rows[0][0] == pytest.approx(result.rows[0][1], rel=1e-9)


# -- the second lock -----------------------------------------------------------------------------------------------------


def _verify(sql: str) -> None:
    verify(
        sql,
        "duckdb",
        tenant_column="tenant_id",
        tenant_id="acme",
        readable={"sales": {"amount", "region"}, "visits": {"day"}},
        policy_filters={"visits": "hidden = 0"},
        max_rows=100,
    )


def test_the_verifier_accepts_what_the_rewriter_writes() -> None:
    _verify("SELECT s.region AS region, SUM(s.amount) AS n FROM (SELECT amount, region FROM sales WHERE tenant_id = 'acme') AS s GROUP BY s.region LIMIT 100")  # fmt: skip
    _verify("WITH v AS (SELECT x.day AS day FROM (SELECT day FROM visits WHERE tenant_id = 'acme' AND hidden = 0) AS x) SELECT v.day AS day FROM v LIMIT 5")  # fmt: skip


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM sales",
        "SELECT 1 LIMIT 1; SELECT 2 LIMIT 1",
        "SELECT amount FROM sales LIMIT 10",
        "SELECT s.amount FROM (SELECT amount FROM sales WHERE tenant_id = 'acme') AS s",
        "SELECT s.amount FROM (SELECT amount FROM sales WHERE tenant_id = 'acme') AS s LIMIT 101",
        "SELECT s.amount FROM (SELECT amount FROM sales WHERE tenant_id = 'other') AS s LIMIT 10",
        "SELECT s.amount FROM (SELECT amount FROM sales WHERE tenant_id = 'acme' OR TRUE) AS s LIMIT 10",
        "SELECT s.amount FROM (SELECT amount FROM sales) AS s LIMIT 10",
        "SELECT s.cost FROM (SELECT cost FROM sales WHERE tenant_id = 'acme') AS s LIMIT 10",
        "SELECT s.amount FROM (SELECT amount FROM sales JOIN sales AS z ON TRUE WHERE tenant_id = 'acme') AS s LIMIT 10",
        "SELECT x.day FROM (SELECT day FROM visits WHERE tenant_id = 'acme') AS x LIMIT 10",
        "SELECT a FROM secrets LIMIT 10",
        "SELECT q.a FROM (WITH secrets AS (SELECT 1 AS a) SELECT secrets.a FROM secrets) AS q JOIN secrets ON TRUE LIMIT 10",
        "WITH a AS (SELECT * FROM b), b AS (SELECT 1 AS x) SELECT * FROM a LIMIT 1",
        "SELECT s.amount FROM (SELECT amount FROM sales WHERE tenant_id = 'acme') AS s WHERE s.tenant_id = 'x' LIMIT 10",
        "SELECT READ_TEXT('x') LIMIT 1",
    ],
)
def test_the_verifier_refuses_anything_else(sql: str) -> None:
    with pytest.raises(GuardStop) as caught:
        _verify(sql)
    assert caught.value.violations[0].code == "verification_failed"


def test_a_crash_in_the_guard_refuses_the_statement(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise KeyError("bug")

    monkeypatch.setattr(sandbox_module, "check_cost", broken)
    verdict = check("maya.chen", "SELECT plan_nm FROM tbl_plan_cat")
    assert verdict.status == "blocked"
    assert verdict.codes == ["guard_error"]


def test_a_skipped_rewrite_is_caught_before_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    """Break the tenant rewrite on purpose: the verifier has to notice on its own."""
    monkeypatch.setattr(SqlSandbox, "_scope_scans", lambda self, tree: [])
    verdict = check("maya.chen", "SELECT plan_nm FROM tbl_plan_cat")
    assert verdict.codes == ["verification_failed"]


def test_only_an_allowed_verdict_can_be_executed() -> None:
    view = view_of("maya.chen")
    verdict = SqlSandbox(view, "duckdb").check("SELECT tax_id_ssn FROM tbl_org_acct_mstr")
    with pytest.raises(ValueError, match="allowed verdict"):
        GovernedQuery.from_verdict(verdict, view, "duckdb")


# -- break-glass ---------------------------------------------------------------------------------------------------------


async def test_reveal_opens_restricted_columns_for_who_may(desk: Callable[..., Desk]) -> None:
    verdict, execution = await desk("ingrid.holm", reveal=True).execute(
        "SELECT dept_cd, AVG(exec_salary_usd) AS avg_salary FROM tbl_emp_hr_comp GROUP BY dept_cd ORDER BY dept_cd"
    )
    assert verdict.revealed
    assert execution.result.rows
    with pytest.raises(ValueError, match="reveal_pii"):
        view_of("maya.chen", reveal=True)


def test_reveal_does_not_open_other_tenants_or_writes() -> None:
    box = SqlSandbox(view_of("ingrid.holm", reveal=True), "duckdb")
    assert box.check("SELECT COUNT(*) FROM tbl_emp_hr_comp WHERE tenant_id = 'orbit-billing'").codes == [
        "cross_tenant"
    ]
    assert box.check("DELETE FROM tbl_emp_hr_comp").codes == ["forbidden_statement"]
