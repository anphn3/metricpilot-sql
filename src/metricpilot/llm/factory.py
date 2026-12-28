"""LLM_PROVIDER=mock|openai|anthropic|gemini. A live provider only starts under a spend ceiling."""

from __future__ import annotations

from pydantic import SecretStr

from metricpilot.core.errors import ConfigError
from metricpilot.llm.anthropic_client import AnthropicClient
from metricpilot.llm.base import LiveClient, LLMClient
from metricpilot.llm.budget import MeteredClient, SpendLedger
from metricpilot.llm.catalog import ModelCatalog
from metricpilot.llm.gemini_client import GeminiClient
from metricpilot.llm.mock.client import MockLLM
from metricpilot.llm.openai_client import OpenAIClient
from metricpilot.settings import Settings


def build_llm(settings: Settings, catalog: ModelCatalog) -> LLMClient:
    if settings.llm_provider == "mock":
        return MockLLM(catalog, latency_scale=settings.mock_llm_latency_scale)
    if settings.llm_max_budget_usd is None and settings.llm_max_total_usd is None:
        raise ConfigError(
            f"LLM_PROVIDER={settings.llm_provider} costs money: set LLM_MAX_BUDGET_USD, LLM_MAX_TOTAL_USD or both"
        )
    live: LiveClient
    if settings.llm_provider == "openai":
        live = OpenAIClient(catalog, api_key=_reveal(settings.openai_api_key))
    elif settings.llm_provider == "anthropic":
        live = AnthropicClient(catalog, api_key=_reveal(settings.anthropic_api_key))
    else:
        live = GeminiClient(catalog, api_key=_reveal(settings.gemini_api_key))
    return MeteredClient(
        live,
        catalog,
        SpendLedger(settings.llm_ledger_path),
        budget_usd=settings.llm_max_budget_usd,
        total_usd=settings.llm_max_total_usd,
    )


def _reveal(secret: SecretStr | None) -> str | None:
    return secret.get_secret_value() if secret else None
