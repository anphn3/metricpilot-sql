"""Two hard ceilings on what a live provider can cost: one for this process, one for everything ever recorded.

Before a request leaves, its worst case is reserved: a deliberately high estimate of the prompt at the dearest input
rate, plus the whole output budget. If either ceiling cannot cover that, the request is not sent. Afterwards the
reservation is replaced by the billed amount. An HTTP error costs nothing. If the outcome is unknown (a dropped
connection, an answer that could not be read, a killed process) the provider may have billed it, so the reservation
stands.

The ledger is an append-only file. The total holds across restarts and across processes that share the file: checking
it and reserving against it happen under one lock. It holds token counts and prices, never prompts or answers.

Requests in flight hold far more than they will cost. One that only they stand in the way of waits for them.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import sys
import threading
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from metricpilot.core.clock import utcnow
from metricpilot.core.errors import LLMBudgetExceededError, LLMProviderError
from metricpilot.core.jsonutil import new_id
from metricpilot.llm.base import LiveClient, LLMRequest, LLMResponse, UnusableAnswerError
from metricpilot.llm.catalog import ModelCatalog

CHARS_PER_TOKEN = 2  # real prompts have three to four; two leaves room for YAML, SQL and dense tokenizers
MAX_ATTEMPTS = 3
MAX_WAIT_S = 30.0


class SpendEntry(BaseModel):
    """`reserved` before a request may leave, `settled` once its price is known."""

    id: str
    event: Literal["reserved", "settled"]
    at: datetime
    provider: str
    model: str
    task: str
    run_id: str = ""
    usd: float
    outcome: Literal["", "ok", "unusable", "not_billed"] = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class SpendLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._offset = 0
        self._open: dict[str, SpendEntry] = {}
        self._settled: dict[str, float] = {}
        self._thread = threading.Lock()

    def committed_usd(self, provider: str) -> float:
        """Everything billed, plus everything that might have been."""
        with self._locked():
            return self._committed(provider)

    def reserve(self, entry: SpendEntry, *, ceiling_usd: float | None) -> float | None:
        """Record a reservation if it fits. Returns None, or what is left when it does not."""
        with self._locked():
            if ceiling_usd is not None:
                left = ceiling_usd - self._committed(entry.provider)
                if entry.usd > left:
                    return left
            self._append(entry)
            return None

    def settle(self, entry: SpendEntry) -> None:
        with self._locked():
            self._append(entry)

    def _committed(self, provider: str) -> float:
        self._catch_up()
        held = sum(entry.usd for entry in self._open.values() if entry.provider == provider)
        return self._settled.get(provider, 0.0) + held

    def _append(self, entry: SpendEntry) -> None:
        line = json.dumps(entry.model_dump(mode="json", exclude_defaults=True), sort_keys=True) + "\n"
        with self.path.open("ab") as handle:
            handle.write(line.encode())
            handle.flush()
            os.fsync(handle.fileno())  # a reservation has to outlive the process that made it

    def _catch_up(self) -> None:
        """Read what was written since the last look, by this process or another one."""
        if not self.path.is_file():
            return
        with self.path.open("rb") as handle:
            handle.seek(self._offset)
            data = handle.read()
        complete = data[: data.rfind(b"\n") + 1]
        self._offset += len(complete)
        for line in complete.splitlines():
            entry = SpendEntry.model_validate_json(line)
            if entry.event == "reserved":
                self._open[entry.id] = entry
            else:
                self._open.pop(entry.id, None)
                self._settled[entry.provider] = self._settled.get(entry.provider, 0.0) + entry.usd

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """One at a time, across threads and processes. The system frees the lock of a process that dies."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._thread, self.path.with_suffix(".lock").open("ab") as handle:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if sys.platform == "win32":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)


