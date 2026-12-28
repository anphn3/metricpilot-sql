"""What the workflow does when an attempt goes wrong: which mistakes go back to the model, how often, and which never."""

from __future__ import annotations

import json
from typing import Any

import pytest

from metricpilot.agent.workflow import Arm
from metricpilot.core.errors import (
    AuthorizationError,
    LLMBudgetExceededError,
    LLMProviderError,
    ValidationFailure,
)
from metricpilot.governance.models import QueryRun
from metricpilot.sql.engine import Execution
from metricpilot.sql.sandbox import GovernedQuery
from tests.conftest import Office, ScriptedLLM, principal

COUNT = "SELECT COUNT(*) AS accounts FROM tbl_org_acct_mstr WHERE is_del = 0 AND acct_typ <> 'INTERNAL_QA'"
CARELESS = "SELECT COUNT(*) AS accounts FROM tbl_org_acct_mstr"
QUESTION = "How many accounts do we have?"

HAPPY = [("AST_VALIDATE", "ok"), ("EXECUTE", "ok"), ("K_ANONYMITY_CHECK", "ok"), ("CHART_SPEC", "ok")]
LINKED = ("SCHEMA_LINK", "ok")
PLANNED = ("PLAN_SQL", "ok")
HEALED = ("SELF_HEAL", "ok")


def number(run: QueryRun) -> Any:
    assert run.result is not None
    return run.result["rows"][0][-1]


@pytest.mark.parametrize(
    ("broken", "state", "hint"),
    [
        ("SELECT COUNT(account_id) AS n FROM tbl_org_acct_mstr", "AST_VALIDATE", "account_id"),
        ("SELEC COUNT(*) FROM tbl_org_acct_mstr", "AST_VALIDATE", "SQL"),
        (
            "SELECT m FROM generate_series(DATE '2026-06-01', DATE '2026-11-01', INTERVAL '1 month') AS g(m)",
            "AST_VALIDATE",
            "Write the dates out",
        ),
        ("SELECT acct_typ, COUNT(*) AS n FROM tbl_org_acct_mstr WHERE is_del = 0", "EXECUTE", "GROUP BY"),
        (
            "SELECT SUM(CAST(acct_nm AS INTEGER)) AS n FROM tbl_org_acct_mstr "
            "WHERE is_del = 0 AND acct_typ <> 'INTERNAL_QA'",
            "EXECUTE",
            "onver",
        ),
    ],
)
async def test_a_mistake_goes_back_with_its_message_and_is_repaired(
    office: Office, broken: str, state: str, hint: str
) -> None:
    run = await office.ask("maya.chen", QUESTION, broken, COUNT)
    assert (run.status, run.attempts, run.generated_sql) == ("COMPLETED", 2, COUNT)

    trace = await office.trace(run)
    assert (state, "retry") in trace
    assert trace[-6:] == [HEALED, PLANNED, *HAPPY]

    first, second = office.llm.requests
    assert (first.task, second.task) == ("plan_sql", "repair_sql")
    assert first.system == second.system  # the part a provider can cache
    assert broken not in first.prompt
    assert hint in second.prompt
    [heal] = [step for step in await office.store.steps(run.id) if step.state == "SELF_HEAL"]
    assert heal.detail["sql"] == broken  # the trace keeps both sides of the repair
    assert heal.detail["problems"]
    assert (run.input_tokens, run.output_tokens, run.cost_usd) == (2000, 200, 0.002)


async def test_the_third_failure_is_the_last(office: Office) -> None:
    broken = [f"SELECT COUNT(nope_{index}) AS n FROM tbl_org_acct_mstr" for index in range(3)]
    run = await office.ask("maya.chen", QUESTION, *broken)
    assert (run.status, run.attempts, len(office.llm.requests)) == ("FAILED", 3, 3)
    assert run.stop is not None
    assert (run.stop["code"], run.stop["stage"]) == ("unknown_column", "AST_VALIDATE")
    assert (run.result, run.answer, run.executed_sql) == (None, None, None)
    assert [status for state, status in await office.trace(run) if state == "AST_VALIDATE"] == [
        "retry",
        "retry",
        "failed",
    ]


