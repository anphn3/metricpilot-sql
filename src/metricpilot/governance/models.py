"""What the control plane remembers: runs, their steps, verified queries, and an audit trail per tenant.

Every table ends in a `seal` (see `seal.py`). A column added later needs `info={"sealed_since": 2}` and a new seal
version, or the seals of older records stop holding.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Date, DateTime, Dialect, Float, Integer, String, Text, TypeDecorator
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from metricpilot.core.clock import as_utc

_JSON = JSON()  # not JSONB: that rewrites -0.0 and 1e16, and a seal covers a number the way it was written


class _Time(TypeDecorator[datetime]):
    """Comes back in UTC. SQLite drops the zone, and a browser would take what is left for local time."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return as_utc(value) if value is not None else None


_TIME = _Time()


class Base(DeclarativeBase):
    pass


class QueryRun(Base):
    """One question, from the first step to the answer or the refusal."""

    __tablename__ = "query_runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    role: Mapped[str] = mapped_column(String(64))
    question: Mapped[str] = mapped_column(Text)
    verified_query_id: Mapped[str | None] = mapped_column(
        String(40)
    )  # replayed from memory, no model involved
    revealed: Mapped[bool] = mapped_column(Boolean, default=False)
    purpose: Mapped[str | None] = mapped_column(Text)  # why restricted data was opened
    status: Mapped[str] = mapped_column(String(16), index=True)
    created_at: Mapped[datetime] = mapped_column(_TIME, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(_TIME)
    config_fingerprint: Mapped[str] = mapped_column(String(32))
    warehouse_fingerprint: Mapped[str] = mapped_column(String(64))

    attempts: Mapped[int] = mapped_column(Integer, default=0)
    generated_sql: Mapped[str | None] = mapped_column(Text)  # what the model wrote last
    governed_sql: Mapped[str | None] = mapped_column(Text)  # after every rewrite, in the canonical dialect
    executed_sql: Mapped[str | None] = mapped_column(Text)  # what the warehouse was sent
    verdict: Mapped[dict[str, Any] | None] = mapped_column(_JSON)
    tables: Mapped[list[str]] = mapped_column(_JSON, default=list)
    columns: Mapped[list[str]] = mapped_column(_JSON, default=list)
    result: Mapped[dict[str, Any] | None] = mapped_column(_JSON)
    result_hash: Mapped[str | None] = mapped_column(String(64))
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    answer: Mapped[dict[str, Any] | None] = mapped_column(_JSON)  # summary, chart, lineage, caveats
    stop: Mapped[dict[str, Any] | None] = mapped_column(_JSON)  # why there is no answer

    provider: Mapped[str] = mapped_column(String(32), default="")
    models: Mapped[list[str]] = mapped_column(_JSON, default=list)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    model_ms: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)

    step_count: Mapped[int] = mapped_column(Integer, default=0)
    steps_head: Mapped[str | None] = mapped_column(String(80))  # the seal of the last step
    seal: Mapped[str] = mapped_column(String(80), default="")


class RunStep(Base):
    """Written once. The seal of a step also covers the seal of the step before it."""

    __tablename__ = "run_steps"

    run_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(32))
    attempt: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(_TIME)
    offset_ms: Mapped[float] = mapped_column(Float)
    latency_ms: Mapped[float] = mapped_column(Float)
    detail: Mapped[dict[str, Any]] = mapped_column(_JSON, default=dict)
    seal: Mapped[str] = mapped_column(String(80), default="")


class VerifiedQuery(Base):
    """A question and the SQL that a named person approved for it."""

    __tablename__ = "verified_queries"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    question: Mapped[str] = mapped_column(Text)
    sql: Mapped[str] = mapped_column(Text)
    note: Mapped[str] = mapped_column(Text, default="")
    edited: Mapped[bool] = mapped_column(Boolean, default=False)  # the approver changed the SQL of the run
    source_run_id: Mapped[str] = mapped_column(String(40), index=True)
    asked_by: Mapped[str] = mapped_column(String(64))
    approved_by: Mapped[str] = mapped_column(String(64))
    approved_role: Mapped[str] = mapped_column(String(64))
    approved_at: Mapped[datetime] = mapped_column(_TIME)
    metrics: Mapped[list[str]] = mapped_column(_JSON, default=list)
    tables: Mapped[list[str]] = mapped_column(_JSON, default=list)
    columns: Mapped[list[str]] = mapped_column(_JSON, default=list)
    dependencies: Mapped[dict[str, str]] = mapped_column(
        _JSON, default=dict
    )  # definition -> its hash that day
    config_fingerprint: Mapped[str] = mapped_column(String(32))
    as_of: Mapped[date] = mapped_column(Date)
    result_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="active")
    retired_by: Mapped[str | None] = mapped_column(String(64))
    retired_at: Mapped[datetime | None] = mapped_column(_TIME)
    seal: Mapped[str] = mapped_column(String(80), default="")


class AuditEvent(Base):
    """One entry of a tenant's trail. Entries form a chain like the steps of a run."""

    __tablename__ = "audit_events"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(_TIME)
    actor: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    subject_kind: Mapped[str] = mapped_column(String(32))
    subject_id: Mapped[str] = mapped_column(String(80), index=True)
    detail: Mapped[dict[str, Any]] = mapped_column(_JSON, default=dict)
    seal: Mapped[str] = mapped_column(String(80), default="")


class AuditHead(Base):
    """How long a tenant's trail is and how it ends, so that cutting off its tail shows."""

    __tablename__ = "audit_heads"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    length: Mapped[int] = mapped_column(Integer, default=0)
    last_seal: Mapped[str] = mapped_column(String(80), default="")
    seal: Mapped[str] = mapped_column(String(80), default="")


type SealedRecord = QueryRun | RunStep | VerifiedQuery | AuditEvent | AuditHead
SEALED_TABLES: tuple[type[Base], ...] = (QueryRun, RunStep, VerifiedQuery, AuditEvent, AuditHead)
