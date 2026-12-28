"""Persistence of the control plane, on SQLite or Postgres. The only module that writes sealed records."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Connection, Select, event, or_, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import load_only
from sqlalchemy.sql.base import ExecutableOption

from metricpilot.core.auth import Principal
from metricpilot.core.clock import utcnow
from metricpilot.core.errors import ConflictError, NotFoundError, RecordUnreadableError
from metricpilot.core.jsonutil import jsonable, storable
from metricpilot.governance.models import AuditEvent, AuditHead, Base, QueryRun, RunStep, VerifiedQuery
from metricpilot.governance.seal import Sealer

logger = logging.getLogger(__name__)

RunStatus = Literal["RUNNING", "COMPLETED", "BLOCKED", "FAILED"]
StepStatus = Literal["ok", "retry", "blocked", "failed"]
Unreadable = tuple[str, tuple[Any, ...]]  # the table and the key of a row
_ABANDONED_AFTER = timedelta(minutes=10)
_LIST_COLUMNS = (
    QueryRun.id, QueryRun.tenant_id, QueryRun.user_id, QueryRun.role, QueryRun.question, QueryRun.status,
    QueryRun.created_at, QueryRun.attempts, QueryRun.row_count, QueryRun.cost_usd, QueryRun.model_ms,
    QueryRun.latency_ms, QueryRun.stop, QueryRun.revealed, QueryRun.tables, QueryRun.columns,
    QueryRun.verified_query_id, QueryRun.input_tokens, QueryRun.output_tokens, QueryRun.models, QueryRun.answer,
)  # fmt: skip


def plain(question: str) -> str:
    """Two questions are the same when their words are."""
    return " ".join(re.findall(r"\w+", question.lower()))


@dataclass(frozen=True)
class Entry:
    """What goes into the audit trail. `actor` is a person, or the service itself."""

    tenant_id: str
    actor: str
    role: str
    action: str
    subject_kind: str
    subject_id: str
    detail: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def by(cls, who: Principal, action: str, kind: str, subject: str, **detail: Any) -> Entry:
        return cls(who.tenant_id, who.user_id, who.role, action, kind, subject, detail)


class Store:
    def __init__(self, url: str, sealer: Sealer) -> None:
        self.sealer = sealer
        parsed = make_url(url)
        self._sqlite = parsed.get_backend_name() == "sqlite"
        if self._sqlite and parsed.database:
            Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        # A server that was restarted leaves dead connections in the pool: ask before use.
        self._engine = create_async_engine(url, pool_pre_ping=not self._sqlite)
        if self._sqlite:
            event.listen(self._engine.sync_engine, "connect", _prepare_sqlite)
            event.listen(self._engine.sync_engine, "begin", _begin_sqlite)
        self._reads = async_sessionmaker(self._engine, expire_on_commit=False)
        self._writes = async_sessionmaker(self._engine.execution_options(writes=True), expire_on_commit=False)
        self._turn = asyncio.Lock()

    async def create_schema(self) -> None:
        async with self._engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await self._engine.dispose()

    @asynccontextmanager
    async def _writing(self) -> AsyncIterator[AsyncSession]:
        """SQLite has one writer at a time: queue here instead of failing on a locked database."""
        if self._sqlite:
            async with self._turn, self._writes.begin() as session:
                yield session
        else:
            async with self._writes.begin() as session:
                yield session

    @asynccontextmanager
    async def _reading(self) -> AsyncIterator[AsyncSession]:
        try:
            async with self._reads() as session:
                yield session
        except (ValueError, TypeError) as exc:  # the column type could not make sense of what is stored
            raise RecordUnreadableError("a stored record cannot be read; run the audit check") from exc

    # -- runs ----------------------------------------------------------------------------------------------------------

    async def open_run(self, run: QueryRun) -> RunRecorder:
        _clean(run)
        run.seal = self.sealer.of(run)
        async with self._writing() as session:
            session.add(run)
        return RunRecorder(self, run)

    async def add_step(self, step: RunStep, previous: str) -> None:
        _clean(step)
        step.seal = self.sealer.of(step, previous)
        async with self._writing() as session:
            session.add(step)

    async def finish_run(self, run_id: str, changes: dict[str, Any], entry: Entry) -> QueryRun:
        """The run and the audit entry that vouches for it are written together or not at all."""
        async with self._writing() as session:
            run = await session.get(QueryRun, run_id, with_for_update=True)
            if run is None:
                raise ConflictError("the record of this run is gone")
            intact = self.sealer.holds(run)
            for name, value in changes.items():
                setattr(run, name, _as_stored(value))
            if intact:  # a record that was tampered with keeps the seal that gives it away
                run.seal = self.sealer.of(run)
            entry.detail["seal"] = run.seal
            await self._append(session, entry)
        return run

    async def run(self, tenant_id: str, run_id: str) -> QueryRun:
        async with self._reading() as session:
            run = await session.get(QueryRun, storable(run_id))
        if run is None or run.tenant_id != tenant_id:
            raise NotFoundError("there is no such run")
        return run

    async def runs(
        self, tenant_id: str, *, user_id: str | None = None, status: str | None = None, limit: int = 50
    ) -> tuple[list[QueryRun], int]:
        """Newest first, without results: a list does not need them. The number counts rows that no longer load: they
        cannot be listed, and must not keep the others from being listed either."""
        query = select(QueryRun).where(QueryRun.tenant_id == tenant_id)
        if user_id is not None:
            query = query.where(QueryRun.user_id == user_id)
        if status is not None:
            query = query.where(QueryRun.status == status)
        query = query.order_by(QueryRun.created_at.desc(), QueryRun.id).limit(limit)
        unreadable: list[Unreadable] = []
        async with self._reads() as session:
            found = await _load(session, query, unreadable, load_only(*_LIST_COLUMNS))
        return found, len(unreadable)

    async def steps(self, run_id: str) -> Sequence[RunStep]:
        async with self._reading() as session:
            found = await session.scalars(
                select(RunStep).where(RunStep.run_id == run_id).order_by(RunStep.seq)
            )
            return found.all()

    async def close_abandoned_runs(self) -> int:
        """A process that died leaves its run open. Nobody will finish it, so say so."""
        async with self._reading() as session:
            found = await session.execute(
                select(QueryRun.id, QueryRun.tenant_id).where(
                    QueryRun.status == "RUNNING", QueryRun.created_at < utcnow() - _ABANDONED_AFTER
                )
            )
            abandoned = found.all()
        closed = 0
        for run_id, tenant_id in abandoned:
            stop = {
                "stage": "service",
                "code": "interrupted",
                "message": "The service stopped during this run.",
            }
            entry = Entry(
                tenant_id, "service", "service", "run.failed", "run", run_id, {"code": "interrupted"}
            )
            try:
                # Only the process that died knew how many steps it had written. From here on, those that are there count.
                last = await self._last_step(run_id)
                changes = {"status": "FAILED", "finished_at": utcnow(), "stop": stop, **last}
                await self.finish_run(run_id, changes, entry)
                closed += 1
            except (ValueError, TypeError):  # a damaged row is for the audit check, not a reason not to start
                logger.exception("run %s cannot be read and stays open", run_id)
        return closed

    async def _last_step(self, run_id: str) -> dict[str, Any]:
        query = select(RunStep.seq, RunStep.seal).where(RunStep.run_id == run_id)
        async with self._reading() as session:
            found = (await session.execute(query.order_by(RunStep.seq.desc()).limit(1))).first()
        return {"step_count": found.seq, "steps_head": found.seal} if found else {}

    # -- verified queries ----------------------------------------------------------------------------------------------

    async def add_verified(self, item: VerifiedQuery, entry: Entry) -> VerifiedQuery:
        _clean(item)
        item.seal = self.sealer.of(item)
        entry.detail["seal"] = item.seal
        async with self._writing() as session:
            await self._lock_head(session, item.tenant_id)  # of two approvals at once, the second one waits
            active = select(VerifiedQuery.question).where(
                VerifiedQuery.tenant_id == item.tenant_id, VerifiedQuery.status == "active"
            )
            if plain(item.question) in {plain(question) for question in await session.scalars(active)}:
                raise ConflictError(
                    "There is a verified query for this question already. Retire that one first."
                )
            session.add(item)
            await self._append(session, entry)
        return item

    async def verified(self, tenant_id: str, *, retired: bool = False) -> Sequence[VerifiedQuery]:
        query = select(VerifiedQuery).where(VerifiedQuery.tenant_id == tenant_id)
        if not retired:
            query = query.where(VerifiedQuery.status == "active")
        async with self._reading() as session:
            found = await session.scalars(query.order_by(VerifiedQuery.approved_at.desc(), VerifiedQuery.id))
            return found.all()

    async def verified_query(self, tenant_id: str, query_id: str) -> VerifiedQuery:
        async with self._reading() as session:
            item = await session.get(VerifiedQuery, storable(query_id))
        if item is None or item.tenant_id != tenant_id:
            raise NotFoundError("there is no such verified query")
        return item

    async def retire_verified(self, query_id: str, entry: Entry) -> VerifiedQuery:
        async with self._writing() as session:
            item = await session.get(VerifiedQuery, storable(query_id), with_for_update=True)
            if item is None or item.tenant_id != entry.tenant_id:
                raise NotFoundError("there is no such verified query")
            if item.status != "active":
                raise ConflictError("this query is already retired")
            intact = self.sealer.holds(item)
            item.status, item.retired_by, item.retired_at = "retired", entry.actor, utcnow()
            if intact:
                item.seal = self.sealer.of(item)
            entry.detail["seal"] = item.seal
            await self._append(session, entry)
        return item

    # -- audit trail ---------------------------------------------------------------------------------------------------

    async def record(self, entry: Entry) -> None:
        async with self._writing() as session:
            await self._append(session, entry)

    async def _append(self, session: AsyncSession, entry: Entry) -> None:
        head = await self._lock_head(session, entry.tenant_id)
        intact = self.sealer.holds(head)
        ends = select(AuditEvent.seq, AuditEvent.seal).where(AuditEvent.tenant_id == entry.tenant_id)
        last = (await session.execute(ends.order_by(AuditEvent.seq.desc()).limit(1))).first()
        if last is not None and last.seq > head.length:
            # Somebody removed the marker, put back an older one, or added entries behind it. The trail goes on after
            # what is there, because no record at all would be worse, and the marker never gets a valid seal again.
            head.length, head.last_seal, intact = last.seq, last.seal, False
        item = AuditEvent(
            tenant_id=entry.tenant_id,
            seq=head.length + 1,
            at=utcnow(),
            actor=entry.actor,
            role=entry.role,
            action=entry.action,
            subject_kind=entry.subject_kind,
            subject_id=entry.subject_id,
            detail=entry.detail,
        )
        _clean(item)
        item.seal = self.sealer.of(item, head.last_seal)
        head.length, head.last_seal = item.seq, item.seal
        if intact:
            head.seal = self.sealer.of(head)
        session.add(item)

    async def _lock_head(self, session: AsyncSession, tenant_id: str) -> AuditHead:
        """The end marker of the trail. Two first entries at the same moment have to agree on one."""
        head = await session.get(AuditHead, tenant_id, with_for_update=True)
        if head is None:
            first = AuditHead(tenant_id=tenant_id, length=0, last_seal="")
            row = {"tenant_id": tenant_id, "length": 0, "last_seal": "", "seal": self.sealer.of(first)}
            insert = sqlite.insert if self._sqlite else postgresql.insert
            await session.execute(insert(AuditHead).values(row).on_conflict_do_nothing())
            head = await session.get_one(AuditHead, tenant_id, with_for_update=True)
        return head

    async def events(self, tenant_id: str, limit: int = 200) -> Sequence[AuditEvent]:
        """The latest entries, newest first."""
        query = select(AuditEvent).where(AuditEvent.tenant_id == tenant_id)
        async with self._reading() as session:
            return (await session.scalars(query.order_by(AuditEvent.seq.desc()).limit(limit))).all()

    async def event(self, tenant_id: str, seq: int) -> AuditEvent | None:
        async with self._reading() as session:
            return await session.get(AuditEvent, (tenant_id, seq))

    async def head(self, tenant_id: str) -> AuditHead | None:
        async with self._reading() as session:
            return await session.get(AuditHead, tenant_id)

    @asynccontextmanager
    async def _one_moment(self) -> AsyncIterator[AsyncSession]:
        """Read piece by piece, a run that finishes in between would contradict its own trail."""
        async with self._reads() as session:
            if not self._sqlite:  # a read transaction of SQLite in WAL mode is a snapshot already
                await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            yield session

    async def approvals(self, tenant_id: str, *, retired: bool = False) -> Snapshot:
        """The verified queries, newest first, and what the trail says about them."""
        query = select(VerifiedQuery).where(VerifiedQuery.tenant_id == tenant_id)
        if not retired:
            query = query.where(VerifiedQuery.status == "active")
        query = query.order_by(VerifiedQuery.approved_at.desc(), VerifiedQuery.id)
        unreadable: list[Unreadable] = []
        async with self._one_moment() as session:
            items = await _load(session, query, unreadable)
            events, before = await _entries_about(session, tenant_id, [item.id for item in items], unreadable)
        return Snapshot(
            runs=[],
            steps=[],
            verified=items,
            events=events,
            seals_before=before,
            head=None,
            unreadable=unreadable,
        )

    async def snapshot(self, tenant_id: str, run_id: str | None = None) -> Snapshot:
        """Everything a tenant has stored, or everything about one run, as of one moment."""
        run_id = None if run_id is None else storable(run_id)
        runs = select(QueryRun).where(QueryRun.tenant_id == tenant_id)
        steps = select(RunStep).where(RunStep.tenant_id == tenant_id)
        verified = select(VerifiedQuery).where(VerifiedQuery.tenant_id == tenant_id)
        if run_id is not None:
            runs = runs.where(QueryRun.id == run_id)
            steps = steps.where(RunStep.run_id == run_id)
        unreadable: list[Unreadable] = []
        async with self._one_moment() as session:
            found_runs = await _load(session, runs.order_by(QueryRun.id), unreadable)
            if run_id is not None:  # approved from this run, or used by it
                used = [run.verified_query_id for run in found_runs if run.verified_query_id]
                verified = verified.where(
                    or_(VerifiedQuery.source_run_id == run_id, VerifiedQuery.id.in_(used))
                )
            found_verified = await _load(session, verified.order_by(VerifiedQuery.id), unreadable)
            seals_before: dict[int, str] = {}
            if run_id is None:
                events = select(AuditEvent).where(AuditEvent.tenant_id == tenant_id)
                found_events = await _load(session, events.order_by(AuditEvent.seq), unreadable)
            else:
                subjects = [run_id, *(item.id for item in found_verified)]
                found_events, seals_before = await _entries_about(session, tenant_id, subjects, unreadable)
            return Snapshot(
                runs=found_runs,
                steps=await _load(session, steps.order_by(RunStep.run_id, RunStep.seq), unreadable),
                verified=found_verified,
                events=found_events,
                seals_before=seals_before,
                head=await session.get(AuditHead, tenant_id),
                unreadable=unreadable,
            )


async def _entries_about(
    session: AsyncSession, tenant_id: str, subjects: Sequence[str], unreadable: list[Unreadable]
) -> tuple[list[AuditEvent], dict[int, str]]:
    """An excerpt of the trail, and for each entry the seal of the one before it, which its own seal covers."""
    mine = select(AuditEvent).where(AuditEvent.tenant_id == tenant_id)
    query = mine.where(AuditEvent.subject_id.in_(subjects)).order_by(AuditEvent.seq)
    found = await _load(session, query, unreadable)
    previous = select(AuditEvent.seq, AuditEvent.seal).where(
        AuditEvent.tenant_id == tenant_id, AuditEvent.seq.in_([item.seq - 1 for item in found])
    )
    return found, {row.seq: row.seal for row in await session.execute(previous)}


async def _load[T: Base](
    session: AsyncSession, query: Select[T], unreadable: list[Unreadable], *options: ExecutableOption
) -> list[T]:
    """All rows at once, or one by one when a row holds something its columns cannot."""
    try:
        return list((await session.scalars(query.options(*options))).all())
    except (ValueError, TypeError):
        model: type[T] = query.column_descriptions[0]["entity"]
        keys = await session.execute(query.with_only_columns(*model.__mapper__.primary_key))
        found: list[T] = []
        for key in keys.all():
            try:
                item = await session.get(model, tuple(key))
            except (ValueError, TypeError):
                unreadable.append((model.__tablename__, tuple(key)))
            else:
                found += [item] if item is not None else []
        return found


@dataclass(frozen=True)
class Snapshot:
    runs: Sequence[QueryRun]
    steps: Sequence[RunStep]
    verified: Sequence[VerifiedQuery]
    events: Sequence[AuditEvent]
    seals_before: dict[int, str]  # for an excerpt of the trail: the seal each entry follows
    head: AuditHead | None
    unreadable: Sequence[Unreadable] = ()  # rows that no longer load


class RunRecorder:
    """Writes one run down while it happens."""

    def __init__(self, store: Store, run: QueryRun) -> None:
        self._store = store
        self.run = run
        self._seq = 0
        self._last_seal = ""

    async def step(
        self,
        state: str,
        *,
        attempt: int,
        status: StepStatus,
        title: str,
        offset_ms: float,
        latency_ms: float,
        detail: dict[str, Any],
    ) -> RunStep:
        step = RunStep(
            run_id=self.run.id,
            seq=self._seq + 1,
            tenant_id=self.run.tenant_id,
            state=state,
            attempt=attempt,
            status=status,
            title=title,
            started_at=self.run.created_at + timedelta(milliseconds=offset_ms),
            offset_ms=round(offset_ms, 3),
            latency_ms=round(latency_ms, 3),
            detail=detail,
        )
        await self._store.add_step(step, self._last_seal)
        # Only now: a step that could not be stored is not one that is missing.
        self._seq, self._last_seal = step.seq, step.seal
        return step

    async def finish(self, status: RunStatus, entry: Entry, **changes: Any) -> QueryRun:
        changes |= {
            "status": status,
            "finished_at": utcnow(),
            "step_count": self._seq,
            "steps_head": self._last_seal,
        }
        self.run = await self._store.finish_run(self.run.id, changes, entry)
        return self.run


def _clean(record: Base) -> None:
    """Before sealing: what the database cannot store, it would give back as something else."""
    for column in record.__table__.columns:
        value = getattr(record, column.name)
        if isinstance(value, str | dict | list):
            setattr(record, column.name, _as_stored(value))


def _as_stored(value: Any) -> Any:
    if isinstance(value, str):
        return storable(value)
    return jsonable(value) if isinstance(value, dict | list) else value


def _prepare_sqlite(connection: Any, _: Any) -> None:
    connection.isolation_level = (
        None  # the driver would open transactions its own way; `_begin_sqlite` does it
    )
    cursor = connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA busy_timeout=10000")
    cursor.close()


def _begin_sqlite(connection: Connection) -> None:
    """A write takes the lock when it starts. Taking it halfway can fail without a chance to wait."""
    writes = connection.get_execution_options().get("writes")
    connection.exec_driver_sql("BEGIN IMMEDIATE" if writes else "BEGIN")
