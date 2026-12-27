"""`configs/models.yaml`: which model a tier means, and what it costs."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from metricpilot.core.errors import ConfigError
from metricpilot.llm.base import LLMUsage, Tier


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TierModel(_Strict):
    model: str
    effort: str | None = None
    max_tokens: int = Field(default=8192, ge=16)
    prompt_cache: bool = False  # mark the end of the system prompt as a cache breakpoint
    fallback_targets: tuple[str, ...] = ()  # models the provider may switch to after a refusal


class Rates(_Strict):
    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float = Field(ge=0)
    cache_write: float = Field(ge=0)

    def of(self, usage: LLMUsage) -> float:
        return (
            usage.uncached_input_tokens * self.input
            + usage.cache_read_tokens * self.cache_read
            + usage.cache_write_tokens * self.cache_write
            + usage.output_tokens * self.output
        ) / 1_000_000


class LongPromptRates(Rates):
    above_input_tokens: int = Field(ge=1)


class Price(Rates):
    long_prompt: LongPromptRates | None = None

    def cost_usd(self, usage: LLMUsage) -> float:
        if self.long_prompt is not None and usage.input_tokens > self.long_prompt.above_input_tokens:
            return self.long_prompt.of(usage)
        return self.of(usage)


class MockProfile(_Strict):
    base_ms: float = Field(ge=0)
    per_input_token_ms: float = Field(ge=0)
    per_output_token_ms: float = Field(ge=0)
    thinking_ratio: float = Field(ge=0)
    # Kind of mistake -> how often. See metricpilot.llm.mock.slips.
    slips: dict[str, float] = {}


class ModelCatalog(_Strict):
    providers: dict[str, dict[Tier, TierModel]]
    pricing: dict[str, Price]
    mock_profiles: dict[str, MockProfile] = {}

    @model_validator(mode="after")
    def _everything_has_a_price(self) -> ModelCatalog:
        for provider, tiers in self.providers.items():
            if set(tiers) != {"fast", "frontier"}:
                raise ValueError(f"{provider} needs a fast and a frontier tier")
            for tier in tiers.values():
                for model in (tier.model, *tier.fallback_targets):
                    if model not in self.pricing:
                        raise ValueError(f"no price for {provider} model {model}")
        return self

    @classmethod
    def load(cls, path: Path) -> ModelCatalog:
        try:
            return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        except (OSError, yaml.YAMLError, ValueError) as exc:
            raise ConfigError(f"{path.name}: {exc}") from exc

    def tier(self, provider: str, tier: Tier) -> TierModel:
        try:
            return self.providers[provider][tier]
        except KeyError as exc:
            raise ConfigError(f"the model catalog has no {tier} tier for {provider}") from exc

    def cost_usd(self, model: str, usage: LLMUsage) -> float:
        return self.pricing[model].cost_usd(usage)

    def worst_case_usd(self, provider: str, tier: Tier, *, input_tokens: int, output_tokens: int) -> float:
        """The most one request can cost: the whole prompt written to the cache, all of the output budget used, and
        the same again on the dearest model a refusal may hand it to."""
        entry = self.tier(provider, tier)
        usage = LLMUsage(
            input_tokens=input_tokens, output_tokens=output_tokens, cache_write_tokens=input_tokens
        )
        dearest = max((self.cost_usd(model, usage) for model in entry.fallback_targets), default=0.0)
        return self.cost_usd(entry.model, usage) + dearest
