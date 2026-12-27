"""Process-level settings (12-factor). Tenant behaviour never lives here: see configs/tenants/*.yaml."""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEV_AUTH_SECRET = "dev-only-insecure-auth-secret-change-me"

LLMProvider = Literal["mock", "openai", "anthropic", "gemini"]


class Settings(BaseSettings):
    # A blank value (`AUDIT_SEAL_KEY=`, as .env.example ships it) means "not set", not "set to nothing".
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_ignore_empty=True, extra="ignore"
    )

    metricpilot_env: Literal["dev", "test", "prod"] = "dev"

    # Control plane: runs, steps, verified queries, audit events.
    database_url: str = f"sqlite+aiosqlite:///{(PROJECT_ROOT / 'data' / 'metricpilot.db').as_posix()}"

    # The analytics warehouse. DuckDB is opened read-only; Postgres is reached through a role that can only SELECT.
    warehouse_engine: Literal["duckdb", "postgres"] = "duckdb"
    warehouse_duckdb_path: Path = PROJECT_ROOT / "data" / "warehouse.duckdb"
    warehouse_postgres_dsn: SecretStr | None = None
    warehouse_postgres_schema: str = Field(default="warehouse", pattern=r"^[a-z_][a-z0-9_]*$")
    warehouse_pool_size: int = Field(default=8, ge=1, le=64)

    llm_provider: LLMProvider = "mock"
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    # Two hard ceilings in USD, checked before every billable request. The first covers this process, the second
    # everything the ledger file has ever recorded for the provider. A live provider needs at least one of them.
    llm_max_budget_usd: float | None = Field(default=None, gt=0)
    llm_max_total_usd: float | None = Field(default=None, gt=0)
    llm_ledger_path: Path = PROJECT_ROOT / "data" / "llm_spend.jsonl"
    # 1.0: the offline model takes as long as its profile says, so that a demo feels like the real thing.
    mock_llm_latency_scale: float = Field(default=0.0, ge=0, le=5)

    # Schema linking. The defaults need no download; neural mode is two variables and the `neural` extra.
    embedder_provider: Literal["hashing", "fastembed"] = "hashing"
    embedder_model: str = "BAAI/bge-small-en-v1.5"
    reranker_provider: Literal["keyword", "cross_encoder", "none"] = "keyword"
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    model_cache_dir: Path = PROJECT_ROOT / "data" / "models"
    # Vectors of the indexed catalog, stamped with the embedder that made them. Empty: keep them in memory only.
    embedding_store_path: Path | None = PROJECT_ROOT / "data" / "schema_vectors.json"

    tenants_dir: Path = PROJECT_ROOT / "configs" / "tenants"
    models_config_path: Path = PROJECT_ROOT / "configs" / "models.yaml"
    presets_path: Path = PROJECT_ROOT / "configs" / "demo" / "presets.yaml"
    reports_dir: Path = PROJECT_ROOT / "evals" / "reports"

    auth_secret: SecretStr = SecretStr(_DEV_AUTH_SECRET)
    audit_seal_key: SecretStr | None = None
    enable_dev_auth: bool = True
    token_ttl_minutes: int = Field(default=12 * 60, ge=1)
    cors_origins: list[str] = ["http://localhost:3000"]

    @model_validator(mode="after")
    def _guardrails(self) -> Settings:
        if self.warehouse_engine == "postgres" and self.warehouse_postgres_dsn is None:
            raise ValueError("WAREHOUSE_ENGINE=postgres needs WAREHOUSE_POSTGRES_DSN (the read-only role)")
        if self.metricpilot_env == "prod":
            problems: list[str] = []
            if self.auth_secret.get_secret_value() == _DEV_AUTH_SECRET:
                problems.append("AUTH_SECRET must be set in prod")
            if self.audit_seal_key is None:
                problems.append("AUDIT_SEAL_KEY must be set in prod")
            if self.enable_dev_auth:
                problems.append("ENABLE_DEV_AUTH must be false in prod")
            if problems:
                raise ValueError("; ".join(problems))
        return self

    def seal_key(self) -> bytes:
        """An explicit key outside development; a deterministic one derived from the auth secret inside it."""
        source = self.audit_seal_key or self.auth_secret
        return hashlib.sha256(b"metricpilot-audit-seal:" + source.get_secret_value().encode()).digest()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
