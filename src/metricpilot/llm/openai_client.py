"""OpenAI through Chat Completions.

* Structured output is a strict `json_schema`.
* The cache breakpoint is explicit. The automatic mode would also write the unique part of every prompt to the cache,
  and writing costs more than plain input.
* `service_tier` is always sent: left out, the project's own setting decides and may bill priority rates.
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


class OpenAIClient:
    provider = "openai"

    def __init__(
        self,
        catalog: ModelCatalog,
        *,
        api_key: str | None = None,
        timeout_s: float = 120.0,
        http_client: Any = None,
    ) -> None:
        try:
            import openai
        except ImportError as exc:
            raise ConfigError('LLM_PROVIDER=openai needs `pip install -e ".[openai]"`') from exc
        self._catalog = catalog
        try:
            # No retries in here: each one would be a billable request that the spend meter never sees.
            self._client = openai.AsyncOpenAI(
                api_key=api_key, max_retries=0, timeout=timeout_s, http_client=http_client
            )
        except openai.OpenAIError as exc:
            raise ConfigError("LLM_PROVIDER=openai needs OPENAI_API_KEY") from exc

    async def close(self) -> None:
        await self._client.close()

    async def model_ids(self) -> set[str]:
        try:
            return {model.id async for model in self._client.models.list()}
        except Exception as exc:
            raise_provider_error(self.provider, exc)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        entry = self._catalog.tier(self.provider, request.tier)
        system: dict[str, Any] = {"type": "text", "text": request.system}
        params: dict[str, Any] = {
            "model": entry.model,
            "messages": [
                {"role": "system", "content": [system]},
                {"role": "user", "content": request.prompt},
            ],
            "max_completion_tokens": min(request.max_output_tokens, entry.max_tokens),
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "sql_answer", "strict": True, "schema": request.json_schema},
            },
            "service_tier": "default",
        }
        if entry.prompt_cache:
            system["prompt_cache_breakpoint"] = {"mode": "explicit"}
            params["prompt_cache_options"] = {"mode": "explicit"}
        if entry.effort:
            params["reasoning_effort"] = entry.effort
        started = time.perf_counter()
        try:
            completion: Any = await self._client.chat.completions.create(**params)
        except Exception as exc:  # the SDK is optional, so its classes cannot be named here
            raise_provider_error(self.provider, exc)
        choice = completion.choices[0]
        usage = _usage(completion.usage)
        response = LLMResponse(
            text=choice.message.content or "",
            provider=self.provider,
            model=completion.model,
            tier=request.tier,
            usage=usage,
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
            # `completion.model` can carry a date; the price belongs to the name that was asked for.
            cost_usd=self._catalog.cost_usd(entry.model, usage),
            stop_reason=choice.finish_reason,
        )
        if choice.message.refusal or choice.finish_reason == "content_filter":
            raise ModelDeclinedError("The model declined the question.", response=response)
        if choice.finish_reason != "stop":
            raise UnusableAnswerError(
                f"The answer was cut short ({choice.finish_reason}).", response=response
            )
        return response


def _usage(source: Any) -> LLMUsage:
    """`prompt_tokens` is the whole prompt; reasoning is part of `completion_tokens`."""
    if source is None:
        return LLMUsage()
    details = source.prompt_tokens_details
    return LLMUsage(
        input_tokens=source.prompt_tokens,
        output_tokens=source.completion_tokens,
        cache_read_tokens=getattr(details, "cached_tokens", 0) or 0,
        cache_write_tokens=getattr(details, "cache_write_tokens", 0) or 0,
    )