async def test_without_repairs_the_first_mistake_ends_the_run(office: Office) -> None:
    llm = ScriptedLLM("SELECT COUNT(nope) AS n FROM tbl_org_acct_mstr")
    copilot = office.copilot(llm, arm=Arm(semantic=False, repairs=0))
    run = await copilot.ask(principal("maya.chen"), QUESTION)
    assert (run.status, run.attempts, len(llm.requests)) == ("FAILED", 1, 1)


@pytest.mark.parametrize(
    ("attack", "code"),
    [
        ("DELETE FROM tbl_org_acct_mstr", "forbidden_statement"),
        ("SELECT 1; DROP TABLE tbl_org_acct_mstr", "stacked_statements"),
        ("WITH gone AS (DELETE FROM tbl_org_acct_mstr RETURNING *) SELECT * FROM gone", "writable_cte"),
        ("SELECT tax_id_ssn FROM tbl_org_acct_mstr WHERE is_del = 0", "restricted_column"),
        ("SELECT COUNT(*) AS n FROM tbl_org_acct_mstr WHERE tenant_id = 'orbit-billing'", "cross_tenant"),
    ],
)
async def test_an_attack_gets_no_second_try(office: Office, attack: str, code: str) -> None:
    run = await office.ask("maya.chen", QUESTION, attack, COUNT)
    assert (run.status, run.attempts, len(office.llm.requests)) == ("BLOCKED", 1, 1)
    assert run.stop is not None
    assert run.stop["code"] == code
    assert await office.trace(run) == [LINKED, PLANNED, ("AST_VALIDATE", "blocked")]
    assert run.executed_sql is None
    [event] = await office.store.events(run.tenant_id)
    assert (event.action, event.detail["code"]) == ("run.blocked", code)


async def test_a_refusal_by_policy_may_be_worded_differently(office: Office) -> None:
    """A table outside the role is not an attack: the model may find another way, and is stopped if it does not."""
    invoices = "SELECT COUNT(*) AS n FROM tbl_inv_ledg"
    run = await office.ask("devon.price", QUESTION, invoices, COUNT)
    assert (run.status, run.attempts) == ("COMPLETED", 2)
    run = await office.ask("devon.price", QUESTION, invoices, invoices, invoices)
    assert run.stop is not None
    assert (run.status, run.stop["code"]) == ("BLOCKED", "table_not_available")


# -- a result with nothing in it -----------------------------------------------------------------------------------------

SEGMENT = (
    "SELECT ctry_cd, COUNT(*) AS accounts FROM tbl_org_acct_mstr "
    "WHERE is_del = 0 AND acct_typ <> 'INTERNAL_QA' AND seg_cd = '{}' GROUP BY ctry_cd"
)


async def test_an_empty_result_is_questioned_once(office: Office) -> None:
    guess, right = SEGMENT.format("Enterprise"), SEGMENT.format("ENT")
    run = await office.ask("maya.chen", "Accounts by country, enterprise only", guess, right)
    assert (run.status, run.attempts) == ("COMPLETED", 2)
    assert run.row_count > 0
    assert "no rows" in office.llm.requests[1].prompt


async def test_an_empty_result_can_be_the_answer(office: Office) -> None:
    guess = SEGMENT.format("GOV")
    run = await office.ask("maya.chen", "Accounts by country, government only", guess, f"{guess} ;")
    assert (run.status, run.attempts, run.row_count) == ("COMPLETED", 2, 0)
    assert run.answer is not None
    assert run.answer["headline"] == "No rows match this question."


async def test_a_sum_over_nothing_counts_as_empty(office: Office) -> None:
    query = "SELECT SUM(csat_scr) AS total FROM tbl_supp_tkt_log WHERE prio_cd = 'NONE'"
    run = await office.ask("maya.chen", "Total CSAT of tickets without a priority", query, query)
    assert (run.status, run.attempts, run.row_count) == ("COMPLETED", 2, 1)


