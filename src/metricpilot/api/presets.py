"""Example questions for the dashboard, checked against the tenants when they are loaded."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from metricpilot.core.errors import ConfigError
from metricpilot.semantic.config import Slug, TenantRegistry, Text


class Preset(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Slug
    tenant_id: Slug
    title: Text
    question: Text
    shows: Text  # what to look at in the answer
    ends: Literal["COMPLETED", "BLOCKED"]


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid")

    presets: list[Preset] = Field(min_length=1)


def load_presets(path: Path, registry: TenantRegistry) -> list[Preset]:
    if not path.is_file():
        return []
    try:
        found = _File.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))).presets
    except (yaml.YAMLError, ValidationError) as exc:
        raise ConfigError(f"invalid presets file {path.name}: {exc}") from exc
    for item in found:
        registry.get(item.tenant_id)  # complains about a tenant that does not exist
    return found
