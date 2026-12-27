"""What the adapters put on the wire and what they make of the answers.

The real SDK clients run here, over a transport that never touches the network. So a renamed field or parameter in an
SDK release fails these tests, which a stubbed client would let pass.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import openai
import pytest

from metricpilot.agent.prompt import ANSWER_SCHEMA, SYSTEM_SEMANTIC
from metricpilot.core.errors import ConfigError, LLMError, LLMProviderError
from metricpilot.llm.anthropic_client import FALLBACK_BETA, AnthropicClient
from metricpilot.llm.base import (
    LLMClient,
    LLMRequest,
    LLMUsage,
    ModelDeclinedError,
    Tier,
    UnusableAnswerError,
)
from metricpilot.llm.budget import MeteredClient
from metricpilot.llm.catalog import ModelCatalog
from metricpilot.llm.factory import build_llm
from metricpilot.llm.gemini_client import GeminiClient
from metricpilot.llm.mock.client import MockLLM
from metricpilot.llm.openai_client import OpenAIClient
from metricpilot.settings import PROJECT_ROOT, Settings

CATALOG = ModelCatalog.load(PROJECT_ROOT / "configs" / "models.yaml")
PROVIDERS = ("anthropic", "openai", "gemini")
ANSWER = '{"approach": "a", "metrics": [], "sql": "SELECT 1", "cannot_answer": ""}'
KEY = "sk-test-0123456789abcdef"


class Wire:
    """Plays the provider: hands out the prepared answers and keeps every request."""

    def __init__(self, *answers: httpx2.Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def body(self) -> dict[str, Any]:
        found: dict[str, Any] = json.loads(self.requests[-1].content)
        return found


def client(provider: str, wire: Wire) -> LLMClient:
    transport = httpx2.MockTransport(wire)
    if provider == "anthropic":
        http = anthropic.DefaultAsyncHttpxClient(transport=transport)
        return AnthropicClient(CATALOG, api_key=KEY, http_client=http)
    if provider == "openai":
        return OpenAIClient(
            CATALOG, api_key=KEY, http_client=openai.DefaultAsyncHttpxClient(transport=transport)
        )
    return GeminiClient(CATALOG, api_key=KEY, http_client=httpx2.AsyncClient(transport=transport))


def request(tier: Tier = "fast", **changes: Any) -> LLMRequest:
    values = {
        "task": "plan_sql",
        "tier": tier,
        "system": "You write SQL.",
        "prompt": "How many accounts?",
        "json_schema": ANSWER_SCHEMA,
        "run_id": "run_secret_id",
    }
    return LLMRequest(**(values | changes))


# -- answers as the providers send them ----------------------------------------------------------------------------------


def claude(
    *,
    model: str = "claude-haiku-5-5",
    stop: str = "end_turn",
    details: Any = None,
    content: list[Any] | None = None,
    usage: dict[str, Any] | None = None,
) -> httpx2.Response:
    blocks = content if content is not None else [{"type": "text", "text": ANSWER}]
    counts = {"input_tokens": 400, "output_tokens": 150, "cache_read_input_tokens": 1600}
    return httpx2.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": blocks,
            "stop_reason": stop,
            "stop_sequence": None,
            "stop_details": details,
            "usage": usage or counts,
        },
    )


def gpt(*, finish: str = "stop", text: str | None = ANSWER, refusal: str | None = None) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": "gpt-6-luna-2026-09-01",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text, "refusal": refusal},
                    "finish_reason": finish,
                    "logprobs": None,
                }
            ],
            "usage": {
                "prompt_tokens": 2000,
                "completion_tokens": 150,
                "total_tokens": 2150,
                "prompt_tokens_details": {"cached_tokens": 1500, "cache_write_tokens": 100},
                "completion_tokens_details": {"reasoning_tokens": 60},
            },
        },
    )


def gemini(*, finish: str = "STOP", blocked: str = "") -> httpx2.Response:
    parts = [{"text": "Let me think.", "thought": True}, {"text": ANSWER}]
    body: dict[str, Any] = {
        "modelVersion": "gemini-3.8-flash",
        "usageMetadata": {
            "promptTokenCount": 2000,
            "candidatesTokenCount": 150,
            "thoughtsTokenCount": 60,
            "cachedContentTokenCount": 1500,
            "totalTokenCount": 2210,
        },
    }
    if blocked:
        body["promptFeedback"] = {"blockReason": blocked}
    else:
        body["candidates"] = [
            {"index": 0, "content": {"role": "model", "parts": parts}, "finishReason": finish}
        ]
    return httpx2.Response(200, json=body)


GOOD: dict[str, Callable[[], httpx2.Response]] = {"anthropic": claude, "openai": gpt, "gemini": gemini}


# -- requests ------------------------------------------------------------------------------------------------------------


async def test_claude_fast_tier_on_the_wire() -> None:
    wire = Wire(claude())
    await client("anthropic", wire).complete(request())
    assert wire.requests[0].url.path == "/v1/messages"
    assert "anthropic-beta" not in wire.requests[0].headers
    assert wire.body == {
        "model": "claude-haiku-5-5",
        "max_tokens": 8192,
        "system": [{"type": "text", "text": "You write SQL.", "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": "How many accounts?"}],
        "output_config": {"format": {"type": "json_schema", "schema": ANSWER_SCHEMA}, "effort": "low"},
        "service_tier": "standard_only",
    }


async def test_claude_frontier_tier_lets_anthropic_retry_a_refusal() -> None:
    wire = Wire(claude(model="claude-opus-5-6"))
    await client("anthropic", wire).complete(request("frontier"))
    assert FALLBACK_BETA in wire.requests[0].headers["anthropic-beta"]
    assert wire.body["fallbacks"] == "default"
    assert (wire.body["model"], wire.body["output_config"]["effort"]) == ("claude-opus-5-6", "medium")
    # All three are a 400 on this model.
    assert not {"thinking", "temperature", "top_p"} & set(wire.body)


async def test_openai_on_the_wire() -> None:
    wire = Wire(gpt())
    await client("openai", wire).complete(request())
    assert wire.requests[0].url.path == "/v1/chat/completions"
    system = {"type": "text", "text": "You write SQL.", "prompt_cache_breakpoint": {"mode": "explicit"}}
    assert wire.body == {
        "model": "gpt-6-luna",
        "messages": [
            {"role": "system", "content": [system]},
            {"role": "user", "content": "How many accounts?"},
        ],
        "max_completion_tokens": 8192,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "sql_answer", "strict": True, "schema": ANSWER_SCHEMA},
        },
        "service_tier": "default",
        "prompt_cache_options": {"mode": "explicit"},
        "reasoning_effort": "low",
    }


async def test_gemini_on_the_wire() -> None:
    wire = Wire(gemini())
    await client("gemini", wire).complete(request("frontier"))
    assert wire.requests[0].url.path.endswith("models/gemini-4-carbon:generateContent")
    config = wire.body["generationConfig"]
    assert wire.body["systemInstruction"]["parts"] == [{"text": "You write SQL."}]
    assert wire.body["contents"][0]["parts"] == [{"text": "How many accounts?"}]
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"] == ANSWER_SCHEMA
    assert config["maxOutputTokens"] == 16000
    assert list(config["thinkingConfig"].values()) == ["MEDIUM"]  # the SDK leaves this key in snake_case


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_one_call_is_one_request_and_names_nobody(provider: str) -> None:
    """Retries belong to the meter, which prices them. The run id is for our ledger only."""
    wire = Wire(
        httpx2.Response(503, json={"error": {"message": "overloaded", "code": 503, "status": "UNAVAILABLE"}})
    )
    with pytest.raises(LLMProviderError):
        await client(provider, wire).complete(request())
    assert len(wire.requests) == 1
    assert b"run_secret_id" not in wire.requests[0].content
    assert "run_secret_id" not in str(wire.requests[0].headers)


# -- answers -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "usage"),
    [
        ("anthropic", LLMUsage(input_tokens=2000, output_tokens=150, cache_read_tokens=1600)),
        (
            "openai",
            LLMUsage(input_tokens=2000, output_tokens=150, cache_read_tokens=1500, cache_write_tokens=100),
        ),
        ("gemini", LLMUsage(input_tokens=2000, output_tokens=210, cache_read_tokens=1500)),
    ],
)
async def test_usage_means_the_same_for_every_provider(provider: str, usage: LLMUsage) -> None:
    """Claude leaves cached tokens out of the input count, Gemini leaves thinking out of the output count."""
    response = await client(provider, Wire(GOOD[provider]())).complete(request())
    assert response.text == ANSWER
    assert response.usage == usage
    assert response.cost_usd == CATALOG.cost_usd(CATALOG.tier(provider, "fast").model, usage)  # type: ignore[arg-type]
    assert (response.provider, response.simulated, response.fallback_used) == (provider, False, False)


@pytest.mark.parametrize(
    ("category", "billed_twice"),
    [("reasoning_extraction", True), ("bio", True), ("cyber", False), (None, False)],
)
async def test_each_attempt_of_a_fallback_is_priced_at_its_own_model(
    category: str | None, billed_twice: bool
) -> None:
    attempts = [
        {"type": "message", "input_tokens": 2000, "output_tokens": 0},
        {"type": "fallback_message", "model": "claude-opus-5", "input_tokens": 2000, "output_tokens": 300},
    ]
    hop = {
        "type": "fallback",
        "from": {"model": "claude-opus-5-6"},
        "to": {"model": "claude-opus-5"},
        "trigger": {"type": "refusal", "category": category},
    }
    wire = Wire(
        claude(
            model="claude-opus-5",
            content=[hop, {"type": "text", "text": ANSWER}],
            usage={"input_tokens": 2000, "output_tokens": 300, "iterations": attempts},
        )
    )
    response = await client("anthropic", wire).complete(request("frontier"))
    assert (response.fallback_used, response.model, response.text) == (True, "claude-opus-5", ANSWER)
    second = CATALOG.cost_usd("claude-opus-5", LLMUsage(input_tokens=2000, output_tokens=300))
    first = CATALOG.cost_usd("claude-opus-5-6", LLMUsage(input_tokens=2000))
    assert response.cost_usd == pytest.approx(second + first if billed_twice else second)


@pytest.mark.parametrize("details", [None, {"type": "refusal", "category": "cyber"}])
async def test_a_refusal_before_any_output_is_final_and_free(details: Any) -> None:
    wire = Wire(
        claude(stop="refusal", details=details, content=[], usage={"input_tokens": 900, "output_tokens": 0})
    )
    with pytest.raises(ModelDeclinedError) as caught:
        await client("anthropic", wire).complete(request())
    assert (caught.value.retryable, caught.value.response.cost_usd) == (False, 0.0)


async def test_a_refusal_halfway_is_billed() -> None:
    wire = Wire(claude(stop="refusal", details={"type": "refusal", "category": "cyber"}))
    with pytest.raises(ModelDeclinedError) as caught:
        await client("anthropic", wire).complete(request())
    assert caught.value.response.cost_usd > 0


async def test_a_schema_failure_is_billed_and_worth_another_try() -> None:
    with pytest.raises(UnusableAnswerError) as caught:
        await client("anthropic", Wire(claude(stop="schema_enforcement_failed"))).complete(request())
    assert caught.value.retryable
    assert caught.value.response.cost_usd > 0


@pytest.mark.parametrize(
    ("provider", "answer", "declined"),
    [
        ("anthropic", claude(stop="max_tokens"), False),
        ("openai", gpt(finish="length"), False),
        ("openai", gpt(finish="content_filter"), True),
        ("openai", gpt(text=None, refusal="I can't help with that."), True),
        ("gemini", gemini(finish="MAX_TOKENS"), False),
        ("gemini", gemini(finish="SAFETY"), True),
        ("gemini", gemini(blocked="PROHIBITED_CONTENT"), True),
    ],
)
async def test_an_answer_that_cannot_be_used_is_never_passed_on(
    provider: str, answer: httpx2.Response, declined: bool
) -> None:
    with pytest.raises(UnusableAnswerError) as caught:
        await client(provider, Wire(answer)).complete(request())
    assert isinstance(caught.value, ModelDeclinedError) is declined
    assert not caught.value.retryable  # the same request would end the same way
    assert caught.value.response.usage.input_tokens == 2000


# -- errors --------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize(
    ("status", "retryable"), [(400, False), (401, False), (408, True), (429, True), (500, True)]
)
async def test_http_errors_are_told_apart_by_status(provider: str, status: int, retryable: bool) -> None:
    body = {"error": {"message": f"Incorrect API key provided: {KEY}", "code": status, "status": "X"}}
    wire = Wire(httpx2.Response(status, json=body, headers={"retry-after": "7"}))
    with pytest.raises(LLMProviderError) as caught:
        await client(provider, wire).complete(request())
    assert caught.value.retryable is retryable
    assert caught.value.details["status"] == status
    assert KEY not in str(caught.value)  # providers repeat the key they rejected, and errors end up in traces
    assert KEY[:14] not in repr(caught.value.details)


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
async def test_the_wait_a_provider_asks_for_is_kept(provider: str) -> None:
    wire = Wire(httpx2.Response(429, json={"error": {"message": "slow down"}}, headers={"retry-after": "7"}))
    with pytest.raises(LLMProviderError) as caught:
        await client(provider, wire).complete(request())
    assert caught.value.details["retry_after_s"] == 7.0


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_dropped_connection_has_no_status(provider: str) -> None:
    """The meter relies on it: without a status, nobody knows whether the request was billed."""
    with pytest.raises(LLMProviderError) as caught:
        await client(provider, Wire(httpx2.ConnectError("reset"))).complete(request())
    assert caught.value.details["status"] is None
    assert caught.value.retryable


# -- the switch ----------------------------------------------------------------------------------------------------------


@pytest.fixture
def no_credentials(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Neither keys in the environment nor a sign-in in the home directory of whoever runs the tests."""
    import os

    for name in list(os.environ):
        if name.startswith(("ANTHROPIC_", "OPENAI_", "GEMINI_", "GOOGLE_")):
            monkeypatch.delenv(name)
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path))