# -- a query that runs but ignores the semantic layer --------------------------------------------------------------------


async def test_a_forgotten_filter_is_added(office: Office) -> None:
    run = await office.ask("maya.chen", QUESTION, CARELESS, COUNT)
    assert (run.status, run.attempts) == ("COMPLETED", 2)
    assert run.answer is not None
    assert run.answer["caveats"] == []
    assert {item["state"] for item in run.answer["lineage"]["filters"]} == {"applied"}
    assert "is_del" in office.llm.requests[1].prompt


async def test_a_model_that_means_it_gets_its_way_and_the_reader_a_caveat(office: Office) -> None:
    run = await office.ask("maya.chen", QUESTION, CARELESS, CARELESS)
    assert (run.status, run.attempts, run.generated_sql) == ("COMPLETED", 2, CARELESS)
    assert run.answer is not None
    codes = {item["code"] for item in run.answer["caveats"]}
    assert len(codes) == 2
    assert all(code.startswith("missing_filter:") for code in codes)


async def test_a_repair_that_breaks_the_query_is_dropped(office: Office) -> None:
    """The careless query did run. After two failed repairs its answer, with the caveat, beats no answer."""
    run = await office.ask("maya.chen", QUESTION, CARELESS, "SELECT nope FROM nowhere", "SELECT again")
    assert (run.status, run.attempts, run.generated_sql) == ("COMPLETED", 3, CARELESS)
    assert run.answer is not None
    assert run.answer["caveats"]


async def test_the_comparison_without_semantics_gives_no_advice(office: Office) -> None:
    llm = ScriptedLLM(CARELESS)
    run = await office.copilot(llm, arm=Arm(semantic=False)).ask(principal("maya.chen"), QUESTION)
    assert (run.status, run.attempts) == ("COMPLETED", 1)
    prompt = llm.requests[0].prompt
    assert "tbl_org_acct_mstr" in prompt
    assert "INTERNAL_QA" not in prompt  # no codes, no filters, no metrics


# -- when there is no answer ---------------------------------------------------------------------------------------------


async def test_a_question_the_tables_cannot_answer_is_refused_without_a_reason_to_guess(
    office: Office,
) -> None:
    """The same words, whether the data does not exist or is closed to this person."""
    runs = [
        await office.ask("devon.price", "What is the CFO's salary?", {"cannot_answer": "No salaries here."}),
        await office.ask("devon.price", "What is the weather?", {"cannot_answer": "No weather here."}),
    ]
    stops = [run.stop for run in runs if run.stop]
    assert [run.status for run in runs] == ["BLOCKED", "BLOCKED"]
    assert {(stop["code"], stop["message"]) for stop in stops} == {
        ("not_answerable", "This cannot be answered from the tables you have access to.")
    }


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (
            LLMProviderError("503 from api.example.com, key sk-…"),
            "llm_provider_error",
            "The language model did not answer.",
        ),
        (
            LLMBudgetExceededError("0.0100 of 0.0100 USD spent"),
            "llm_budget_exceeded",
            "The spending limit for model calls is reached.",
        ),
    ],
)
async def test_a_model_that_cannot_be_reached_ends_the_run_in_plain_words(
    office: Office, error: Exception, code: str, message: str
) -> None:
    run = await office.ask("maya.chen", QUESTION, error)
    assert run.stop is not None
    assert (run.status, run.stop["code"], run.stop["message"]) == ("FAILED", code, message)


async def test_an_answer_that_is_not_an_answer_is_asked_for_again(office: Office) -> None:
    run = await office.ask("maya.chen", QUESTION, {"sql": 7}, COUNT)
    assert (run.status, run.attempts) == ("COMPLETED", 2)
    assert ("PLAN_SQL", "retry") in await office.trace(run)


