"""What a benchmark run needs once every answer costs money.

* The models are looked up before anything is billed. Listing them is free, and a rejected key ends the run there.
* Every judged answer is on disk before the next one is asked for. The same command goes on where a run stopped, as
  long as code, definitions, questions and models are the same.
* A question goes through all arms before it counts, in a shuffled order. A run that reaches its ceiling therefore
  still compares the arms on the same questions, and those are spread over tenants and categories.
* A provider that does not answer says nothing about the model. Such a question is left out and named, not marked wrong.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from metricpilot.core.errors import ConfigError, LLMProviderError
from metricpilot.llm.base import LiveClient
from metricpilot.llm.catalog import ModelCatalog
from metricpilot.settings import PROJECT_ROOT

Case = dict[str, Any]
MAX_MISSED = 5  # this many questions without an answer, and the provider is having a bad day

# What an answer or the verdict on it depends on.
_CODE = (
    "src/metricpilot/**/*.py",
    "configs/**/*.yaml",
    "evals/datasets/*.jsonl",
    "evals/equivalence.py",
    "evals/hidden_data.py",
)


class OutOfBudget(Exception):
    pass


class Unanswered(Exception):
    """The provider did not answer. `final`: it refused the request itself, so the next one would fail as well."""

    def __init__(self, error: LLMProviderError) -> None:
        super().__init__(error.message)
        self.final = not error.retryable


def with_output_limit(catalog: ModelCatalog, limit: int | None) -> ModelCatalog:
    """A ceiling in USD has to cover the whole output budget of a call before it is sent, so under a small ceiling
    the budget of a call has to be small too."""
    if limit is None:
        return catalog
    providers = {
        provider: {
            tier: model.model_copy(update={"max_tokens": min(model.max_tokens, limit)})
            for tier, model in tiers.items()
        }
        for provider, tiers in catalog.providers.items()
    }
    return catalog.model_copy(update={"providers": providers})


async def check_models(llm: LiveClient, catalog: ModelCatalog) -> list[str]:
    """The models this run would use, or an error if the provider does not offer all of them. Costs nothing."""
    wanted = [model.model for model in catalog.providers[llm.provider].values()]
    missing = sorted(set(wanted) - await llm.model_ids())
    if missing:
        raise ConfigError(f"{llm.provider} does not offer {', '.join(missing)} to this account")
    return wanted


def code_digest() -> str:
    found = hashlib.sha256()
    for path in sorted({path for pattern in _CODE for path in PROJECT_ROOT.glob(pattern)}):
        found.update(path.relative_to(PROJECT_ROOT).as_posix().encode())
        found.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return found.hexdigest()


class Journal:
    """One line for the conditions of the run, then one for every answer that was paid for."""

    def __init__(self, path: Path, conditions: dict[str, Any]) -> None:
        self.path = path
        started, rest = self._lines(path) if path.is_file() else (None, [])
        if started is not None and started != conditions:
            raise ConfigError(
                f"{path.name} was started with other code, definitions, questions or models. Choose another --out."
            )
        self.done = self._answers(rest)
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(conditions, sort_keys=True), *rest]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    @staticmethod
    def _lines(path: Path) -> tuple[dict[str, Any] | None, list[str]]:
        text = path.read_text(encoding="utf-8")
        lines = text[: text.rfind("\n") + 1].split("\n")[:-1]  # a crash can cut the last line off
        return (json.loads(lines[0]), lines[1:]) if lines else (None, [])

    @staticmethod
    def _answers(lines: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
        entries = map(json.loads, lines)
        return {(entry["arm"], entry["case"]["id"]): entry["case"] for entry in entries}

    @classmethod
    def read(cls, path: Path) -> tuple[dict[str, Any], dict[tuple[str, str], dict[str, Any]]]:
        """The conditions and the answers of a run, without going on with it."""
        conditions, lines = cls._lines(path)
        if conditions is None:
            raise ConfigError(f"{path} is empty")
        return conditions, cls._answers(lines)

    def add(self, arm: str, outcome: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps({"arm": arm, "case": outcome}, ensure_ascii=False) + "\n")
        self.done[arm, outcome["id"]] = outcome


async def side_by_side(
    cases: Sequence[Case],
    arms: Sequence[str],
    judge: Callable[[str, Case], Awaitable[dict[str, Any]]],
    journal: Journal,
    concurrency: int,
) -> tuple[list[Case], dict[str, Any]]:
    """The questions that went through every arm, in the order given, and how far the run came."""
    slots = asyncio.Semaphore(concurrency)
    missed: dict[str, str] = {}
    stopped = ""

    async def one(case: Case) -> None:
        nonlocal stopped
        async with slots:
            for arm in arms:
                if (arm, case["id"]) in journal.done:
                    continue
                if stopped:
                    return
                try:
                    outcome = await judge(arm, case)
                except OutOfBudget:
                    stopped = "the spending limit was reached"
                    return
                except Unanswered as exc:
                    missed[case["id"]] = str(exc)
                    if exc.final or len(missed) >= MAX_MISSED:
                        stopped = f"the provider did not answer: {exc}"
                    return
                journal.add(arm, outcome)

    await asyncio.gather(*map(one, random.Random(0).sample(list(cases), len(cases))))
    finished = [case for case in cases if all((arm, case["id"]) in journal.done for arm in arms)]
    if not finished:
        raise ConfigError(f"No question was finished: {stopped or 'the provider did not answer'}")
    return finished, {
        "planned": len(cases),
        "finished": len(finished),
        "stopped": stopped,
        "missed": dict(sorted(missed.items())),
    }
