"""Requests and responses. Stored runs and steps go out as they were stored, so they are not modelled again here:
a record that somebody changed behind our back still has to be shown, next to the finding that names it."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from metricpilot.agent.workflow import MAX_QUESTION
from metricpilot.api.presets import Preset
from metricpilot.governance.verify import SealReport
from metricpilot.semantic.config import Permission

MAX_SQL = 20_000


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QueryRequest(_Request):
    question: str = Field(max_length=MAX_QUESTION)
    reveal: bool = False  # open restricted data for this one query
    purpose: str | None = Field(default=None, max_length=500)


class ApprovalRequest(_Request):
    run_id: str = Field(max_length=64)
    sql: str | None = Field(default=None, max_length=MAX_SQL)  # None: the SQL of the run
    note: str = Field(default="", max_length=1000)


class TokenRequest(_Request):
    tenant_id: str = Field(max_length=64)
    user_id: str = Field(max_length=64)


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = {}


class ErrorResponse(BaseModel):
    error: ErrorBody


class PersonaOut(BaseModel):
    user_id: str
    display_name: str
    title: str
    role: str
    role_label: str
    permissions: list[Permission]


class ModelOut(BaseModel):
    provider: str
    simulated: bool
    fast: str
    frontier: str


class LinkingOut(BaseModel):
    embedder: str
    reranker: str


class MeOut(PersonaOut):
    tenant_id: str
    tenant_name: str
    industry: str
    as_of: date
    tables: int
    model: ModelOut


class TokenOut(BaseModel):
    token: str
    expires_in_minutes: int
    me: MeOut


class TenantOut(BaseModel):
    tenant_id: str
    display_name: str
    industry: str
    description: str
    as_of: date
    personas: list[PersonaOut]


class DevCatalogOut(BaseModel):
    tenants: list[TenantOut]
    presets: list[Preset]
    model: ModelOut
    linking: LinkingOut


class RunsOut(BaseModel):
    runs: list[dict[str, Any]]
    unreadable: int  # records that no longer load; the audit check names them


class TraceOut(BaseModel):
    run: dict[str, Any]
    steps: list[dict[str, Any]]
    verified_queries: list[dict[str, Any]]  # approved from this run, or used by it
    seals: SealReport


class VerifiedOut(BaseModel):
    id: str
    question: str
    sql: str
    note: str
    edited: bool
    source_run_id: str
    asked_by: str
    approved_by: str
    approved_role: str
    approved_at: str
    metrics: list[str]
    tables: list[str]
    status: str
    retired_by: str | None
    changed_since: list[str]  # definitions that are different now
    altered: bool  # edited in the database since; like one that changed, it is not used


class VerifiedListOut(BaseModel):
    verified_queries: list[VerifiedOut]
    hidden: int  # about data this person cannot read


class AuditOut(BaseModel):
    seals: SealReport
    length: int
    last_seal: str
    events: list[dict[str, Any]]  # newest first


class EvalsOut(BaseModel):
    live: dict[str, Any] | None  # real models, paid for
    benchmark: dict[str, Any] | None  # the offline stand-in
    schema_linking: dict[str, Any] | None


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    warehouse: str  # which engine
    data: str | None  # fingerprint of the seeded data
    problems: list[str]
    model: ModelOut
    linking: LinkingOut
