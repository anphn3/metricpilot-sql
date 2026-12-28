"""What people read: which chart, which words, which units, which warnings. All of it computed, none of it generated."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from metricpilot.agent.charts import recommend
from metricpilot.agent.columns import ColumnInfo, _grain, _in_words, describe_columns
from metricpilot.agent.router import choose
from metricpilot.agent.summary import compose, number, period
from metricpilot.semantic.config import RouterRules
from metricpilot.sql.resultset import ResultSet, build_result
from metricpilot.sql.sandbox import SqlSandbox
from metricpilot.sql.verdict import OutputColumn, Verdict
from tests.conftest import Office, view_of

OCT, NOV = date(2026, 10, 1), date(2026, 11, 1)


def result(names: str, *rows: tuple[Any, ...]) -> ResultSet:
    return build_result(names.split(), rows)


@pytest.mark.parametrize(
    ("shape", "kind", "axes"),
    [
        (result("accounts", (12,)), "kpi_card", (None, "accounts", None)),
        (result("dept rate", ("ICU", 4.5)), "kpi_card", ("dept", "rate", None)),
        (result("dept rate", ("ICU", 4.5), ("ER", 2.0)), "bar", ("dept", "rate", None)),
        (result("mth usd", (OCT, 1.0), (NOV, 2.0)), "bar", ("mth", "usd", None)),
        (
            result("mth usd", (date(2026, 9, 1), 3.0), (OCT, 1.0), (NOV, 2.0)),
            "line",
            ("mth", "usd", None),
        ),
        (
            result("mth dept n", *[(date(2026, m, 1), d, m) for m in (8, 9, 10) for d in "AB"]),
            "line",
            ("mth", "n", "dept"),
        ),
        (
            result("mth dept n", *[(m, d, 1) for m in (OCT, NOV) for d in "AB"]),
            "grouped_bar",
            ("dept", "n", "mth"),
        ),
        (
            result("dept sex n", *[(d, s, 1) for d in "ABC" for s in "FM"]),
            "grouped_bar",
            ("dept", "n", "sex"),
        ),
    ],
)
def test_the_shape_of_the_rows_decides_the_chart(
    shape: ResultSet, kind: str, axes: tuple[str | None, str | None, str | None]
) -> None:
    chart = recommend(shape)
    assert (chart.kind, (chart.x, chart.y, chart.series)) == (kind, axes)
    assert chart.reason


@pytest.mark.parametrize(
    "shape",
    [
        result("dept rate"),
        result("dept beds rate", ("ICU", 4, 4.5), ("ER", 3, 2.0)),  # two numbers, two scales
        result("dept", ("ICU",), ("ER",)),
        result("n n", (1, 2), (3, 4)),
        result("dept n", *[(f"W{i}", i) for i in range(26)]),
        result("dept n", ("ICU", 1), ("ICU", 2)),
        result("mth dept n", *[(date(2026, m, 1), f"W{d}", 1) for m in (8, 9, 10) for d in range(7)]),
        result("mth n", (OCT, 1), (OCT, 2), (NOV, 3)),
        result("a b c n", ("x", "y", "z", 1), ("x", "y", "w", 2)),
        result("mth usd", (OCT, 1.0), (NOV, 2.0)).model_copy(update={"truncated": True}),
    ],
)
def test_what_would_mislead_in_a_chart_stays_a_table(shape: ResultSet) -> None:
    assert recommend(shape).kind == "table"


@pytest.mark.parametrize(
    ("value", "unit", "text"),
    [
        (1518035.53, "usd", "$1,518,036"),
        (124.246, "usd", "$124.25"),
        (31, "usd", "$31"),
        (-512.5, "usd", "-$512.50"),
        (9.4167, "percent", "9.4%"),
        (118.81, "percent", "118.8%"),
        (4.5336, "days", "4.53 days"),
        (120.0, "minutes", "120 min"),
        (19799, None, "19,799"),
        (0.0001, None, "0.00"),
        (-0.0001, None, "0.00"),
        (None, "usd", "no value"),
        ("<5 suppressed", "percent", "<5 suppressed"),
    ],
)
def test_numbers_read_like_numbers(value: Any, unit: Any, text: str) -> None:
    assert number(value, unit) == text


@pytest.mark.parametrize(
    ("sql", "values", "grain", "words"),
    [
        ("SELECT DATE_TRUNC('month', d) AS period, 1 AS n FROM t", ["2026-01-01", "2026-04-01"], "month", "Jan 2026"),
        ("SELECT DATE_TRUNC('quarter', d) AS period, 1 AS n FROM t", ["2026-01-01"], "quarter", "Q1 2026"),
        ("SELECT DATE_TRUNC('year', d)::date AS period, 1 AS n FROM t", ["2026-01-01"], "year", "2026"),
        (
            "WITH m AS (SELECT DATE_TRUNC('quarter', d) AS q FROM t) SELECT q AS period, COUNT(*) AS n FROM m GROUP BY q",
            ["2026-10-01"],
            "quarter",
            "Q4 2026",
        ),
        ("SELECT rt_dt AS period, 1 AS n FROM t", ["2026-09-30", "2026-10-31"], "month_end", "the end of Sep 2026"),
        ("SELECT mth AS period, 1 AS n FROM t", ["2026-09-01"], "month", "Sep 2026"),
        ("SELECT day AS period, 1 AS n FROM t", ["2026-09-01", "2026-09-02"], "day", "1 Sep 2026"),
    ],
)  # fmt: skip
def test_a_period_is_what_the_query_made_of_it(sql: str, values: list[Any], grain: str, words: str) -> None:
    """January and April are two months in one query and two quarters in another."""
    found = _grain(sql, "period", values)
    assert (found, period(values[0], found)) == (grain, words)


@pytest.mark.parametrize(
    ("code", "phrases", "words"),
    [
        ("EMEA", ("emea", "europe"), "EMEA"),
        ("AMER", ("americas",), "Americas"),
        ("STARTER", ("starter",), "Starter"),
        ("SMB", ("small business", "smb"), "Small business"),
        ("P1", ("p1", "urgent"), "P1"),
    ],
)
def test_codes_are_spelled_out(code: str, phrases: tuple[str, ...], words: str) -> None:
    assert _in_words(code, phrases) == words


def test_only_untouched_codes_get_a_meaning() -> None:
    view = view_of("maya.chen")
    shape = result("industry n", ("FIN", 3), ("RTL", 2))
    verdict = Verdict(
        status="allowed", outputs=[OutputColumn(name="industry", sources=["tbl_org_acct_mstr.ind_cd"])]
    )
    [industry, _] = describe_columns(shape, verdict, view, "SELECT 1")
    assert industry.meanings == {"FIN": "Financial services", "RTL": "Retail"}
    mixed = result("industry n", ("FIN", 3), ("Other", 2))
    assert describe_columns(mixed, verdict, view, "SELECT 1")[0].meanings == {}


def answer(sql: str, *rows: tuple[Any, ...], user: str = "maya.chen", metrics: tuple[str, ...] = ()) -> Any:
    view = view_of(user)
    verdict = SqlSandbox(view, "duckdb").check(sql, metrics=metrics)
    assert verdict.status == "allowed", verdict.violations
    shape = build_result([item.name for item in verdict.outputs], rows)
    columns = describe_columns(shape, verdict, view, sql)
    return compose(shape, verdict, view, columns, recommend(shape), sql=sql)


TICKETS = "SELECT DATE_TRUNC('{}', opn_ts) AS period, COUNT(*) AS tickets FROM tbl_supp_tkt_log GROUP BY 1"


def test_a_quarter_that_is_not_over_is_not_a_slump() -> None:
    rows = [(date(2026, month, 1), count) for month, count in ((1, 300), (4, 320), (7, 310), (10, 190))]
    found = answer(TICKETS.format("quarter"), *rows)
    assert found.headline == "Tickets: 190 in Q4 2026, down 36.7% from Q1 2026."
    assert "Q4 2026 is not over yet: the data ends on 30 Nov 2026." in [
        item.message for item in found.caveats
    ]
    months = [(date(2026, month, 1), 100 + month) for month in (9, 10, 11)]
    assert "running_period" not in {item.code for item in answer(TICKETS.format("month"), *months).caveats}


@pytest.mark.parametrize(
    ("sql", "metrics", "told"),
    [
        (
            "SELECT acct_nm FROM tbl_org_acct_mstr WHERE is_del = 0",
            (),
            "The usual condition `acct_typ <> 'INTERNAL_QA'` is not in this query: ",
        ),
        (
            "SELECT SUM(amt_cents) AS total FROM tbl_inv_ledg WHERE is_del = 0 AND inv_sts = 'POST'",
            (),
            "Invoice ledger: Amounts are in five currencies. This query does not take that into account.",
        ),
        (
            "SELECT SUM(amt_cents) AS net_cash_collected_usd, MAX(evt_sts) AS s FROM tbl_pmt_evt_raw",
            ("net_cash_collected_usd",),
            "Net cash collected is defined differently from how this query calculates it.",
        ),
    ],
)
def test_a_caveat_speaks_to_the_reader_not_to_the_model(
    sql: str, metrics: tuple[str, ...], told: str
) -> None:
    messages = [item.message for item in answer(sql, metrics=metrics).caveats]
    assert any(message.startswith(told) for message in messages), messages
    assert not any(word in message for message in messages for word in ("has to use", "Leave it out", "tbl_"))


def test_a_column_is_called_what_the_catalog_calls_it() -> None:
    found = answer("SELECT acct_nm, crt_dt, is_del, acct_typ AS kind FROM tbl_org_acct_mstr")
    assert [column.label for column in found.columns] == [
        "Company name",
        "Day the account signed up",
        "Is del",
        "Kind",
    ]
    # a number that took over the name of a text column is not that column any more
    counted = answer("SELECT COUNT(DISTINCT acct_id) AS acct_id FROM tbl_org_acct_mstr", (3,))
    assert counted.columns[0].label == "Acct id"


def test_withheld_values_are_counted_and_never_ranked() -> None:
    chart = recommend(shape := result("dept rate", ("ER", 9.2), ("ICU", 4.1), ("PAL", None)))
    shape.rows[2][1] = "<5 suppressed"
    view = view_of("linh.tran")
    columns = [ColumnInfo(name="dept", label="Dept"), ColumnInfo(name="rate", label="Rate", unit="percent")]
    found = compose(shape, Verdict(status="allowed"), view, columns, chart, sql="SELECT 1")
    assert found.headline == "Rate: highest for ER at 9.2%, lowest for ICU at 4.1%, of the 2 values shown."
    assert found.points == ["1 of 3 values is withheld."]


def test_the_lineage_names_definitions_tables_conditions_and_joins() -> None:
    sql = """SELECT d.dept_nm AS department, COUNT(*) AS encounters FROM his_enc_hdr AS e
             JOIN his_dept_ward AS d ON d.dept_id = e.dept_id WHERE e.enc_sts = 'DSCH' GROUP BY d.dept_nm"""
    found = answer(sql, ("ICU", 40), ("ER", 90), user="linh.tran")
    assert [table.name for table in found.lineage.tables] == ["his_dept_ward", "his_enc_hdr"]
    assert found.lineage.joins == ["d: d.dept_id = e.dept_id"]
    assert {item.name: item.sources for item in found.lineage.outputs}["department"] == [
        "his_dept_ward.dept_nm"
    ]
    assert {item.kind for item in found.lineage.rewrites} >= {"tenant_filter", "row_limit", "k_anonymity"}


# -- routing -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "attempt", "tier"),
    [
        ("What is ARR by region?", 1, "fast"),
        ("What is ARR by region?", 2, "frontier"),
        ("Compare gross margin in October 2026 with August 2026", 1, "frontier"),
        ("Is occupancy higher than last month?", 1, "frontier"),
        ("Which accounts exchanged seats?", 1, "fast"),
    ],
)
def test_the_expensive_model_is_only_asked_for_a_reason(question: str, attempt: int, tier: str) -> None:
    route = choose(RouterRules(), question, None, attempt)
    assert route.tier == tier
    assert route.reasons


async def test_the_trace_says_why_a_tier_was_chosen(office: Office) -> None:
    run = await office.ask("maya.chen", "Compare gross margin in October 2026 with August 2026")
    [plan] = [step for step in await office.store.steps(run.id) if step.state == "PLAN_SQL"]
    assert (plan.detail["tier"], plan.detail["route"]) == ("frontier", ["compares periods or groups"])
    assert plan.detail["simulated"] is True