def settings(tmp_path: Path, provider: str, **more: Any) -> Settings:
    return Settings(_env_file=None, llm_provider=provider, llm_ledger_path=tmp_path / "spend.jsonl", **more)


@pytest.mark.parametrize(
    ("provider", "advice"),
    [("anthropic", "ant auth login"), ("openai", "OPENAI_API_KEY"), ("gemini", "GEMINI_API_KEY")],
)
@pytest.mark.usefixtures("no_credentials")
def test_missing_credentials_stop_the_start_and_say_what_to_do(
    tmp_path: Path, provider: str, advice: str
) -> None:
    with pytest.raises(ConfigError, match=advice):
        build_llm(settings(tmp_path, provider, llm_max_budget_usd=1.0), CATALOG)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_live_provider_needs_a_spend_ceiling(tmp_path: Path, provider: str) -> None:
    keys = {f"{provider}_api_key": KEY}
    with pytest.raises(ConfigError, match="LLM_MAX_BUDGET_USD"):
        build_llm(settings(tmp_path, provider, **keys), CATALOG)
    llm = build_llm(settings(tmp_path, provider, llm_max_total_usd=1.0, **keys), CATALOG)
    assert isinstance(llm, MeteredClient)
    assert llm.provider == provider


def test_one_variable_switches_the_provider(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LLM_MAX_BUDGET_USD", "0.5")
    monkeypatch.setenv("LLM_LEDGER_PATH", str(tmp_path / "spend.jsonl"))
    for provider in PROVIDERS:
        monkeypatch.setenv(f"{provider.upper()}_API_KEY", KEY)
        monkeypatch.setenv("LLM_PROVIDER", provider)
        assert build_llm(Settings(_env_file=None), CATALOG).provider == provider
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    assert isinstance(build_llm(Settings(_env_file=None), CATALOG), MockLLM)


# -- what we send --------------------------------------------------------------------------------------------------------


def test_the_answer_schema_is_one_every_provider_accepts() -> None:
    """Strict structured output: closed objects, every field required, no keywords beyond JSON Schema's basics."""
    allowed = {"type", "properties", "description", "items", "required", "additionalProperties"}

    def walk(node: dict[str, Any]) -> None:
        assert set(node) <= allowed
        if node["type"] == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
            for child in node["properties"].values():
                walk(child)
        elif node["type"] == "array":
            walk(node["items"])

    walk(ANSWER_SCHEMA)
    # Asking a Claude model for its reasoning is a refusal category, and a billed one.
    assert "reason" not in json.dumps(ANSWER_SCHEMA).lower()


def test_the_fixed_part_of_the_prompt_is_long_enough_to_be_cached() -> None:
    """OpenAI caches from 1,024 tokens on. English with SQL has about four characters to a token."""
    assert len(SYSTEM_SEMANTIC) / 4 > 1024


def test_error_types_share_one_family() -> None:
    assert issubclass(UnusableAnswerError, LLMError)
