"""The two spend ceilings: nothing leaves unless its worst case fits, whatever happens around it."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from metricpilot.agent.prompt import ANSWER_SCHEMA
from metricpilot.core.errors import LLMBudgetExceededError, LLMProviderError
from metricpilot.llm.base import LLMRequest, LLMResponse, LLMUsage, UnusableAnswerError
from metricpilot.llm.budget import MAX_ATTEMPTS, MAX_WAIT_S, MeteredClient, SpendLedger
from metricpilot.llm.catalog import ModelCatalog
from metricpilot.settings import PROJECT_ROOT

CATALOG = ModelCatalog.load(PROJECT_ROOT / "configs" / "models.yaml")
MODEL = "claude-haiku-5-5"
COST = 0.0004
Behaviour = Callable[[], Awaitable[LLMResponse]]


def response(cost: float = COST) -> LLMResponse:
    return LLMResponse(
        text="{}", provider="anthropic", model=MODEL, tier="fast", latency_ms=1.0, cost_usd=cost, stop_reason="end_turn",
        usage=LLMUsage(input_tokens=1000, output_tokens=500),
    )  # fmt: skip


async def good() -> LLMResponse:
    return response()


class Provider:
    """Counts the requests that would have cost money."""

    provider = "anthropic"

    def __init__(self, *behaviours: Behaviour) -> None:
        self.behaviours = list(behaviours)
        self.sent = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.sent += 1
        return await (self.behaviours.pop(0) if self.behaviours else good)()

    async def close(self) -> None:
        return None


def failing(status: int | None, *, retryable: bool = False, retry_after_s: float | None = None) -> Behaviour:
    async def fail() -> LLMResponse:
        error = LLMProviderError("no", details={"status": status, "retry_after_s": retry_after_s})
        error.retryable = retryable
        raise error

    return fail


def request(prompt: str = "How many accounts?") -> LLMRequest:
    return LLMRequest(
        task="plan_sql",
        tier="fast",
        system="s" * 4000,
        prompt=prompt,
        json_schema=ANSWER_SCHEMA,
        run_id="run_1",
    )


@pytest.fixture
def ledger(tmp_path: Path) -> SpendLedger:
    return SpendLedger(tmp_path / "spend.jsonl")


@pytest.fixture
def waits() -> list[float]:
    return []


@pytest.fixture
def meter(ledger: SpendLedger, waits: list[float]) -> Callable[..., MeteredClient]:
    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    def build(provider: Provider, budget: float | None = None, total: float | None = None) -> MeteredClient:
        return MeteredClient(provider, CATALOG, ledger, budget_usd=budget, total_usd=total, sleep=sleep)

    return build


def lines(ledger: SpendLedger) -> list[dict[str, Any]]:
    return [json.loads(line) for line in ledger.path.read_text(encoding="utf-8").splitlines()]


# -- the ceilings --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ceiling", ["budget", "total"])
async def test_a_request_that_might_not_fit_is_never_sent(
    meter: Any, ledger: SpendLedger, ceiling: str
) -> None:
    worst = meter(Provider(), 1.0).worst_case_usd(request())
    provider = Provider()
    with pytest.raises(LLMBudgetExceededError) as caught:
        await meter(provider, **{ceiling: worst * 0.99}).complete(request())
    assert provider.sent == 0
    assert caught.value.details["worst_case_usd"] == pytest.approx(worst)
    assert ledger.committed_usd("anthropic") == 0

    assert (await meter(provider, **{ceiling: worst * 1.01}).complete(request())).cost_usd == COST
    assert provider.sent == 1


async def test_afterwards_only_the_price_counts(meter: Any, ledger: SpendLedger) -> None:
    client = meter(Provider(), budget=1.0, total=1.0)
    for _ in range(3):
        await client.complete(request())
    assert client.spent_usd == pytest.approx(3 * COST)
    assert ledger.committed_usd("anthropic") == pytest.approx(3 * COST)


async def test_the_worst_case_is_worse_than_the_dearest_real_bill(meter: Any) -> None:
    """The estimate counts a token for every two characters and the whole output budget."""
    asked = request("word " * 2000)
    characters = len(asked.system + asked.prompt + json.dumps(asked.json_schema))
    dearest = LLMUsage(
        input_tokens=characters // 3, cache_write_tokens=characters // 3, output_tokens=CATALOG.tier("anthropic", "fast").max_tokens
    )  # fmt: skip
    assert meter(Provider(), 1.0).worst_case_usd(asked) > CATALOG.cost_usd(MODEL, dearest)


async def test_the_total_survives_a_restart(meter: Any, ledger: SpendLedger) -> None:
    worst = meter(Provider(), 1.0).worst_case_usd(request())
    await meter(Provider(), total=worst + COST / 2).complete(request())
    provider = Provider()
    again = MeteredClient(
        provider, CATALOG, SpendLedger(ledger.path), budget_usd=None, total_usd=worst + COST / 2
    )
    with pytest.raises(LLMBudgetExceededError, match="total of the ledger"):
        await again.complete(request())
    assert provider.sent == 0


# -- many at once --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ceiling", ["budget", "total"])
async def test_requests_in_flight_never_add_up_to_more_than_a_ceiling(meter: Any, ceiling: str) -> None:
    most = running = 0

    async def slow() -> LLMResponse:
        nonlocal most, running
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        return response()

    provider = Provider(*[slow] * 8)
    worst = meter(provider, 1.0).worst_case_usd(request())
    client = meter(provider, **{ceiling: worst * 2.5})
    done = await asyncio.gather(*(client.complete(request()) for _ in range(8)))
    assert len(done) == 8  # the others waited for money to come back instead of failing
    assert most == 2


async def test_two_processes_share_one_total(meter: Any, ledger: SpendLedger, tmp_path: Path) -> None:
    """Each has its own ledger object on the same file, as two workers would."""
    worst = meter(Provider(), 1.0).worst_case_usd(request())
    sent, release = asyncio.Event(), asyncio.Event()

    async def held() -> LLMResponse:
        sent.set()
        await release.wait()
        return response()

    total = worst * 1.5
    first = asyncio.create_task(meter(Provider(held), total=total).complete(request()))
    await sent.wait()
    other = Provider()
    second = MeteredClient(other, CATALOG, SpendLedger(ledger.path), budget_usd=None, total_usd=total)
    with pytest.raises(LLMBudgetExceededError):
        await second.complete(request())  # the money is held by somebody it cannot wait for
    assert other.sent == 0
    release.set()
    await first
    await second.complete(request())
    assert other.sent == 1


# -- when nobody knows ---------------------------------------------------------------------------------------------------


async def test_an_http_error_costs_nothing(meter: Any, ledger: SpendLedger) -> None:
    client = meter(Provider(failing(400)), budget=1.0)
    with pytest.raises(LLMProviderError):
        await client.complete(request())
    assert ledger.committed_usd("anthropic") == 0
    assert lines(ledger)[-1]["outcome"] == "not_billed"


@pytest.mark.parametrize("status", [None, 200])
async def test_an_unknown_outcome_keeps_the_reservation(
    meter: Any, ledger: SpendLedger, status: int | None
) -> None:
    """A dropped connection, or a 200 nobody could read: the provider may have done the work and bill it."""
    client = meter(Provider(failing(status)), budget=1.0)
    with pytest.raises(LLMProviderError):
        await client.complete(request())
    assert ledger.committed_usd("anthropic") == pytest.approx(client.worst_case_usd(request()))
    assert [line["event"] for line in lines(ledger)] == ["reserved"]


async def test_a_cancelled_request_keeps_the_reservation_and_blocks_nobody(
    meter: Any, ledger: SpendLedger
) -> None:
    sent = asyncio.Event()

    async def never() -> LLMResponse:
        sent.set()
        await asyncio.Event().wait()
        raise AssertionError

    worst = meter(Provider(), 1.0).worst_case_usd(request())
    client = meter(Provider(never), budget=worst * 1.5)
    task = asyncio.create_task(client.complete(request()))
    await sent.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ledger.committed_usd("anthropic") == pytest.approx(worst)
    with pytest.raises(LLMBudgetExceededError):  # at once: nothing is in flight that could free the money
        await asyncio.wait_for(client.complete(request()), 1.0)


async def test_an_answer_nobody_can_use_is_still_paid_for(meter: Any, ledger: SpendLedger) -> None:
    async def cut_short() -> LLMResponse:
        raise UnusableAnswerError("cut short", response=response(0.003))

    client = meter(Provider(cut_short), budget=1.0)
    with pytest.raises(UnusableAnswerError):
        await client.complete(request())
    assert client.spent_usd == pytest.approx(0.003)
    assert lines(ledger)[-1]["outcome"] == "unusable"


# -- retries -------------------------------------------------------------------------------------------------------------


async def test_retries_are_counted_and_paid_one_by_one(
    meter: Any, ledger: SpendLedger, waits: list[float]
) -> None:
    provider = Provider(failing(529, retryable=True), failing(None, retryable=True), good)
    client = meter(provider, budget=1.0)
    assert (await client.complete(request())).cost_usd == COST
    assert provider.sent == 3
    assert waits == [2.0, 4.0]
    # The 529 was free, the dropped connection may not have been, the last one was billed.
    assert ledger.committed_usd("anthropic") == pytest.approx(client.worst_case_usd(request()) + COST)


async def test_retrying_ends(meter: Any) -> None:
    provider = Provider(*[failing(500, retryable=True)] * 10)
    with pytest.raises(LLMProviderError):
        await meter(provider, budget=1.0).complete(request())
    assert provider.sent == MAX_ATTEMPTS


async def test_the_provider_decides_how_long_to_wait_within_reason(meter: Any, waits: list[float]) -> None:
    provider = Provider(
        failing(429, retryable=True, retry_after_s=7.0), failing(429, retryable=True, retry_after_s=3600.0)
    )
    await meter(provider, budget=1.0).complete(request())
    assert waits == [7.0, MAX_WAIT_S]


# -- the file ------------------------------------------------------------------------------------------------------------


async def test_the_ledger_holds_no_prompt(meter: Any, ledger: SpendLedger) -> None:
    await meter(Provider(), budget=1.0).complete(request("How much does Priya earn?"))
    text = ledger.path.read_text(encoding="utf-8")
    assert "Priya" not in text
    assert "ssss" not in text
    [reserved, settled] = lines(ledger)
    assert (reserved["run_id"], settled["usd"], settled["output_tokens"]) == ("run_1", COST, 500)


async def test_a_line_cut_off_by_a_crash_is_waited_for(meter: Any, ledger: SpendLedger) -> None:
    await meter(Provider(), budget=1.0).complete(request())
    with ledger.path.open("ab") as handle:
        handle.write(b'{"event": "reserved", "usd": 9')
    assert SpendLedger(ledger.path).committed_usd("anthropic") == pytest.approx(COST)
