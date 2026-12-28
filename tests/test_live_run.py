"""A run that costs money, rehearsed against a provider that bills nothing: what stops it, and what survives."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import httpx2
import pytest

from evals import run_eval
from evals.live import (
    MAX_MISSED,
    Journal,
    OutOfBudget,
    Unanswered,
    check_models,
    side_by_side,
    with_output_limit,
)
from evals.report import markdown
from evals.run_eval import ARMS, JOURNAL, evaluate, load_cases, sample
from metricpilot.core.errors import ConfigError, LLMProviderError
from metricpilot.llm.base import LLMRequest, LLMResponse, LLMUsage
from metricpilot.llm.budget import MeteredClient, SpendLedger
from metricpilot.settings import Settings
from tests.conftest import WAREHOUSE, model_catalog
from tests.test_llm_contracts import CATALOG, KEY, PROVIDERS, Wire, client

CASES = [{"id": f"q{number}"} for number in range(12)]
ARM_NAMES = ["first", "second", "third"]


def refused(*, retryable: bool = False) -> LLMProviderError:
    error = LLMProviderError("anthropic: HTTP 401", details={"status": 401})
    error.retryable = retryable
    return error


class Judge:
    """Answers `affordable` times, then raises."""

    def __init__(self, affordable: int = 1000, then: Exception | None = None) -> None:
        self.left, self.then = affordable, then
        self.asked: list[tuple[str, str]] = []

    async def __call__(self, arm: str, case: dict[str, Any]) -> dict[str, Any]:
        if self.left == 0 and self.then:
            raise self.then
        self.left -= 1
        self.asked.append((arm, case["id"]))
        return {"id": case["id"], "outcome": "right"}


# -- the free check ------------------------------------------------------------------------------------------------------


def listing(provider: str, *names: str) -> httpx2.Response:
    if provider == "gemini":
        return httpx2.Response(200, json={"models": [{"name": f"models/{name}"} for name in names]})
    rows = [
        {"id": name, "type": "model", "object": "model", "display_name": name, "created": 1, "owned_by": "x",
         "created_at": "2026-01-01T00:00:00Z"} for name in names
    ]  # fmt: skip
    return httpx2.Response(200, json={"object": "list", "data": rows, "has_more": False})


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_models_are_looked_up_without_a_billable_request(provider: str) -> None:
    names = [model.model for model in CATALOG.providers[provider].values()]
    wire = Wire(listing(provider, *names, "another"), listing(provider, names[0]))
    live: Any = client(provider, wire)
    assert await check_models(live, CATALOG) == names
    with pytest.raises(ConfigError, match=names[1]):
        await check_models(live, CATALOG)
    assert {request.method for request in wire.requests} == {"GET"}
    assert all(request.url.path.endswith("/models") for request in wire.requests)


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_rejected_key_is_found_out_for_free_and_not_repeated(provider: str) -> None:
    body = {"error": {"message": f"Incorrect API key provided: {KEY}", "code": 401, "status": "X"}}
    live: Any = client(provider, Wire(httpx2.Response(401, json=body)))
    with pytest.raises(LLMProviderError) as caught:
        await check_models(live, CATALOG)
    assert caught.value.details["status"] == 401
    assert KEY not in str(caught.value)


# -- the ceiling ---------------------------------------------------------------------------------------------------------


def test_a_small_ceiling_leaves_room_only_with_a_small_output_limit() -> None:
    """Of one dollar, an Opus call with its usual limit would block more than seventy cents."""

    def worst(limit: int | None) -> float:
        catalog = with_output_limit(CATALOG, limit)
        tokens = catalog.tier("anthropic", "frontier").max_tokens
        return catalog.worst_case_usd("anthropic", "frontier", input_tokens=6000, output_tokens=tokens)

    assert worst(None) > 0.7
    assert worst(4096) < 0.26
    assert CATALOG.tier("anthropic", "frontier").max_tokens == 16000  # the service keeps its own
    assert with_output_limit(CATALOG, 50_000).tier("anthropic", "fast").max_tokens == 8192  # never raised


async def test_a_run_that_reaches_the_ceiling_compares_only_complete_questions(tmp_path: Path) -> None:
    journal = Journal(tmp_path / JOURNAL, {})
    judge = Judge(10, OutOfBudget())
    finished, coverage = await side_by_side(CASES, ARM_NAMES, judge, journal, 1)
    assert (len(finished), coverage["finished"], coverage["planned"]) == (3, 3, 12)
    assert "spending limit" in coverage["stopped"]
    assert [case for case in CASES if case in finished] == finished  # in the order of the benchmark
    assert finished != CASES[:3]  # but not just its beginning


async def test_what_was_paid_for_is_not_asked_again(tmp_path: Path) -> None:
    path = tmp_path / JOURNAL
    await side_by_side(CASES, ARM_NAMES, Judge(10, OutOfBudget()), Journal(path, {"code": "a"}), 1)
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"arm": "first", "ca')  # the process died while it wrote
    again = Judge()
    finished, coverage = await side_by_side(CASES, ARM_NAMES, again, Journal(path, {"code": "a"}), 3)
    assert (len(finished), coverage["stopped"], len(again.asked)) == (12, "", 26)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()[1:]]
    assert set(Counter((line["arm"], line["case"]["id"]) for line in lines).values()) == {1}
    assert len(lines) == 36


def test_answers_of_other_code_are_not_mixed_in(tmp_path: Path) -> None:
    Journal(tmp_path / JOURNAL, {"code": "a"}).add("first", {"id": "q1"})
    with pytest.raises(ConfigError, match="--out"):
        Journal(tmp_path / JOURNAL, {"code": "b"})
    assert Journal(tmp_path / JOURNAL, {"code": "a"}).done == {("first", "q1"): {"id": "q1"}}


# -- a provider that does not answer -------------------------------------------------------------------------------------


async def test_a_refused_request_ends_the_run(tmp_path: Path) -> None:
    judge = Judge(4, Unanswered(refused()))
    finished, coverage = await side_by_side(CASES, ARM_NAMES, judge, Journal(tmp_path / JOURNAL, {}), 1)
    assert (len(finished), len(judge.asked), len(coverage["missed"])) == (1, 4, 1)
    assert "401" in coverage["stopped"]


async def test_an_outage_is_no_wrong_answer_and_ends_the_run_when_it_lasts(tmp_path: Path) -> None:
    judge = Judge(3, Unanswered(refused(retryable=True)))
    finished, coverage = await side_by_side(CASES, ARM_NAMES, judge, Journal(tmp_path / JOURNAL, {}), 1)
    assert (len(finished), len(coverage["missed"])) == (1, MAX_MISSED)
    with pytest.raises(ConfigError, match="No question was finished"):
        await side_by_side(CASES, ARM_NAMES, Judge(0, OutOfBudget()), Journal(tmp_path / "b", {}), 1)


# -- the whole run -------------------------------------------------------------------------------------------------------


class Provider:
    """Claude for as long as it lasts, then HTTP 400, as for an account that has run out of credit."""

    provider = "anthropic"

    def __init__(self, answers: int) -> None:
        self.left = answers

    async def model_ids(self) -> set[str]:
        return {model.model for model in CATALOG.providers["anthropic"].values()}

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if self.left == 0:
            error = LLMProviderError("anthropic: credit balance is too low", details={"status": 400})
            error.retryable = False
            raise error
        self.left -= 1
        return LLMResponse(
            text='{"approach": "", "metrics": [], "sql": "SELECT 1 AS one", "cannot_answer": ""}',
            provider="anthropic", model="claude-haiku-5-5", tier=request.tier, latency_ms=5.0, cost_usd=0.0001,
            stop_reason="end_turn", usage=LLMUsage(input_tokens=1000, output_tokens=100, cache_read_tokens=600),
        )  # fmt: skip

    async def close(self) -> None:
        return None


async def test_a_run_without_credit_reports_what_it_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = SpendLedger(tmp_path / "spend.jsonl")

    def build(_: Settings, catalog: Any) -> MeteredClient:
        return MeteredClient(Provider(40), catalog, ledger, budget_usd=None, total_usd=1.0)

    monkeypatch.setattr(run_eval, "build_llm", build)
    settings = Settings(
        _env_file=None, metricpilot_env="test", llm_provider="anthropic", warehouse_duckdb_path=WAREHOUSE
    )
    report = await evaluate(
        settings, sample(load_cases(), 16), list(ARMS), redteam=False, concurrency=2,
        max_output_tokens=4096, journal_path=tmp_path / JOURNAL,
    )  # fmt: skip
    finished = report["coverage"]["finished"]
    assert 0 < finished < 16
    assert "credit balance" in report["coverage"]["stopped"]
    assert len(report["questions"]) == finished
    calls = [call for arm in report["arms"].values() for case in arm["cases"] for call in case["calls"]]
    assert {call["model"] for call in calls} == {"claude-haiku-5-5"}
    assert report["spend"]["billed_usd"] == pytest.approx(0.004)
    assert report["spend"]["ledger_usd"] == pytest.approx(0.004)
    assert model_catalog().tier("anthropic", "frontier").max_tokens == 16000
    text = markdown(report | {"gates": []})
    assert f"{finished} of 16 questions went through every arm" in text
    assert "The run is not complete" in text
    assert "not a language model" not in text
