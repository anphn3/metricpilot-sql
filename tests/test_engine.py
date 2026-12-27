"""The database's own locks. These hold even for SQL the sandbox would never let through."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from metricpilot.core.errors import ConfigError, WarehouseError, WarehouseTimeoutError
from metricpilot.sql.engine import DuckDBEngine, _without_data
from metricpilot.sql.resultset import build_result
from metricpilot.sql.sandbox import GovernedQuery
from scripts.seed_warehouses import seed_fingerprint
from tests.conftest import Desk


def raw(
    sql: str, *, timeout_ms: int = 8000, max_plan_rows: int = 10**12, plan: str | None = None
) -> GovernedQuery:
    """Bypasses the sandbox, which only a test can do: the class refuses to be built from anything but a verdict."""
    return GovernedQuery(sql, plan or sql, "duckdb", timeout_ms, max_plan_rows)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE evil (a INT)",
        "INSERT INTO tbl_plan_cat SELECT * FROM tbl_plan_cat",
        "DELETE FROM his_pat_mstr",
        "UPDATE his_pat_mstr SET sex_cd = 'F'",
        "DROP TABLE tbl_inv_ledg",
        "COPY tbl_plan_cat TO 'stolen.csv'",
        "SELECT * FROM read_csv('pyproject.toml')",
        "SELECT * FROM read_text('pyproject.toml')",
        "ATTACH 'other.duckdb'",
        "INSTALL httpfs",
        "LOAD httpfs",
        "SET enable_external_access = true",
        "SET threads = 64",
    ],
)
async def test_the_connection_cannot_write_read_files_or_be_reconfigured(
    engine: DuckDBEngine, sql: str
) -> None:
    count = raw("SELECT (SELECT COUNT(*) FROM tbl_plan_cat), (SELECT COUNT(*) FROM his_pat_mstr)")
    before = (await engine.run(count)).result.rows
    with pytest.raises(WarehouseError):
        await engine.run(raw(sql, plan="SELECT 1"))
    assert (await engine.run(count)).result.rows == before


# About a hundred billion pairs: minutes of work on any machine.
SLOW = """SELECT SUM(SQRT(a.api_call_cnt * 1.0 * b.actv_usr_cnt + c.actv_usr_cnt))
          FROM tbl_usg_dly_agg a, tbl_usg_dly_agg b, (SELECT * FROM tbl_usg_dly_agg LIMIT 50) c"""


async def test_a_statement_is_stopped_at_its_deadline(engine: DuckDBEngine) -> None:
    started = time.perf_counter()
    with pytest.raises(WarehouseTimeoutError):
        await engine.run(raw(SLOW, timeout_ms=200))
    assert time.perf_counter() - started < 3
    assert (await engine.run(raw("SELECT 1 AS a"))).result.rows == [[1]]  # the connection is still usable


async def test_a_deadline_between_two_statements_still_counts(engine: DuckDBEngine) -> None:
    """The first interrupt can fall between EXPLAIN and the query, where it stops nothing. It has to be repeated."""
    for timeout_ms in range(1, 25):
        started = time.perf_counter()
        with pytest.raises(WarehouseTimeoutError):
            await engine.run(raw(SLOW, timeout_ms=timeout_ms))
        assert time.perf_counter() - started < 3


async def test_a_plan_over_the_limit_never_starts(engine: DuckDBEngine) -> None:
    bomb = "SELECT COUNT(*) FROM tbl_inv_ledg a JOIN tbl_inv_ledg b ON a.ccy_cd = b.ccy_cd JOIN tbl_inv_ledg c ON c.ccy_cd = b.ccy_cd"
    with pytest.raises(WarehouseError, match="planner expects") as caught:
        await engine.run(raw(bomb, max_plan_rows=5_000_000))
    assert caught.value.details["kind"] == "too_expensive"


async def test_a_key_join_on_a_low_cardinality_column_is_caught_by_the_planner(
    desk: Callable[..., Desk],
) -> None:
    """Structurally fine (there are equalities), but thousands of lines per currency, cubed, is not."""
    with pytest.raises(WarehouseError, match="planner expects"):
        await desk("maya.chen").execute(
            """SELECT COUNT(*) FROM tbl_inv_ledg AS a JOIN tbl_inv_ledg AS b ON a.ccy_cd = b.ccy_cd
               JOIN tbl_inv_ledg AS c ON c.ccy_cd = b.ccy_cd"""
        )


async def test_database_errors_are_short_and_repairable(engine: DuckDBEngine) -> None:
    with pytest.raises(WarehouseError) as caught:
        await engine.run(raw("SELECT no_such_column FROM tbl_plan_cat"))
    assert caught.value.repairable
    assert "\n" not in caught.value.message


async def test_queries_run_side_by_side(engine: DuckDBEngine) -> None:
    results = await asyncio.gather(*(engine.run(raw(f"SELECT {i} AS i")) for i in range(40)))
    assert [item.result.rows[0][0] for item in results] == list(range(40))


async def test_ping_returns_the_fingerprint_of_the_seed(engine: DuckDBEngine) -> None:
    assert await engine.ping() == seed_fingerprint()


def test_a_missing_warehouse_says_how_to_make_one(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="seed_warehouses"):
        DuckDBEngine(tmp_path / "nothing.duckdb")


def test_values_of_both_engines_end_up_the_same() -> None:
    midnight = datetime(2026, 3, 1)
    rows = [
        (Decimal("12.00"), Decimal("0.125"), midnight, datetime(2026, 3, 1, 8, 5), date(2026, 3, 1), timedelta(days=1.5), True, "x"),
        (None, None, None, None, None, None, None, None),
    ]  # fmt: skip
    result = build_result(["i", "d", "month", "ts", "day", "gap", "flag", "text"], rows)
    kinds = [column.kind for column in result.columns]
    assert kinds == ["number", "number", "date", "timestamp", "date", "number", "boolean", "text"]
    assert result.rows[0] == [12, 0.125, "2026-03-01", "2026-03-01 08:05:00", "2026-03-01", 1.5, True, "x"]
    assert result.rows[1] == [None] * 8


@pytest.mark.parametrize(
    ("message", "sql", "shown"),
    [
        (
            "Conversion Error: Could not convert string 'Rosa Diaz' to INT32",
            "SELECT CAST(x AS INT) FROM t",
            "Conversion Error: Could not convert string … to INT32",
        ),
        (
            'invalid input syntax for type integer: "1984-02-11"',
            "SELECT CAST(x AS INT) FROM t",
            "invalid input syntax for type integer: …",
        ),
        (
            "Out of Range Error: Overflow in multiplication of INT32 (91823 * 40000)!",
            "SELECT x * 40000 FROM t",
            "Out of Range Error: Overflow in multiplication of INT32 (… * 40000)!",
        ),
        (
            'Binder Error: column "prio_cd" must appear in the GROUP BY clause',
            "SELECT prio_cd, COUNT(*) FROM t",
            'Binder Error: column "prio_cd" must appear in the GROUP BY clause',
        ),
    ],
)
def test_an_error_message_repeats_only_what_the_query_says(message: str, sql: str, shown: str) -> None:
    assert _without_data(message, sql) == shown


async def test_a_failed_conversion_does_not_show_the_value(desk: Callable[..., Desk]) -> None:
    """The oldest trick there is: cast a text to a number and read the text in the error."""
    maya = desk("maya.chen")
    name = (await maya.ask("SELECT acct_nm FROM tbl_org_acct_mstr WHERE is_del = 0 LIMIT 1")).rows[0][0]
    assert isinstance(name, str)
    with pytest.raises(WarehouseError) as caught:
        await maya.ask("SELECT SUM(CAST(acct_nm AS INTEGER)) FROM tbl_org_acct_mstr WHERE is_del = 0")
    names = {row[0] for row in (await maya.ask("SELECT acct_nm FROM tbl_org_acct_mstr")).rows}
    assert not [item for item in names if str(item) in caught.value.message]


async def test_the_same_query_gives_the_same_rows_in_the_same_order(desk: Callable[..., Desk]) -> None:
    sql = "SELECT ctry_cd, ind_cd, COUNT(*) AS n FROM tbl_org_acct_mstr WHERE is_del = 0 GROUP BY ctry_cd, ind_cd"
    results = [await desk("maya.chen").ask(sql) for _ in range(5)]
    assert len({result.digest for result in results}) == 1
    backwards = await desk("maya.chen").ask(f"{sql} ORDER BY ctry_cd DESC, ind_cd DESC")
    assert backwards.rows == results[0].rows[::-1]  # its own order is left alone
    assert backwards.fingerprint == results[0].fingerprint


def test_a_fingerprint_forgives_the_last_digits_and_nothing_else() -> None:
    first = build_result(["dept", "usd"], [("ICU", 0.1 + 0.2), ("ER", 5)])
    assert first.fingerprint == build_result(["dept", "usd"], [("ER", 5.0), ("ICU", 0.3)]).fingerprint
    assert first.fingerprint != build_result(["dept", "usd"], [("ER", 5.0), ("ICU", 0.3001)]).fingerprint
    assert first.fingerprint != build_result(["dept", "eur"], [("ER", 5.0), ("ICU", 0.3)]).fingerprint
