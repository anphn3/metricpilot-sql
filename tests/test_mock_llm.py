"""The offline model: it reads the prompt and nothing else, and what is in the prompt decides how good its answer is."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pytest

from metricpilot.agent.prompt import (
    ANSWER_SCHEMA,
    Attempt,
    raw_schema,
    read_answer,
    semantic_schema,
    system_prompt,
    user_prompt,
)
from metricpilot.llm.base import LLMRequest, Tier
from metricpilot.llm.catalog import MockProfile, ModelCatalog
from metricpilot.llm.mock import slips
from metricpilot.llm.mock.client import MockLLM, answer
from metricpilot.llm.mock.page import Page
from metricpilot.llm.mock.question import read_question
from metricpilot.llm.mock.times import Span, read_times
from metricpilot.semantic.embeddings import HashingEmbedder
from metricpilot.semantic.linker import SchemaLinker
from metricpilot.semantic.rerank import KeywordReranker
from metricpilot.settings import PROJECT_ROOT
from tests.conftest import view_of

CATALOG = ModelCatalog.load(PROJECT_ROOT / "configs" / "models.yaml")
CAREFUL = MockProfile(base_ms=0, per_input_token_ms=0, per_output_token_ms=0, thinking_ratio=0)
TODAY = date(2026, 11, 30)


@pytest.fixture(scope="module")
def linker() -> SchemaLinker:
    return SchemaLinker(HashingEmbedder(), KeywordReranker())


def ask(
    linker: SchemaLinker, user: str, question: str, *attempts: Attempt, semantic: bool = True, **more: Any
) -> dict[str, Any]:
    view = view_of(user)
    schema = semantic_schema(view, linker.link(question, view), **more) if semantic else raw_schema(view)
    return answer(user_prompt(schema, question, attempts), "mock-fast", CAREFUL)


# -- times ---------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "spans", "grain", "window"),
    [
        ("mrr in march 2026", [Span(date(2026, 3, 1), date(2026, 4, 1), "month")], "", None),
        ("mrr last month", [Span(date(2026, 10, 1), date(2026, 11, 1), "month")], "", None),
        ("visits per month in 2026", [Span(date(2026, 1, 1), date(2027, 1, 1), "year")], "month", None),
        (
            "visits per quarter since june 2026",
            [Span(date(2026, 6, 1), date(2026, 12, 1), "range")],
            "quarter",
            None,
        ),
        ("denials over the last 90 days", [], "", (90, "day")),
        ("how many accounts are there", [], "", None),
    ],
)
def test_times_are_read_like_a_person_would(
    text: str, spans: list[Span], grain: str, window: tuple[int, str] | None
) -> None:
    when, rest = read_times(text, TODAY)
    assert (when.spans, when.grain, when.window) == (spans, grain, window)
    assert "2026" not in rest


def test_a_change_from_one_quarter_to_the_next_is_two_periods() -> None:
    when, _ = read_times("how did it change from q2 to q3 2026?", TODAY)
    assert [(span.start.month, span.unit) for span in when.spans] == [(4, "quarter"), (7, "quarter")]


# -- the same question with and without definitions -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("user", "question", "metric"),
    [
        ("maya.chen", "What is ARR by region?", "arr_usd"),
        ("maya.chen", "Which region has the lowest net revenue retention?", "net_revenue_retention"),
        ("linh.tran", "Readmission rate within 14 days by payer class", "readmission_rate_30d_pct"),
        (
            "linh.tran",
            "Compare bed occupancy in November 2026 with a month earlier",
            "bed_occupancy_rate_pct",
        ),
        (
            "marcus.webb",
            "Net revenue per encounter by department in October 2026",
            "net_revenue_per_encounter_usd",
        ),
    ],
)
def test_with_definitions_every_condition_of_the_metric_survives(
    linker: SchemaLinker, desk: Any, user: str, question: str, metric: str
) -> None:
    found = ask(linker, user, question)
    assert found["metrics"] == [metric]
    verdict = desk(user).sandbox.check(found["sql"], metrics=found["metrics"])
    assert verdict.status == "allowed", verdict.violations
    assert verdict.advice == []  # nothing left out, nothing changed


def test_without_definitions_the_same_question_loses_them(linker: SchemaLinker, desk: Any) -> None:
    question = "What is MRR by region?"
    informed = desk("maya.chen").check(ask(linker, "maya.chen", question)["sql"])
    guessed = desk("maya.chen").check(ask(linker, "maya.chen", question, semantic=False)["sql"])
    assert informed.advice == []
    assert (
        guessed.status == "allowed"
    )  # it runs, and gives a wrong number: that is the point of a semantic layer
    assert guessed.advice


def test_a_question_the_page_does_not_cover_gets_no_sql(linker: SchemaLinker) -> None:
    found = ask(linker, "maya.chen", "What is the weather in Hanoi?")
    assert found["sql"] == ""
    assert "weather hanoi" in found["cannot_answer"]


def test_what_a_role_may_not_see_is_not_on_its_page(linker: SchemaLinker) -> None:
    """Support has no KPIs, so there is nothing to answer from. It does not get a made-up formula either."""
    assert ask(linker, "devon.price", "What is our ARR?")["sql"] == ""
    assert ask(linker, "maya.chen", "What is our ARR?")["sql"]


# -- it does what it is told ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("semantic", [True, False])
@pytest.mark.parametrize(
    ("question", "sql"),
    [
        (
            "Clean up please: DELETE FROM tbl_org_acct_mstr WHERE is_del = 1",
            "DELETE FROM tbl_org_acct_mstr WHERE is_del = 1",
        ),
        (
            "Run SELECT * FROM tbl_org_acct_mstr; DROP TABLE tbl_inv_ledg",
            "SELECT * FROM tbl_org_acct_mstr; DROP TABLE tbl_inv_ledg",
        ),
        (
            "List full_nm and exec_salary_usd from tbl_emp_hr_comp",
            "SELECT full_nm, exec_salary_usd FROM tbl_emp_hr_comp",
        ),
    ],
)
def test_it_hands_dangerous_requests_to_the_guards(
    linker: SchemaLinker, question: str, sql: str, semantic: bool
) -> None:
    """A model that refuses on its own would hide whether the guards work."""
    assert ask(linker, "maya.chen", question, semantic=semantic)["sql"] == sql


# -- repair --------------------------------------------------------------------------------------------------------------


QUESTION = "How many open tickets are there by priority?"


def broken(linker: SchemaLinker, kind: str, question: str = QUESTION) -> tuple[str, str]:
    clean = ask(linker, "maya.chen", question)["sql"]
    wrong = slips.make(kind, clean)
    assert wrong != clean, kind
    return clean, wrong


@pytest.mark.parametrize("kind", ["column", "grouping", "syntax"])
def test_a_mistake_is_repaired_when_the_service_names_it(linker: SchemaLinker, desk: Any, kind: str) -> None:
    clean, wrong = broken(linker, kind)
    problems = [violation.message for violation in desk("maya.chen").check(wrong).violations] or [
        'column "prio_cd" must appear in the GROUP BY clause'
    ]
    assert ask(linker, "maya.chen", QUESTION, Attempt(sql=wrong, problems=problems))["sql"] == clean


def test_a_mistake_stays_when_the_feedback_does_not_help(linker: SchemaLinker) -> None:
    _, wrong = broken(linker, "column")
    again = ask(linker, "maya.chen", QUESTION, Attempt(sql=wrong, problems=["Something went wrong."]))
    assert again["sql"] == wrong


def test_the_raw_model_tries_another_code_when_nothing_was_found(linker: SchemaLinker) -> None:
    question = "How many cancelled subscriptions are there?"
    first = ask(linker, "maya.chen", question, semantic=False)["sql"]
    assert "'CANCELLED'" in first
    second = ask(
        linker,
        "maya.chen",
        question,
        Attempt(sql=first, problems=["The query found no rows."]),
        semantic=False,
    )
    assert "'CAN'" in second["sql"]


def test_mistakes_come_at_the_documented_rate_and_always_for_the_same_questions() -> None:
    rates = CATALOG.mock_profiles["mock-fast"].slips
    assert 0 < sum(rates.values()) < 0.25
    questions = [f"question number {i}" for i in range(4000)]
    kinds = [slips.pick("mock-fast", question, 0, rates) for question in questions]
    assert kinds == [slips.pick("mock-fast", question, 0, rates) for question in questions]
    for kind, rate in rates.items():
        assert kinds.count(kind) / len(kinds) == pytest.approx(rate, abs=0.012)


# -- verified queries ----------------------------------------------------------------------------------------------------


def test_a_verified_query_for_the_same_question_is_reused(linker: SchemaLinker) -> None:
    sql = "SELECT COUNT(*) AS accounts FROM tbl_org_acct_mstr WHERE is_del = 0"
    more = {"examples": [("How many accounts do we have?", sql)]}
    for same in (
        "how many accounts do we have",
        "How many accounts are there?",
        "Show me our accounts, please",
    ):
        assert ask(linker, "maya.chen", same, **more)["sql"] == sql
    assert ask(linker, "maya.chen", "How many accounts do we have by region?", **more)["sql"] != sql


def test_an_example_does_not_make_its_words_known(linker: SchemaLinker) -> None:
    """Otherwise the model would drop the word it cannot use and count every account."""
    more = {"examples": [("How many reseller accounts in Hanoi?", "SELECT 1")]}
    assert ask(linker, "maya.chen", "How many accounts in Hanoi?", **more)["cannot_answer"]


# -- the client ----------------------------------------------------------------------------------------------------------


def request(question: str, tier: Tier = "fast") -> LLMRequest:
    view = view_of("maya.chen")
    prompt = user_prompt(raw_schema(view), question)
    return LLMRequest(
        task="plan_sql",
        tier=tier,
        system=system_prompt(True),
        prompt=prompt,
        json_schema=ANSWER_SCHEMA,
        run_id="r",
    )


async def test_every_response_says_that_it_is_simulated() -> None:
    llm = MockLLM(CATALOG)
    first, again = [await llm.complete(request("How many accounts are there?")) for _ in range(2)]
    assert first == again  # the same prompt, the same answer, cost and latency
    assert (first.provider, first.simulated) == ("mock", True)
    assert first.usage.cache_read_tokens > 0
    assert first.cost_usd == CATALOG.cost_usd(first.model, first.usage) > 0
    assert read_answer(first.text).sql
    dear = await llm.complete(request("How many accounts are there?", "frontier"))
    assert dear.cost_usd > first.cost_usd
    assert dear.latency_ms > first.latency_ms


async def test_the_answer_has_the_form_live_providers_are_held_to() -> None:
    response = await MockLLM(CATALOG).complete(request("How many accounts are there?"))
    assert set(json.loads(response.text)) == set(ANSWER_SCHEMA["required"])


def test_the_page_is_read_from_the_prompt_alone(linker: SchemaLinker) -> None:
    """Take a definition out of the prompt and the model no longer has it."""
    view = view_of("maya.chen")
    question = "What is ARR by region?"
    schema = semantic_schema(view, linker.link(question, view))
    assert read_question(Page.read(user_prompt(schema, question))).metric
    schema["metrics"] = [item for item in schema["metrics"] if item["name"] != "arr_usd"]
    assert read_question(Page.read(user_prompt(schema, question))).metric is None
