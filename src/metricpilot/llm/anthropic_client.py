"""Claude through the Messages API.

* Structured output (`output_config.format`) makes the answer match our JSON schema. If it cannot, the call ends with
  `schema_enforcement_failed`: billed, not usable, worth one more try.
* The system prompt ends in a cache breakpoint. The tables of a question come after it: they are read again only when
  a query needs a repair, which is too rare to pay for writing them to the cache.
* Frontier requests let Anthropic retry a policy refusal on another Claude model (`fallbacks`). Each attempt is
  priced at the model that made it.
* Credentials are the SDK's business: ANTHROPIC_API_KEY, or a sign-in made with `ant auth login`.
"""

from __future__ import annotations

import time
from typing import Any

from metricpilot.core.errors import ConfigError
from metricpilot.llm.base import (
    LLMRequest,
    LLMResponse,
    LLMUsage,
    ModelDeclinedError,
    UnusableAnswerError,
)
from metricpilot.llm.catalog import ModelCatalog
from metricpilot.llm.provider_errors import raise_provider_error

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# A refusal partway through an answer is billed. One before any output is billed only in these categories:
# https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback/pricing
_BILLED_BEFORE_OUTPUT = {"bio", "frontier_llm", "reasoning_extraction"}


class AnthropicClient:
    provider = "anthropic"

    def __init__(
        self,
        catalog: ModelCatalog,
        *,
        api_key: str | None = None,
        timeout_s: float = 120.0,
        http_client: Any = None,
    ) -> None:
        try:
            import anthropic
        except ImportError as exc:
            raise ConfigError('LLM_PROVIDER=anthropic needs `pip install -e ".[anthropic]"`') from exc
        self._catalog = catalog
        # No retries in here: each one would be a billable request that the spend meter never sees.
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key, max_retries=0, timeout=timeout_s, http_client=http_client
        )
        if not (self._client.api_key or self._client.auth_token or self._client.credentials):
            raise ConfigError("LLM_PROVIDER=anthropic needs `ant auth login` or ANTHROPIC_API_KEY")

    async def close(self) -> None:
        await self._client.close()

    async def model_ids(self) -> set[str]:
        try:
            return {model.id async for model in self._client.models.list()}
        except Exception as exc:
            raise_provider_error(self.provider, exc)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        entry = self._catalog.tier(self.provider, request.tier)
        text: dict[str, Any] = {"type": "text", "text": request.system}
        if entry.prompt_cache:
            text["cache_control"] = {"type": "ephemeral"}
        output: dict[str, Any] = {"format": {"type": "json_schema", "schema": request.json_schema}}
        if entry.effort:
            output["effort"] = entry.effort
        params: dict[str, Any] = {
            "model": entry.model,
            "max_tokens": min(request.max_output_tokens, entry.max_tokens),
            "system": [text],
            "messages": [{"role": "user", "content": request.prompt}],
            "output_config": output,
            "service_tier": "standard_only",
        }
        started = time.perf_counter()
        try:
            message: Any
            if entry.fallback_targets:
                message = await self._client.beta.messages.create(
                    **params, betas=[FALLBACK_BETA], fallbacks="default"
                )
            else:
                message = await self._client.messages.create(**params)
        except Exception as exc:  # the SDK is optional, so its classes cannot be named here
            raise_provider_error(self.provider, exc)
        attempts = getattr(message.usage, "iterations", None) or []
        response = LLMResponse(
            text="".join(block.text for block in message.content if block.type == "text"),
            provider=self.provider,
            model=message.model,
            tier=request.tier,
            usage=_usage(message.usage),
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
            cost_usd=self._cost_usd(message, entry.model),
            stop_reason=message.stop_reason or "",
            fallback_used=any(item.type == "fallback_message" for item in attempts),
        )
        match response.stop_reason:
            case "end_turn" | "stop_sequence":
                return response
            case "refusal":  # `stop_details` may be empty even then
                category = getattr(message.stop_details, "category", None) or "no category"
                raise ModelDeclinedError(f"The model declined the question ({category}).", response=response)
            case "schema_enforcement_failed":
                message_ = "The model could not produce an answer in the required form."
                raise UnusableAnswerError(message_, response=response, retryable=True)
            case other:
                raise UnusableAnswerError(f"The answer was cut short ({other}).", response=response)

    def _cost_usd(self, message: Any, asked_for: str) -> float:
        """`usage` describes the last attempt only; `usage.iterations` lists all of them, billed or not."""
        attempts = getattr(message.usage, "iterations", None) or [message.usage]
        categories = [
            getattr(getattr(block, "trigger", None), "category", None)
            for block in message.content
            if block.type == "fallback"
        ]
        if message.stop_reason == "refusal":
            categories.append(getattr(message.stop_details, "category", None))
        total = 0.0
        for index, attempt in enumerate(attempts):
            usage = _usage(attempt)
            refused = index < len(categories)
            if refused and usage.output_tokens == 0 and categories[index] not in _BILLED_BEFORE_OUTPUT:
                continue
            model = getattr(attempt, "model", None) or (message.model if len(attempts) == 1 else asked_for)
            total += self._catalog.cost_usd(model if model in self._catalog.pricing else asked_for, usage)
        return total


def _usage(source: Any) -> LLMUsage:
    """Claude reports cached tokens beside `input_tokens`, not inside. Thinking is part of `output_tokens`."""
    read = source.cache_read_input_tokens or 0
    written = source.cache_creation_input_tokens or 0
    return LLMUsage(
        input_tokens=source.input_tokens + read + written,
        output_tokens=source.output_tokens,
        cache_read_tokens=read,
        cache_write_tokens=written,
    )