class MeteredClient:
    """Stands between the service and a live provider. Retries happen here, each with its own reservation."""

    def __init__(
        self,
        inner: LiveClient,
        catalog: ModelCatalog,
        ledger: SpendLedger,
        *,
        budget_usd: float | None,
        total_usd: float | None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.provider = inner.provider
        self.ledger = ledger
        self.budget_usd = budget_usd
        self.total_usd = total_usd
        self.spent_usd = 0.0  # billed through this client
        self._inner = inner
        self._catalog = catalog
        self._sleep = sleep
        self._held: dict[str, float] = {}  # reserved by this client and not settled, forgotten ones included
        self._in_flight: set[str] = set()
        self._landed = asyncio.Event()

    async def close(self) -> None:
        await self._inner.close()

    async def model_ids(self) -> set[str]:
        return await self._inner.model_ids()  # not billed, so nothing is reserved

    async def complete(self, request: LLMRequest) -> LLMResponse:
        attempt = 1
        while True:
            try:
                return await self._attempt(request)
            except LLMProviderError as exc:
                if not exc.retryable or attempt == MAX_ATTEMPTS:
                    raise
                asked = exc.details.get("retry_after_s")
                await self._sleep(min(asked if isinstance(asked, float) else 2.0**attempt, MAX_WAIT_S))
                attempt += 1

    async def _attempt(self, request: LLMRequest) -> LLMResponse:
        reservation = await self._reserve(request)
        try:
            response = await self._inner.complete(request)
        except UnusableAnswerError as exc:
            await self._settle(reservation, exc.response, "unusable")
            raise
        except LLMProviderError as exc:
            status = exc.details.get("status")
            if isinstance(status, int) and status >= 400:
                await self._settle(reservation, None, "not_billed")
            raise
        else:
            await self._settle(reservation, response, "ok")
            return response
        finally:
            self._land(reservation)

    def worst_case_usd(self, request: LLMRequest) -> float:
        text = request.system + request.prompt + json.dumps(request.json_schema)
        entry = self._catalog.tier(self.provider, request.tier)
        usd = self._catalog.worst_case_usd(
            self.provider,
            request.tier,
            input_tokens=math.ceil(len(text) / CHARS_PER_TOKEN),
            output_tokens=min(request.max_output_tokens, entry.max_tokens),
        )
        return math.ceil(usd * 1e8) / 1e8  # up: a reservation must never be smaller than what it stands for

    async def _reserve(self, request: LLMRequest) -> SpendEntry:
        entry = SpendEntry(
            id=new_id("llm"),
            event="reserved",
            at=utcnow(),
            provider=self.provider,
            model=self._catalog.tier(self.provider, request.tier).model,
            task=request.task,
            run_id=request.run_id,
            usd=self.worst_case_usd(request),
        )
        while True:
            ceiling, left = "budget of this process", self._budget_left()
            if entry.usd <= left:
                self._held[entry.id] = entry.usd  # before the await below, so that nobody else counts on it
                self._in_flight.add(entry.id)
                try:
                    over = await asyncio.to_thread(self.ledger.reserve, entry, ceiling_usd=self.total_usd)
                except BaseException:
                    self._land(
                        entry
                    )  # the ledger may have it, so it stays held; but nobody should wait for it
                    raise
                if over is None:
                    return entry
                del self._held[entry.id]
                self._land(entry)
                ceiling, left = "total of the ledger", over
            coming_back = sum(self._held[item] for item in self._in_flight)
            if coming_back and entry.usd <= left + coming_back:
                await self._landed.wait()
                continue
            raise LLMBudgetExceededError(
                f"The next model call could cost ${entry.usd:.4f}, and ${max(left, 0):.4f} is left in the {ceiling}.",
                details={"worst_case_usd": entry.usd, "left_usd": round(left, 6)},
            )

    def _land(self, reservation: SpendEntry) -> None:
        self._in_flight.discard(reservation.id)
        self._landed.set()
        self._landed = asyncio.Event()

    def _budget_left(self) -> float:
        if self.budget_usd is None:
            return math.inf
        return self.budget_usd - self.spent_usd - sum(self._held.values())

    async def _settle(
        self,
        reservation: SpendEntry,
        response: LLMResponse | None,
        outcome: Literal["ok", "unusable", "not_billed"],
    ) -> None:
        update: dict[str, object] = {"event": "settled", "at": utcnow(), "usd": 0.0, "outcome": outcome}
        if response is not None:
            update |= response.usage.model_dump() | {"model": response.model, "usd": response.cost_usd}
        entry = reservation.model_copy(update=update)
        # First the ledger, then our own books: until it is written there, the total still counts the reservation,
        # and whoever waits for that money has to see that it is coming.
        await asyncio.to_thread(self.ledger.settle, entry)
        self._held.pop(reservation.id, None)
        self.spent_usd += entry.usd
