"""The query audit packet: everything about one run in one file, with the state of its seals on the day of export.

The packet carries a seal of its own, so a copy that was changed after the export can be told from a genuine one. It
also names the length and the last seal of the tenant's trail. That is the outside witness the seals alone lack: if
the whole database is put back to an earlier state, the trail no longer contains what the packet says it did.
"""

from __future__ import annotations

import hmac
import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from metricpilot.core.auth import Principal
from metricpilot.core.clock import utcnow
from metricpilot.core.errors import AuthorizationError, NotFoundError
from metricpilot.core.jsonutil import jsonable
from metricpilot.governance.disclosure import Level, discloses, show_run, show_step, show_verified
from metricpilot.governance.seal import Sealer, content_of
from metricpilot.governance.store import Entry, Store
from metricpilot.governance.verify import SealReport, verify_run
from metricpilot.semantic.access import AccessView

FORMAT = "metricpilot-query-audit/1"


class TrailPosition(BaseModel):
    length: int
    last_seal: str


class AuditPacket(BaseModel):
    format: Literal["metricpilot-query-audit/1"] = "metricpilot-query-audit/1"
    exported_at: datetime
    exported_by: str
    exported_role: str
    tenant_id: str
    tenant_name: str
    disclosure: Level  # how much the person who exported it may see of the run
    run: dict[str, Any]
    steps: list[dict[str, Any]]
    verified_queries: list[dict[str, Any]]  # approved from this run, or used by it
    audit_events: list[dict[str, Any]]
    seals: SealReport
    trail: TrailPosition
    packet_seal: str = ""


class PacketCheck(BaseModel):
    genuine: bool  # nothing in it was changed since the export
    trail: Literal["continues", "rolled_back"] | None  # None: a packet that is not genuine proves nothing
    message: str


async def export_packet(store: Store, view: AccessView, run_id: str) -> AuditPacket:
    tenant, who = view.tenant, view.principal
    report, stored = await verify_run(store, who.tenant_id, run_id)
    run = next(iter(stored.runs), None)
    level = discloses(tenant, who, run) if run is not None else None
    if run is None or level is None:
        raise NotFoundError("there is no such run")
    if level == "record":
        raise AuthorizationError("This run read data that your role cannot see.")
    entry = Entry.by(who, "audit_packet.exported", "run", run.id, seals=report.status)
    await store.record(entry)
    head = stored.head
    packet = AuditPacket(
        exported_at=utcnow(),
        exported_by=who.user_id,
        exported_role=who.role,
        tenant_id=tenant.tenant_id,
        tenant_name=tenant.display_name,
        disclosure=level,
        run=show_run(run, level),
        steps=[show_step(step, run, level) for step in stored.steps],
        verified_queries=[show_verified(item, view) for item in stored.verified],
        audit_events=[jsonable(content_of(item)) | {"seal": item.seal} for item in stored.events],
        seals=report,
        trail=TrailPosition(length=head.length, last_seal=head.last_seal)
        if head
        else TrailPosition(length=0, last_seal=""),
    )
    return packet.model_copy(update={"packet_seal": _seal(store.sealer, packet)})


def _seal(sealer: Sealer, packet: AuditPacket) -> str:
    content = _whole_numbers(packet.model_dump(mode="json", exclude={"packet_seal"}))
    return sealer.sign("audit_packet", content)


