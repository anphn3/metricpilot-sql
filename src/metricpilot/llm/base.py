"""What every model client speaks, whoever provides the model."""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from metricpilot.core.errors import LLMProviderError

Tier = Literal["fast", "frontier"]
Task = Literal["plan_sql", "repair_sql"]


class LLMRequest(BaseModel):
    task: Task
    tier: Tier
    # Written by us and identical for every question, so providers can cache it. Anything that belongs to one
    # question, one person or one tenant goes into `prompt`.
    system: str
    prompt: str
    json_schema: dict[str, Any]
    max_output_tokens: int = Field(default=16_000, ge=16)  # thinking included; the catalog may lower it
    run_id: str = ""  # for the spend ledger; never sent


class LLMUsage(BaseModel):
    """Providers count differently; adapters translate to this."""

    input_tokens: int = Field(default=0, ge=0)  # the whole prompt, cached or not
    output_tokens: int = Field(default=0, ge=0)  # everything billed as output, thinking included
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)

    @property
    def uncached_input_tokens(self) -> int:
        return max(0, self.input_tokens - self.cache_read_tokens - self.cache_write_tokens)


class LLMResponse(BaseModel):
    text: str
    provider: str
    model: str
    tier: Tier
    usage: LLMUsage
    latency_ms: float
    cost_usd: float
    stop_reason: str
    fallback_used: bool = False  # the provider answered with another model than the one asked for
    simulated: bool = False  # an offline stand-in: latency and cost are assumptions


class UnusableAnswerError(LLMProviderError):
    """The provider answered, but not with something to use. It may bill for it, so the response comes along."""

    code = "llm_unusable_answer"

    def __init__(self, message: str, *, response: LLMResponse, retryable: bool = False) -> None:
        super().__init__(message, details={"model": response.model, "stop_reason": response.stop_reason})
        self.response = response
        self.retryable = retryable


class ModelDeclinedError(UnusableAnswerError):
    """A policy refusal. Asking again does not change it."""

    code = "llm_declined"


class LLMClient(Protocol):
    provider: str

    async def complete(self, request: LLMRequest) -> LLMResponse: ...

    async def close(self) -> None: ...


class LiveClient(LLMClient, Protocol):
    async def model_ids(self) -> set[str]:
        """What the account may use. Free, so it is also the way to find out whether a key works."""
        ...
