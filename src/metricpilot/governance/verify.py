"""Checks stored records against their seals and against each other, and names every record that does not fit."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, cast

from pydantic import BaseModel

from metricpilot.core.jsonutil import sha256_hex
from metricpilot.governance.models import AuditEvent, AuditHead, QueryRun, RunStep, VerifiedQuery
from metricpilot.governance.seal import Sealer
from metricpilot.governance.store import Snapshot, Store

logger = logging.getLogger(__name__)

RecordKind = Literal["run", "step", "verified_query", "audit_event", "audit_head"]
Problem = Literal["altered", "missing", "contradicts"]
FINISHED = ("run.completed", "run.blocked", "run.failed")
APPROVALS = ("verified_query.approved", "verified_query.retired")


class Finding(BaseModel):
    kind: RecordKind
    id: str
    problem: Problem
    message: str


class SealReport(BaseModel):
    status: Literal["intact", "tampered"]
    key_id: str
    checked: dict[str, int]
    findings: list[Finding]

    @classmethod
    def of(cls, sealer: Sealer, checked: dict[str, int], findings: list[Finding]) -> SealReport:
        status: Literal["intact", "tampered"] = "tampered" if findings else "intact"
        return cls(status=status, key_id=sealer.key_id, checked=checked, findings=findings)


def _finding(kind: RecordKind, id_: str, problem: Problem, message: str) -> Finding:
    return Finding(kind=kind, id=id_, problem=problem, message=message)


def check_run(sealer: Sealer, run: QueryRun, steps: Sequence[RunStep]) -> list[Finding]:
    found: list[Finding] = []
    genuine = sealer.holds(run)
    if not genuine:
        found.append(_finding("run", run.id, "altered", "The run does not match its seal."))
    if run.result_hash is not None and run.result_hash != sha256_hex(run.result):
        found.append(_finding("run", run.id, "altered", "The stored rows are not the rows that were hashed."))
    previous = ""
    position = 0
    for step in steps:
        position += 1
        while step.seq > position:  # one finding per step that is not there
            found.append(
                _finding("step", f"{run.id}/{position}", "missing", f"Step {position} is not there.")
            )
            position += 1
            previous = ""
        if not sealer.holds(step, previous):
            gap = not previous and step.seq > 1
            if not gap:  # after a gap the seal of the step before is unknown, so this one proves nothing
                message = f"Step {step.seq} ({step.state}) does not match its seal or its place in the chain."
                found.append(_finding("step", f"{run.id}/{step.seq}", "altered", message))
        previous = step.seal
    if genuine and run.status != "RUNNING":  # an altered run is no witness against its steps
        for missing in range(position + 1, run.step_count + 1):
            found.append(_finding("step", f"{run.id}/{missing}", "missing", f"Step {missing} is not there."))
        if position > run.step_count:
            message = f"The run has {run.step_count} steps; {position} are stored."
            found.append(_finding("step", f"{run.id}/{position}", "contradicts", message))
        elif position == run.step_count and (run.steps_head or "") != previous:
            message = "The run was finished after a different last step."
            found.append(_finding("step", f"{run.id}/{position}", "contradicts", message))
    return found


@dataclass(frozen=True)
class Trail:
    """The entries that can be believed, and whether any are missing or altered."""

    entries: Sequence[AuditEvent]
    complete: bool

    def last(self, subject_id: str, actions: Sequence[str]) -> AuditEvent | None:
        found = [item for item in self.entries if item.subject_id == subject_id and item.action in actions]
        return found[-1] if found else None


def check_run_against_trail(run: QueryRun, trail: Trail) -> list[Finding]:
    """The trail knows the seal the run had when it was finished: an older version of the row does not match it."""
    finished = trail.last(run.id, FINISHED)
    if finished is None:
        if run.status == "RUNNING" or not trail.complete:
            return []
        return [_finding("audit_event", run.id, "missing", "The trail has no entry for the end of this run.")]
    if finished.detail.get("seal") != run.seal:
        return [_finding("run", run.id, "contradicts", "The trail recorded a different version of this run.")]
    return []


def check_verified(sealer: Sealer, item: VerifiedQuery, trail: Trail) -> list[Finding]:
    if not sealer.holds(item):
        message = "The verified query does not match its seal."
        return [_finding("verified_query", item.id, "altered", message)]
    known = trail.last(item.id, APPROVALS)
    if known is None:
        message = "The trail has no approval for this query."
        return [_finding("verified_query", item.id, "contradicts", message)] if trail.complete else []
    if known.detail.get("seal") != item.seal:
        message = "The trail recorded a different version of this query."
        return [_finding("verified_query", item.id, "contradicts", message)]
    return []


def check_trail(sealer: Sealer, events: Sequence[AuditEvent], head: AuditHead | None) -> list[Finding]:
    found: list[Finding] = []
    previous = ""
    position = 0
    for entry in events:
        position += 1
        broken = False
        while entry.seq > position:
            found.append(
                _finding("audit_event", str(position), "missing", f"Entry {position} is not in the trail.")
            )
            position += 1
            broken = True
        if not broken and not sealer.holds(entry, previous):
            message = f"Entry {entry.seq} ({entry.action}) does not match its seal or its place in the trail."
            found.append(_finding("audit_event", str(entry.seq), "altered", message))
        previous = entry.seal
    if head is None:
        if events:
            found.append(_finding("audit_head", "head", "missing", "The end marker of the trail is gone."))
        return found
    if not sealer.holds(head):
        found.append(
            _finding("audit_head", "head", "altered", "The end marker of the trail does not match its seal.")
        )
        return found
    for missing in range(position + 1, head.length + 1):
        found.append(
            _finding("audit_event", str(missing), "missing", f"Entry {missing} is not in the trail.")
        )
    if position > head.length or (position == head.length and previous != head.last_seal):
        message = "The trail does not end where its end marker says."
        found.append(_finding("audit_event", str(position), "contradicts", message))
    return found


async def verify_run(store: Store, tenant_id: str, run_id: str) -> tuple[SealReport, Snapshot]:
    """One run, its steps, the queries verified from it, and the entries about them."""
    stored = await store.snapshot(tenant_id, run_id)
    found = _check_records(store.sealer, stored, _check_excerpt(store.sealer, stored))
    return _report(store.sealer, stored, found), stored


@dataclass(frozen=True)
class Approvals:
    genuine: list[VerifiedQuery]
    altered: list[VerifiedQuery]  # not what was approved, or put back after it was retired
    unreadable: int


async def check_approvals(store: Store, tenant_id: str, *, retired: bool = False) -> Approvals:
    """The verified queries, told apart before anybody uses one: a name under a query stands for this text only."""
    stored = await store.approvals(tenant_id, retired=retired)
    trail = _trail(stored, _check_excerpt(store.sealer, stored))
    genuine: list[VerifiedQuery] = []
    altered: list[VerifiedQuery] = []
    for item in stored.verified:
        (altered if check_verified(store.sealer, item, trail) else genuine).append(item)
    unreadable = sum(table == VerifiedQuery.__tablename__ for table, _ in stored.unreadable)
    if altered or unreadable:
        logger.error(
            "%d verified queries of %s are not what was approved, and are not used: %s",
            len(altered) + unreadable, tenant_id, ", ".join(item.id for item in altered) or "unreadable",
        )  # fmt: skip
    return Approvals(genuine, altered, unreadable)


async def verify_tenant(store: Store, tenant_id: str) -> SealReport:
    """Everything a tenant has stored, deletions included."""
    stored = await store.snapshot(tenant_id)
    broken = check_trail(store.sealer, stored.events, stored.head)
    found = _check_records(store.sealer, stored, broken)
    trail = _trail(stored, broken)
    unreadable = {(table, key[0]) for table, key in stored.unreadable}
    for kind, table, actions, present in (
        ("run", "query_runs", FINISHED, {run.id for run in stored.runs}),
        ("verified_query", "verified_queries", APPROVALS, {item.id for item in stored.verified}),
    ):
        for id_ in dict.fromkeys(entry.subject_id for entry in trail.entries if entry.action in actions):
            if id_ not in present and (table, id_) not in unreadable:
                message = "The trail names this record, but it is no longer stored."
                found.append(_finding(cast(RecordKind, kind), id_, "missing", message))
    return _report(store.sealer, stored, found)


def _check_excerpt(sealer: Sealer, stored: Snapshot) -> list[Finding]:
    """Some entries of the trail. Each one can be checked, but not that none is missing between them."""
    return [
        _finding(
            "audit_event",
            str(entry.seq),
            "altered",
            f"Entry {entry.seq} ({entry.action}) does not match its seal or its place in the trail.",
        )
        for entry in stored.events
        if not sealer.holds(entry, stored.seals_before.get(entry.seq - 1, ""))
    ]


def _trail(stored: Snapshot, broken: Sequence[Finding]) -> Trail:
    bad = {item.id for item in broken if item.kind == "audit_event"}
    complete = not bad and not any(table == "audit_events" for table, _ in stored.unreadable)
    return Trail([entry for entry in stored.events if str(entry.seq) not in bad], complete)


def _check_records(sealer: Sealer, stored: Snapshot, broken: Sequence[Finding]) -> list[Finding]:
    trail = _trail(stored, broken)
    steps: dict[str, list[RunStep]] = {}
    for step in stored.steps:
        steps.setdefault(step.run_id, []).append(step)
    found = list(broken)
    unreadable = {(table, *key) for table, key in stored.unreadable}
    for table, key in stored.unreadable:
        kind, id_ = _UNREADABLE[table](key)
        found.append(_finding(kind, id_, "altered", "The record holds something its columns cannot."))
    for run in stored.runs:
        found += check_run(sealer, run, steps.pop(run.id, []))
        found += check_run_against_trail(run, trail)
    for run_id in steps:
        if ("query_runs", run_id) not in unreadable:
            message = "There are steps of this run, but not the run."
            found.append(_finding("run", run_id, "missing", message))
    for item in stored.verified:
        found += check_verified(sealer, item, trail)
    return found


_UNREADABLE: dict[str, Callable[[tuple[Any, ...]], tuple[RecordKind, str]]] = {
    "query_runs": lambda key: ("run", str(key[0])),
    "run_steps": lambda key: ("step", f"{key[0]}/{key[1]}"),
    "verified_queries": lambda key: ("verified_query", str(key[0])),
    "audit_events": lambda key: ("audit_event", str(key[1])),
}


def _report(sealer: Sealer, stored: Snapshot, found: list[Finding]) -> SealReport:
    checked = {
        "runs": len(stored.runs),
        "steps": len(stored.steps),
        "verified_queries": len(stored.verified),
        "audit_events": len(stored.events),
    }
    unique: dict[tuple[str, str], Finding] = {}
    for item in found:  # one finding per record, the first and most direct one
        unique.setdefault((item.kind, item.id), item)
    return SealReport.of(sealer, checked, list(unique.values()))