def _whole_numbers(value: Any) -> Any:
    """A browser that reads the packet and writes it again turns 1.0 into 1. That is not a change."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _whole_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_whole_numbers(item) for item in value]
    return value


async def check_packet(store: Store, who: Principal, packet: AuditPacket) -> PacketCheck:
    """Is this the packet that was exported, and does the trail still contain what it saw?"""
    if packet.tenant_id != who.tenant_id:
        raise NotFoundError("this packet does not belong to your organization")
    if not hmac.compare_digest(packet.packet_seal.encode(), _seal(store.sealer, packet).encode()):
        return PacketCheck(
            genuine=False, trail=None, message="The packet was changed after its export, or made elsewhere."
        )
    seen = packet.trail
    if seen.length:
        entry = await store.event(packet.tenant_id, seen.length)
        if entry is None or entry.seal != seen.last_seal:
            return PacketCheck(
                genuine=True,
                trail="rolled_back",
                message=f"The packet is genuine, but entry {seen.length} that it saw is not in the trail any more.",
            )
    return PacketCheck(
        genuine=True, trail="continues", message="The packet is genuine and the trail contains it."
    )


# -- for people ----------------------------------------------------------------------------------------------------------


def as_markdown(packet: AuditPacket) -> str:
    run, seals = packet.run, packet.seals
    verdict = run["verdict"] or {}
    lines = [
        "# Query audit packet",
        "",
        f"**Seals: {'intact' if seals.status == 'intact' else 'TAMPERED'}.** "
        f"{sum(seals.checked.values())} records checked with key `{seals.key_id}`.",
        "",
        *[
            f"- **{item.problem}**: {_text(item.message)} ({item.kind} `{_code(item.id)}`)"
            for item in seals.findings
        ],
        *([""] if seals.findings else []),
        *_table(
            ["", ""],
            [
                ["Question", _text(run["question"])],
                ["Asked by", f"{run['user_id']} ({run['role']}), {packet.tenant_name}"],
                ["Asked at", run["created_at"]],
                ["Outcome", _outcome(run)],
                ["Attempts", run["attempts"]],
                ["Model", _model(run)],
                [
                    "Tokens",
                    f"{run['input_tokens']:,} in, {run['output_tokens']:,} out, ${run['cost_usd']:.6f}",
                ],
                ["Time", f"{run['latency_ms']:,.0f} ms"],
                ["Semantic layer", f"`{run['config_fingerprint']}`"],
                ["Warehouse", f"`{run['warehouse_fingerprint']}`"],
                *([["Restricted data opened for", _text(run["purpose"])]] if run["revealed"] else []),
            ],
        ),
        "",
    ]
    if run["answer"]:
        answer = run["answer"]
        lines += ["## Answer", "", _text(answer["headline"]), ""]
        lines += [f"- {_text(item['message'])}" for item in answer["caveats"]]
        lines += [""] if answer["caveats"] else []
    if run["result"]:
        lines += [*_result(run["result"]), "", f"Hash of the stored rows: `{run['result_hash']}`", ""]
    if run["generated_sql"]:
        lines += ["## SQL as the model wrote it", "", *_fence(run["generated_sql"]), ""]
    if run["governed_sql"]:
        lines += ["## SQL as it was allowed to run", "", *_fence(run["governed_sql"]), ""]
    if verdict:
        lines += ["## Guard", "", f"Status: {verdict['status']}", ""]
        for name in ("violations", "advice"):
            lines += [f"- {name[:-1] if name == 'violations' else name} `{item['code']}`: {_text(item['message'])}"
                      for item in verdict[name]]  # fmt: skip
        lines += [f"- changed: {_text(item['message'])}" for item in verdict["rewrites"]] + [""]
        for metric in verdict["metrics"]:
            rows = [
                [f"`{_code(item['sql'])}`", item["state"], _text(item["reason"])]
                for item in metric["filters"]
            ]
            lines += [
                f"Definition of {_text(metric['label'])}:",
                "",
                *_table(["Condition", "State", "Why"], rows),
                "",
            ]
    lines += ["## Steps", ""]
    lines += _table(
        ["#", "Step", "Attempt", "Status", "Started", "Took", "What happened"],
        [
            [s["seq"], s["state"], s["attempt"], s["status"], f"{s['offset_ms']:.0f} ms", f"{s['latency_ms']:.1f} ms",
             _text(s["title"])]
            for s in packet.steps
        ],
    )  # fmt: skip
    if packet.verified_queries:
        lines += ["", "## Verified queries", ""]
        for item in packet.verified_queries:
            about = _text(item["question"]) if item["readable"] else "reads data that your role cannot see"
            lines += [
                f"`{item['id']}` ({about}): approved by {item['approved_by']} ({item['approved_role']}) "
                f"at {item['approved_at']}, now {item['status']}.",
                "",
            ]
    lines += ["", "## Audit trail", ""]
    lines += _table(
        ["Entry", "At", "Who", "Action", "Seal"],
        [
            [
                e["seq"],
                e["at"],
                f"{e['actor']} ({e['role']})",
                e["action"],
                f"`{str(e['detail'].get('seal', ''))[:16]}`",
            ]
            for e in packet.audit_events
        ],
    )
    lines += [
        "",
        f"At the time of export the trail had {packet.trail.length} entries and ended with "
        f"`{packet.trail.last_seal}`.",
        "",
        "## Checking this packet",
        "",
        "The seals are HMAC-SHA256 with a key that is not in the database and not in this file. The JSON form of this "
        "packet can be sent to `POST /api/v1/audit-packets/verify`, which says whether it is unchanged and whether "
        "the trail still contains the entry named above.",
        "",
        f"Exported by {packet.exported_by} ({packet.exported_role}) at {packet.exported_at.isoformat()}. "
        f"Packet seal: `{packet.packet_seal}`",
    ]
    return "\n".join(lines) + "\n"


def _model(run: dict[str, Any]) -> str:
    if not run["models"]:
        return "none"
    name = ", ".join(run["models"])
    if run["provider"] == "mock":
        return f"{name}, the offline stand-in. Its tokens and cost are estimates."
    return f"{name} ({run['provider']}), {run['model_ms']:,.0f} ms"


def _outcome(run: dict[str, Any]) -> str:
    stop = run["stop"]
    return (
        f"{run['status']}: {_text(stop.get('message', stop['code']))} (`{stop['code']}`)"
        if stop
        else run["status"]
    )


def _result(result: dict[str, Any], limit: int = 25) -> list[str]:
    names = [_text(column["name"]) for column in result["columns"]]
    rows = [["" if cell is None else _text(str(cell)) for cell in row] for row in result["rows"][:limit]]
    more = len(result["rows"]) - len(rows)
    return [*_table(names, rows), *(["", f"{more} more rows are in the JSON form."] if more > 0 else [])]


def _table(head: list[str], rows: list[list[Any]]) -> list[str]:
    return [
        f"| {' | '.join(head)} |",
        f"|{'---|' * len(head)}",
        *[f"| {' | '.join(str(cell) for cell in row)} |" for row in rows],
    ]


def _text(value: str) -> str:
    """Questions and names are written by people: they must not become markup, links or a new table column."""
    return re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", " ".join(value.split()))


def _code(value: str) -> str:
    return " ".join(value.split()).replace("`", "'").replace("|", "\\|")


def _fence(sql: str) -> list[str]:
    longest = max((len(run) for run in re.findall(r"`+", sql)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}sql", sql, fence]
