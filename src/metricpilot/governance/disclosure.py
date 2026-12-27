"""How much of somebody else's work a person gets to see: runs, their steps, and verified queries.

`view_all_runs` is a permission to look after a tenant's runs, not to read data past one's own role. So a lead without
access to the HR table sees that an auditor's HR question ran, who asked and what it cost, but not its SQL or rows.
"""

from __future__ import annotations

from typing import Any, Literal

from metricpilot.core.auth import Principal
from metricpilot.core.jsonutil import jsonable
from metricpilot.governance.models import AuditEvent, QueryRun, RunStep, VerifiedQuery
from metricpilot.governance.seal import content_of
from metricpilot.semantic.access import AccessView
from metricpilot.semantic.config import Role, TenantModel

# full:   everything, prompts included.
# result: SQL, rows and steps, but not what lists the schema of the person who asked (prompts, search hits).
# record: that it happened: who, when, the question, how it ended, what it cost.
Level = Literal["full", "result", "record"]


def discloses(tenant: TenantModel, viewer: Principal, run: QueryRun) -> Level | None:
    """None means: act as if there were no such run."""
    if run.tenant_id != viewer.tenant_id:
        return None
    author = next((role for role in tenant.roles if role.name == run.role), None)
    if run.user_id == viewer.user_id and run.role == viewer.role:
        return "full"
    if not viewer.has("view_all_runs"):
        return None
    if run.revealed and not viewer.has("reveal_pii"):
        return "record"
    if author is not None and _covers(viewer, author):
        return "full"
    # A refused query has no list of what it read, so it cannot be compared with what the viewer may read.
    return "result" if run.tables and readable(run, AccessView(tenant, viewer)) else "record"


def _covers(viewer: Principal, author: Role) -> bool:
    return viewer.tables >= set(author.tables) and viewer.clearance >= author.clearance


def readable(item: QueryRun | VerifiedQuery, view: AccessView) -> bool:
    """Everything the query reads is something this person may read."""
    visible = {f"{table}.{column.name}" for table in view.tables for column in view.visible_columns(table)}
    return set(item.tables) <= set(view.tables) and set(item.columns) <= visible


# -- the same records, seen by different people --------------------------------------------------------------------------

_RECORD = (
    "id", "user_id", "role", "question", "status", "created_at", "finished_at", "verified_query_id", "revealed",
    "purpose", "attempts", "provider", "models", "input_tokens", "output_tokens", "cost_usd", "model_ms", "latency_ms",
    "config_fingerprint", "warehouse_fingerprint", "step_count", "seal",
)  # fmt: skip
_CONTENT = (
    "generated_sql", "governed_sql", "executed_sql", "verdict", "tables", "columns", "result", "result_hash",
    "row_count", "answer", "stop",
)  # fmt: skip
_ROW = (
    "id", "user_id", "role", "question", "status", "created_at", "verified_query_id", "revealed", "attempts", "models",
    "input_tokens", "output_tokens", "cost_usd", "model_ms", "latency_ms",
)  # fmt: skip
_STEP = ("seq", "state", "attempt", "status", "started_at", "offset_ms", "latency_ms", "seal")
_APPROVAL = (
    "id", "source_run_id", "approved_by", "approved_role", "approved_at", "status", "retired_by", "retired_at",
)  # fmt: skip


def show_run(run: QueryRun, level: Level) -> dict[str, Any]:
    shown = {name: getattr(run, name) for name in _RECORD} | {"disclosure": level}
    if level == "record":  # a guard message can name a column the reader must not know of
        stop = {key: run.stop[key] for key in ("stage", "code")} if run.stop else None
        shown |= dict.fromkeys(_CONTENT) | {"stop": stop}
    else:
        shown |= {name: getattr(run, name) for name in _CONTENT}
    found: dict[str, Any] = jsonable(shown)
    return found


def show_row(run: QueryRun, level: Level) -> dict[str, Any]:
    """One line in a list of runs."""
    is_open = level != "record"
    shown = {name: getattr(run, name) for name in _ROW} | {
        "disclosure": level,
        "headline": run.answer.get("headline") if is_open and run.answer else None,
        "stop_code": run.stop.get("code") if run.stop else None,
        "row_count": run.row_count if is_open else None,
    }
    found: dict[str, Any] = jsonable(shown)
    return found


def show_step(step: RunStep, run: QueryRun, level: Level) -> dict[str, Any]:
    """An earlier attempt may have read other tables than the one that was compared with the reader's rights, and the
    prompt lists the schema of the person who asked. Both stay closed unless the reader sees everything."""
    shown = {name: getattr(step, name) for name in _STEP}
    last_try = step.attempt == run.attempts and step.state not in ("SCHEMA_LINK", "PLAN_SQL")
    is_open = level == "full" or (level == "result" and last_try)
    shown |= {"title": step.title if is_open else "", "detail": step.detail if is_open else None}
    found: dict[str, Any] = jsonable(shown)
    return found


def show_verified(item: VerifiedQuery, view: AccessView) -> dict[str, Any]:
    """Whoever approves a query may change it first, so it can read more than the run it came from."""
    is_open = readable(item, view)
    shown = content_of(item) if is_open else {name: getattr(item, name) for name in _APPROVAL}
    found: dict[str, Any] = jsonable(shown | {"seal": item.seal, "readable": is_open})
    return found


def show_event(event: AuditEvent, tenant: TenantModel, viewer: Principal) -> dict[str, Any]:
    """The detail of an entry can name a definition or a column (a simulated change, for example)."""
    role = next((role for role in tenant.roles if role.name == event.role), None)
    is_open = event.actor == viewer.user_id or (role is not None and _covers(viewer, role))
    names = ("seq", "at", "actor", "role", "action", "subject_kind", "subject_id", "seal")
    shown = {name: getattr(event, name) for name in names} | {"detail": event.detail if is_open else None}
    found: dict[str, Any] = jsonable(shown)
    return found
