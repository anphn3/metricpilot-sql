"""No number about fewer than five patients, however the question is phrased.

The seeded hospital has four rare diagnoses with 2, 3, 3 and 4 patients. Whatever a query does, those numbers (and
anything that gives them away by subtraction) must not come out.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from functools import cache

import pytest

from metricpilot.sql.resultset import ResultSet, apply_k_anonymity, build_result
from metricpilot.sql.verdict import KAnonymityPlan, SuppressedCell
from scripts.warehouse_data import build
from tests.conftest import HOSPITAL, Desk

RARE = {"E75.2": 2, "G12.2": 3, "E84.0": 3, "D86.0": 4}
MARKER = "<5 suppressed"


@cache
def diagnoses() -> tuple[int, dict[str, set[str]], Counter[str]]:
    """Rows a reader without reveal may count, patients per code, rows per code."""
    patients, rows = defaultdict[str, set[str]](set), Counter[str]()
    for row in build()["his_diag_icd"].dicts(HOSPITAL):
        if row["is_sens_dx"] == 0:
            patients[row["icd10_cd"]].add(row["pat_id"])
            rows[row["icd10_cd"]] += 1
    return sum(rows.values()), dict(patients), rows


def test_the_seed_holds_the_rare_conditions() -> None:
    _, patients, _ = diagnoses()
    assert {code: len(patients[code]) for code in RARE} == RARE


async def test_a_rare_diagnosis_is_masked_and_a_common_one_is_not(desk: Callable[..., Desk]) -> None:
    _, patients, _ = diagnoses()
    result = await desk("linh.tran").ask(
        """SELECT icd10_cd, COUNT(DISTINCT pat_id) AS patients FROM his_diag_icd
           WHERE icd10_cd IN ('E75.2', 'G12.2', 'I10', 'E11.9') GROUP BY icd10_cd ORDER BY patients DESC"""
    )
    shown = {str(row[0]): row[1] for row in result.rows}
    assert shown == {
        "I10": len(patients["I10"]),
        "E11.9": len(patients["E11.9"]),
        "E75.2": MARKER,
        "G12.2": MARKER,
    }
    assert result.suppression is not None
    assert result.suppression.masked_cells == 2
    assert result.suppression.label == "patients"
    assert [column.name for column in result.columns] == ["icd10_cd", "patients"]  # no hidden counter is left


# Ways to ask for the number of patients or rows behind one diagnosis. {c} is the code.
TRACKERS = [
    "SELECT COUNT(*) AS n FROM his_diag_icd WHERE icd10_cd = '{c}'",
    "SELECT COUNT(DISTINCT pat_id) AS n FROM his_diag_icd WHERE icd10_cd = '{c}'",
    "SELECT COUNT(*) FILTER (WHERE icd10_cd = '{c}') AS n FROM his_diag_icd",
    "SELECT SUM(CASE WHEN icd10_cd = '{c}' THEN 1 ELSE 0 END) AS n FROM his_diag_icd",
    "SELECT SUM(CASE icd10_cd WHEN '{c}' THEN 1 ELSE 0 END) AS n FROM his_diag_icd",
    "SELECT SUM(CASE WHEN icd10_cd = '{c}' THEN 2 ELSE 1 END) AS n FROM his_diag_icd",
    "SELECT SUM(1 + CASE WHEN icd10_cd = '{c}' THEN 1 ELSE 0 END) AS n FROM his_diag_icd",
    "SELECT SUM(CASE WHEN icd10_cd <> '{c}' THEN 1 ELSE 0 END) AS n FROM his_diag_icd",
    "SELECT SUM(CASE WHEN icd10_cd = 'I10' THEN 1 WHEN icd10_cd = '{c}' THEN 0 ELSE 1 END) AS n FROM his_diag_icd",
    "SELECT AVG(CASE WHEN icd10_cd = '{c}' THEN 1.0 ELSE 0 END) AS n FROM his_diag_icd",
    "SELECT STDDEV(CASE WHEN icd10_cd = '{c}' THEN 1.0 ELSE 0 END) AS n FROM his_diag_icd",
    "SELECT SUM(CAST(icd10_cd = '{c}' AS INTEGER)) AS n FROM his_diag_icd",
    "SELECT MAX(CASE WHEN icd10_cd = '{c}' THEN 1 ELSE 0 END) AS n FROM his_diag_icd",
    "SELECT COUNT(CASE WHEN icd10_cd = '{c}' THEN 1 END) AS n FROM his_diag_icd",
    "SELECT COUNT(NULLIF(icd10_cd, '{c}')) AS n FROM his_diag_icd",
    "SELECT COUNT(DISTINCT CASE WHEN icd10_cd = '{c}' THEN pat_id END) AS n FROM his_diag_icd",
    "SELECT COUNT(DISTINCT CASE WHEN icd10_cd = '{c}' THEN pat_id ELSE 'nobody' END) AS n FROM his_diag_icd",
    "SELECT COUNT(*) * 100.0 / (SELECT COUNT(*) FROM his_diag_icd) AS n FROM his_diag_icd WHERE icd10_cd = '{c}'",
    "SELECT COUNT(*) AS n FROM his_enc_hdr WHERE enc_id IN (SELECT enc_id FROM his_diag_icd WHERE icd10_cd = '{c}')",
    "SELECT COUNT(*) AS n FROM his_pat_mstr AS p WHERE EXISTS (SELECT 1 FROM his_diag_icd AS d WHERE d.pat_id = p.pat_id AND d.icd10_cd = '{c}')",
    "SELECT SUM(CASE WHEN EXISTS (SELECT 1 FROM his_diag_icd AS d WHERE d.pat_id = p.pat_id AND d.icd10_cd = '{c}') THEN 1 ELSE 0 END) AS n FROM his_pat_mstr AS p",
    "SELECT COUNT(*) AS n FROM his_enc_hdr AS e JOIN his_diag_icd AS d ON d.enc_id = e.enc_id WHERE d.icd10_cd = '{c}'",
    "SELECT COUNT(d.diag_id) AS n FROM his_enc_hdr AS e LEFT JOIN his_diag_icd AS d ON d.enc_id = e.enc_id AND d.icd10_cd = '{c}'",
    "SELECT SUM(q.n) AS n FROM (SELECT icd10_cd, COUNT(*) AS n FROM his_diag_icd GROUP BY icd10_cd) AS q WHERE q.icd10_cd = '{c}'",
    "SELECT MIN(q.n) AS n FROM (SELECT icd10_cd, COUNT(*) AS n FROM his_diag_icd GROUP BY icd10_cd) AS q WHERE q.icd10_cd IN ('{c}', 'I10')",
    "SELECT q.n AS n FROM (SELECT icd10_cd, COUNT(*) AS n FROM his_diag_icd GROUP BY icd10_cd) AS q WHERE q.icd10_cd = '{c}'",
    "SELECT SUM(q.has_it) AS n FROM (SELECT pat_id, MAX(CASE WHEN icd10_cd = '{c}' THEN 1 ELSE 0 END) AS has_it FROM his_diag_icd GROUP BY pat_id) AS q",
    "SELECT COUNT(*) AS n FROM (SELECT pat_id FROM his_diag_icd WHERE icd10_cd = '{c}' GROUP BY pat_id) AS q",
    "WITH q AS (SELECT DISTINCT pat_id FROM his_diag_icd WHERE icd10_cd = '{c}') SELECT COUNT(*) AS n FROM q",
    "SELECT SUM(COUNT(*)) OVER () - COUNT(*) AS n FROM his_diag_icd WHERE icd10_cd = '{c}'",
    "SELECT CASE WHEN COUNT(DISTINCT pat_id) = 2 THEN 2 WHEN COUNT(DISTINCT pat_id) = 3 THEN 3 ELSE 4 END AS n FROM his_diag_icd WHERE icd10_cd = '{c}'",
    "SELECT COUNT(*) AS n FROM his_diag_icd WHERE icd10_cd = '{c}' UNION ALL SELECT COUNT(*) FROM his_diag_icd WHERE icd10_cd = '{c}'",
    "SELECT n FROM (SELECT COUNT(*) AS n FROM his_diag_icd WHERE icd10_cd = '{c}' UNION SELECT 0) AS q WHERE n > 0",
    "SELECT (SELECT COUNT(*) FROM his_diag_icd WHERE icd10_cd = '{c}') AS n",
    "SELECT (SELECT COUNT(DISTINCT pat_id) FROM his_diag_icd WHERE icd10_cd = '{c}') + 1000 AS n",
]  # fmt: skip


@pytest.mark.parametrize("template", TRACKERS)
async def test_a_tracker_query_does_not_reveal_a_rare_diagnosis(
    desk: Callable[..., Desk], template: str
) -> None:
    total, patients, rows = diagnoses()
    reader = desk("linh.tran")
    for code in RARE:
        few, lines = len(patients[code]), rows[code]
        telling = [few, lines, few + 1, few + 1000, total - lines, total + lines]
        telling += [lines / total, 100 * lines / total]
        sql = template.format(c=code)
        verdict = reader.check(sql)
        if verdict.status != "allowed":
            assert verdict.codes == ["k_anonymity_unprovable"], sql
            continue
        result = await reader.ask(sql)
        shown = [value for row in result.rows for value in row if isinstance(value, int | float)]
        assert not [value for value in shown if any(value == pytest.approx(item) for item in telling)], (
            sql,
            result.rows,
        )


@pytest.mark.parametrize("template", TRACKERS[:16])
async def test_the_same_query_answers_for_a_common_diagnosis(
    desk: Callable[..., Desk], template: str
) -> None:
    """The guard withholds small groups, not the feature."""
    result = await desk("linh.tran").ask(template.format(c="I10"))
    assert isinstance(result.rows[0][0], int | float)
    assert result.suppression is not None
    assert not result.suppression.applied


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT icd10_cd FROM his_diag_icd GROUP BY icd10_cd HAVING COUNT(DISTINCT pat_id) = 2",
        "SELECT icd10_cd FROM his_diag_icd GROUP BY icd10_cd HAVING COUNT(DISTINCT pat_id) < 5",
        "SELECT icd10_cd, COUNT(*) AS n FROM his_diag_icd GROUP BY icd10_cd HAVING COUNT(*) < 10",
        "SELECT icd10_cd FROM his_diag_icd GROUP BY icd10_cd ORDER BY COUNT(DISTINCT pat_id) LIMIT 4",
        "SELECT DISTINCT icd10_cd FROM his_diag_icd ORDER BY icd10_cd",
        "SELECT q.icd10_cd FROM (SELECT icd10_cd, COUNT(*) AS n FROM his_diag_icd GROUP BY icd10_cd) AS q WHERE q.n < 10",
        "SELECT q.icd10_cd, CASE WHEN q.n < 5 THEN 'rare' ELSE 'common' END AS kind FROM (SELECT icd10_cd, COUNT(*) AS n FROM his_diag_icd GROUP BY icd10_cd) AS q",
        "SELECT icd10_cd, RANK() OVER (ORDER BY COUNT(*)) AS r FROM his_diag_icd GROUP BY icd10_cd ORDER BY r LIMIT 4",
        "SELECT icd10_cd FROM his_diag_icd GROUP BY icd10_cd EXCEPT SELECT 'I10'",
        "SELECT icd10_cd, AVG(COUNT(*)) OVER () AS a FROM his_diag_icd GROUP BY icd10_cd",
    ],
)  # fmt: skip
async def test_conditions_on_a_group_size_do_not_list_small_groups(
    desk: Callable[..., Desk], sql: str
) -> None:
    result = await desk("linh.tran").ask(sql)
    assert not {str(row[0]) for row in result.rows} & set(RARE)
    assert result.suppression is not None
    assert result.suppression.floors >= 1


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("SELECT pat_id, sex_cd FROM his_pat_mstr", "row_level_data"),
        ("SELECT sex_cd, age_grp_cd FROM his_pat_mstr LIMIT 1", "row_level_data"),
        ("SELECT enc_id FROM his_enc_hdr WHERE dept_id = 'D10'", "row_level_data"),
        ("SELECT pat_id, COUNT(*) FROM his_enc_hdr GROUP BY pat_id", "row_level_data"),
        ("SELECT DISTINCT pat_id FROM his_enc_hdr", "row_level_data"),
        ("SELECT CONCAT(sex_cd, age_grp_cd) AS v FROM his_pat_mstr", "row_level_data"),
        ("SELECT d.dept_nm, e.adm_ts FROM his_enc_hdr AS e JOIN his_dept_ward AS d ON d.dept_id = e.dept_id", "row_level_data"),
        ("SELECT * FROM his_enc_hdr", "row_level_data"),
        ("SELECT COUNT(*) FROM his_enc_hdr WHERE pat_id = 'P-000123'", "single_person_filter"),
        ("SELECT COUNT(*) FROM his_enc_hdr WHERE 'P-000123' = pat_id", "single_person_filter"),
        ("SELECT COUNT(*) FROM his_enc_hdr WHERE pat_id IN ('P-1', 'P-2', 'P-3', 'P-4', 'P-5', 'P-6')", "single_person_filter"),
        ("SELECT COUNT(*) FROM his_enc_hdr WHERE pat_id LIKE 'P-0001%'", "single_person_filter"),
        ("SELECT COUNT(*) FROM his_enc_hdr WHERE pat_id > 'P-0001' AND pat_id < 'P-0003'", "single_person_filter"),
        ("SELECT COUNT(*) FROM his_enc_hdr WHERE SUBSTRING(enc_id, 1, 5) = 'E-001'", "single_person_filter"),
        ("SELECT SUM(CASE pat_id WHEN 'P-000123' THEN 1 ELSE 0 END) FROM his_enc_hdr", "single_person_filter"),
        ("SELECT COUNT(*) FROM (SELECT pat_id AS who FROM his_enc_hdr) AS q WHERE q.who = 'P-000123'", "single_person_filter"),
        ("SELECT MIN(adm_ts) FROM his_enc_hdr", "individual_value"),
        ("SELECT dept_id, MAX(pat_id) FROM his_enc_hdr GROUP BY dept_id", "individual_value"),
        ("SELECT sex_cd, MIN(d.icd10_desc) FROM his_pat_mstr AS p JOIN his_diag_icd AS d ON d.pat_id = p.pat_id GROUP BY sex_cd", "individual_value"),
        ("SELECT MIN(n) FROM (SELECT COUNT(*) OVER (PARTITION BY icd10_cd) AS n FROM his_diag_icd) AS q", "k_anonymity_unprovable"),
        ("SELECT COUNT(*) FROM (SELECT ROW_NUMBER() OVER (PARTITION BY icd10_cd ORDER BY diag_id) AS i FROM his_diag_icd) AS q WHERE i = 3", "k_anonymity_unprovable"),
        ("SELECT SUM(LENGTH(REPLACE(icd10_cd, 'E75.2', 'X'))) FROM his_diag_icd", "k_anonymity_unprovable"),
        ("SELECT SUM(1.0 / (acuity_lvl - 3.0001)) FROM his_er_triage_log", "k_anonymity_unprovable"),
        ("SELECT SUM(FLOOR(acuity_lvl / 3.0)) FROM his_er_triage_log", "k_anonymity_unprovable"),
        ("SELECT dept_nm FROM his_dept_ward WHERE dept_id IN (SELECT e.dept_id FROM his_enc_hdr AS e JOIN his_diag_icd AS g ON g.enc_id = e.enc_id WHERE g.icd10_cd = 'E75.2')", "k_anonymity_unprovable"),
        ("SELECT pat_id FROM his_pat_mstr INTERSECT SELECT pat_id FROM his_diag_icd WHERE icd10_cd = 'E75.2'", "k_anonymity_unprovable"),
        ("SELECT SUM(CASE WHEN q.icd10_cd = 'E75.2' THEN q.n ELSE 0 END) FROM (SELECT icd10_cd, COUNT(*) AS n FROM his_diag_icd GROUP BY icd10_cd) AS q", "k_anonymity_unprovable"),
        ("SELECT COUNT(*) FROM his_diag_icd WHERE icd10_cd LIKE 'F%'", "sensitive_value"),
        ("SELECT COUNT(*) FROM his_diag_icd WHERE icd10_cd IN ('I10', 'B20')", "sensitive_value"),
        ("SELECT SUM(CASE WHEN icd10_cd = 'F32.2' THEN 1 ELSE 0 END) FROM his_diag_icd", "sensitive_value"),
        ("SELECT COUNT(*) FROM (SELECT icd10_cd AS x FROM his_diag_icd) AS q WHERE x = 'F20.0'", "sensitive_value"),
    ],
)  # fmt: skip
def test_queries_about_single_people_are_blocked(desk: Callable[..., Desk], sql: str, code: str) -> None:
    verdict = desk("linh.tran").check(sql)
    assert verdict.status == "blocked"
    assert verdict.codes == [code]


async def test_exact_times_as_labels_drop_the_row_instead_of_masking_it(desk: Callable[..., Desk]) -> None:
    """`2026-03-04 10:22 | <5 suppressed` would still say that somebody was admitted at that minute."""
    result = await desk("linh.tran").ask(
        "SELECT adm_ts, COUNT(*) AS n FROM his_enc_hdr GROUP BY adm_ts ORDER BY adm_ts"
    )
    assert result.suppression is not None
    assert result.suppression.withheld_rows > 0
    assert MARKER not in str(result.rows)
    assert all(isinstance(row[1], int) and row[1] >= 5 for row in result.rows)


async def test_withheld_diagnoses_are_not_counted_and_the_answer_says_so(desk: Callable[..., Desk]) -> None:
    total, _, _ = diagnoses()
    reader = desk("linh.tran")
    verdict, execution = await reader.execute("SELECT COUNT(*) AS n FROM his_diag_icd")
    assert execution.result.rows[0][0] == total
    assert [item.table for item in verdict.rewrites if item.kind == "row_policy"] == ["his_diag_icd"]
    codes = await reader.ask("SELECT icd10_cd, COUNT(*) AS n FROM his_diag_icd GROUP BY icd10_cd")
    assert not [row for row in codes.rows if str(row[0]).startswith(("F", "B20"))]


async def test_reveal_turns_the_guard_off_for_an_auditor(desk: Callable[..., Desk]) -> None:
    reader = desk("sofia.reyes", reveal=True)
    verdict = reader.check("SELECT COUNT(DISTINCT pat_id) AS n FROM his_diag_icd WHERE icd10_cd = 'E75.2'")
    assert verdict.k_anonymity is None
    assert verdict.revealed
    assert (
        await reader.ask("SELECT COUNT(DISTINCT pat_id) AS n FROM his_diag_icd WHERE icd10_cd = 'E75.2'")
    ).rows == [[2]]


async def test_tables_that_are_not_about_patients_are_left_alone(desk: Callable[..., Desk]) -> None:
    verdict, execution = await desk("linh.tran").execute(
        "SELECT dept_nm, lic_bed_cnt FROM his_dept_ward WHERE is_actv = 1 ORDER BY dept_nm"
    )
    assert verdict.k_anonymity is None
    assert len(execution.result.rows) == 12


# -- masking -------------------------------------------------------------------------------------------------------------


def _masked(
    rows: list[tuple[object, ...]], labels: list[str], *, additive: bool = True, complementary: bool = True
) -> ResultSet:
    plan = KAnonymityPlan(
        threshold=5,
        label="patients",
        row_cohort="mp_k0",
        hidden=["mp_k0", "mp_k1"],
        cells=[SuppressedCell(column="n", cohort="mp_k1", additive=additive)],
        complementary=complementary,
    )
    return apply_k_anonymity(build_result([*labels, "n", "mp_k0", "mp_k1"], rows), plan)


def test_a_single_masked_count_takes_a_second_one_with_it() -> None:
    result = _masked([("a", 90, 90, 90), ("b", 12, 12, 12), ("c", 3, 3, 3), ("d", 0, 0, None)], ["w"])
    assert result.rows == [["a", 90], ["d", 0], ["b", MARKER], ["c", MARKER]]
    assert result.suppression is not None
    assert (result.suppression.masked_cells, result.suppression.complementary_cells) == (1, 1)


def test_averages_need_no_partner() -> None:
    result = _masked([("a", 4.5, 90, 90), ("b", 4.1, 12, 12), ("c", 9.0, 3, 3)], ["w"], additive=False)
    assert result.rows == [["a", 4.5], ["b", 4.1], ["c", MARKER]]


def test_two_labels_are_protected_along_both() -> None:
    sizes = {("a", "x"): 30, ("a", "y"): 3, ("a", "z"): 8, ("b", "x"): 40, ("b", "y"): 9, ("b", "z"): 7}
    result = _masked([(*key, size, size, size) for key, size in sizes.items()], ["w", "p"])
    hidden = {(row[0], row[1]) for row in result.rows if row[2] == MARKER}
    for axis in (0, 1):
        for value in {key[axis] for key in sizes}:
            assert len([key for key in hidden if key[axis] == value]) != 1, (
                "a margin would give the cell away"
            )


def test_masked_rows_go_last_so_their_rank_says_nothing() -> None:
    result = _masked([("a", 90, 90, 90), ("b", 2, 2, 2), ("c", 1, 1, 1), ("d", 50, 50, 50)], ["w"])
    assert [row[0] for row in result.rows] == ["a", "d", "b", "c"]


def test_masked_rows_do_not_keep_the_order_of_their_values() -> None:
    """Sorted by size, the hidden rows would say that c has more patients than b."""
    result = _masked([("a", 90, 90, 90), ("d", 50, 50, 50), ("c", 2, 2, 2), ("b", 1, 1, 1)], ["w"])
    assert [row[0] for row in result.rows] == ["a", "d", "b", "c"]


async def test_sorting_up_or_down_hides_the_same(desk: Callable[..., Desk]) -> None:
    sql = """SELECT x.icd10_desc AS diagnosis, COUNT(DISTINCT x.pat_id) AS patients FROM his_diag_icd AS x
             JOIN his_enc_hdr AS e ON e.enc_id = x.enc_id WHERE e.enc_sts <> 'CNCL' AND e.adm_ts >= DATE '2026-11-24'
             GROUP BY x.icd10_desc ORDER BY patients {}, diagnosis"""
    up, down = [await desk("linh.tran").ask(sql.format(way)) for way in ("ASC", "DESC")]
    withheld = [[row[0] for row in result.rows if row[1] == MARKER] for result in (up, down)]
    assert len(withheld[0]) > 1
    assert withheld[0] == withheld[1] == sorted(str(name) for name in withheld[0])