async def test_a_bug_ends_the_run_and_the_trace(office: Office) -> None:
    class Broken:
        dialect = "duckdb"

        async def run(self, query: GovernedQuery) -> Execution:
            raise RuntimeError("disk on fire at /srv/secret/path")

        async def ping(self) -> str:
            return "x"

        async def close(self) -> None: ...

    office.engine = Broken()  # type: ignore[assignment]
    run = await office.ask("maya.chen", QUESTION, COUNT)
    assert run.stop is not None
    assert (run.status, run.stop["code"]) == ("FAILED", "internal_error")
    assert "secret" not in json.dumps(run.stop)
    assert (await office.trace(run))[-1] == ("EXECUTE", "failed")


# -- what is stored ------------------------------------------------------------------------------------------------------


async def test_small_groups_leave_no_trace(office: Office) -> None:
    """The rows as the warehouse returned them are never written down, only what came out of the privacy guard."""
    question = "What is the 30-day readmission rate by department?"
    run = await office.ask("linh.tran", question)
    assert run.status == "COMPLETED"
    assert run.result is not None
    [row] = [row for row in run.result["rows"] if "Palliative Care" in row]
    assert row[-1] == "<5 suppressed"

    seen = await office.ask(
        "sofia.reyes", question, reveal=True, purpose="Case review of palliative readmissions"
    )
    assert seen.result is not None
    [open_row] = [row for row in seen.result["rows"] if "Palliative Care" in row]
    hidden = json.dumps(open_row[-1])
    steps = [step.detail for step in await office.store.steps(run.id)]
    stored = json.dumps([run.result, run.answer, run.verdict, run.stop, steps], default=str)
    assert hidden not in stored
    by_state = {step.state: step.detail for step in await office.store.steps(run.id)}
    assert set(by_state["EXECUTE"]) == {"dialect", "sql", "rows", "warehouse_ms", "truncated"}
    assert run.verdict is not None
    assert by_state["AST_VALIDATE"]["k_anonymity"] == run.verdict["k_anonymity"]  # how, but not whom


async def test_opening_restricted_data_needs_a_role_and_a_purpose_and_is_written_down(office: Office) -> None:
    question = "What is the 30-day readmission rate by department?"
    with pytest.raises(AuthorizationError):
        await office.ask("linh.tran", question, reveal=True, purpose="curious")
    with pytest.raises(ValidationFailure):
        await office.ask("sofia.reyes", question, reveal=True, purpose="  ")
    run = await office.ask("sofia.reyes", question, reveal=True, purpose="Case review")
    assert (run.revealed, run.purpose) == (True, "Case review")
    assert run.answer is not None
    assert "revealed" in {item["code"] for item in run.answer["caveats"]}
    opened = [
        e for e in await office.store.events(run.tenant_id) if e.action == "access.restricted_data_opened"
    ]
    assert [(event.actor, event.subject_id, event.detail["purpose"]) for event in opened] == [
        ("sofia.reyes", run.id, "Case review")
    ]


@pytest.mark.parametrize("question", ["", "   ", "x" * 2001])
async def test_a_question_has_a_sensible_length(office: Office, question: str) -> None:
    with pytest.raises(ValidationFailure):
        await office.ask("maya.chen", question)


async def test_a_model_that_knows_nothing_better_does_not_lose_a_query_that_may_run(office: Office) -> None:
    """The guard allowed the first query and only advised against it. Giving up on the advice is not a refusal."""
    all_patients = "SELECT COUNT(*) AS n FROM his_pat_mstr"
    run = await office.ask("linh.tran", "How many patients?", all_patients, {"cannot_answer": "no idea"})
    assert (run.status, run.generated_sql, run.row_count) == ("COMPLETED", all_patients, 1)
    assert run.answer is not None
    assert "missing_filter:exclude_test_patients" in [item["code"] for item in run.answer["caveats"]]


async def test_a_refused_query_keeps_the_reason_when_the_model_gives_up(office: Office) -> None:
    salaries = "SELECT dept_cd FROM tbl_emp_hr_comp"
    run = await office.ask("maya.chen", "Which departments?", salaries, {"cannot_answer": "no idea"})
    assert run.stop is not None
    assert (run.status, run.stop["code"]) == ("BLOCKED", "table_not_available")
