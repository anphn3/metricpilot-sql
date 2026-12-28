"""Gemini through the google-genai SDK.

* Structured output is `response_json_schema`.
* Caching is implicit: nothing to request, reads show up in the usage.
* Thinking is reported beside the answer and billed as output, so both are added up.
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

_POLICY = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "MODEL_ARMOR"}


class GeminiClient:
    provider = "gemini"

    def __init__(
        self,
        catalog: ModelCatalog,
        *,
        api_key: str | None = None,
        timeout_s: float = 120.0,
        http_client: Any = None,
    ) -> None:
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise ConfigError('LLM_PROVIDER=gemini needs `pip install -e ".[gemini]"`') from exc
        self._catalog = catalog
        self._config = types.GenerateContentConfig
        options = types.HttpOptions(
            timeout=int(timeout_s * 1000),
            # One attempt: a retry would be a billable request that the spend meter never sees.
            retry_options=types.HttpRetryOptions(attempts=1),
            httpx_async_client=http_client,
        )
        try:
            self._client = genai.Client(api_key=api_key, http_options=options)
        except ValueError as exc:
            raise ConfigError("LLM_PROVIDER=gemini needs GEMINI_API_KEY") from exc

    async def close(self) -> None:
        await self._client.aio.aclose()

    async def model_ids(self) -> set[str]:
        try:
            found = await self._client.aio.models.list()
            return {(model.name or "").removeprefix("models/") async for model in found}
        except Exception as exc:
            raise_provider_error(self.provider, exc)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        entry = self._catalog.tier(self.provider, request.tier)
        config: dict[str, Any] = {
            "system_instruction": request.system,
            "max_output_tokens": min(request.max_output_tokens, entry.max_tokens),
            "response_mime_type": "application/json",
            "response_json_schema": request.json_schema,
        }
        if entry.effort:
            config["thinking_config"] = {"thinking_level": entry.effort.upper()}
        params: dict[str, Any] = {
            "model": entry.model,
            "contents": request.prompt,
            "config": self._config(**config),
        }
        started = time.perf_counter()
        try:
            answer: Any = await self._client.aio.models.generate_content(**params)
        except Exception as exc:  # the SDK is optional, so its classes cannot be named here
            raise_provider_error(self.provider, exc)
        candidate = answer.candidates[0] if answer.candidates else None
        blocked = _name(answer.prompt_feedback.block_reason) if answer.prompt_feedback else ""
        reason = blocked or (_name(candidate.finish_reason) if candidate else "") or "EMPTY"
        parts = (candidate.content.parts or []) if candidate and candidate.content else []
        usage = _usage(answer.usage_metadata)
        response = LLMResponse(
            text="".join(part.text or "" for part in parts if not part.thought),
            provider=self.provider,
            model=answer.model_version or entry.model,
            tier=request.tier,
            usage=usage,
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
            cost_usd=self._catalog.cost_usd(entry.model, usage),
            stop_reason=reason.lower(),
        )
        if blocked or reason in _POLICY:
            raise ModelDeclinedError(f"The model declined the question ({reason}).", response=response)
        if reason != "STOP":
            raise UnusableAnswerError(f"The answer was cut short ({reason}).", response=response)
        return response


def _usage(source: Any) -> LLMUsage:
    if source is None:
        return LLMUsage()
    return LLMUsage(
        input_tokens=source.prompt_token_count or 0,
        output_tokens=(source.candidates_token_count or 0) + (source.thoughts_token_count or 0),
        cache_read_tokens=source.cached_content_token_count or 0,
    )


def _name(value: Any) -> str:
    return str(getattr(value, "value", value) or "").upper()
