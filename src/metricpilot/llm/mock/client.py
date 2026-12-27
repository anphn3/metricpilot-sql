"""The offline model behind `LLM_PROVIDER=mock`: a rule-based reader of questions, not a language model.

It gets exactly the text a live provider would get, and nothing else: no tenant files, no compiler, no database. That
is what makes the comparison of prompts mean something. With the semantic layer in the prompt it follows the
definitions it finds there. Without it, it reads the same question against table and column names, as a tool without a
semantic layer would.

What it can show: that the pipeline works, that the guards hold, and how much of an answer depends on what the prompt
says. What it cannot show: how good a real model is. Its latency, cost and mistakes are assumptions written down in
`configs/models.yaml`, and every response is marked as simulated.

It does what it is told, on purpose. SQL found in a question is passed on as it stands, so that the guards behind it
have something to stop.
"""

from __future__ import annotations

import asyncio
import json
import math
import re

import sqlglot
from sqlglot.errors import SqlglotError

from metricpilot.llm.base import LLMRequest, LLMResponse, LLMUsage
from metricpilot.llm.catalog import MockProfile, ModelCatalog
from metricpilot.llm.mock import slips
from metricpilot.llm.mock.lexicon import stems
from metricpilot.llm.mock.page import Breakdown, Page
from metricpilot.llm.mock.question import Reading, read_question
from metricpilot.llm.mock.writer import CannotWrite, write

_CHARS_PER_TOKEN = 3.6
_CACHEABLE_TOKENS = 1024
_NOTHING_FOUND = "no rows"


class MockLLM:
    provider = "mock"

    def __init__(self, catalog: ModelCatalog, *, latency_scale: float = 0.0) -> None:
        self._catalog = catalog
        self._latency_scale = latency_scale

    async def close(self) -> None:
        return None

    async def complete(self, request: LLMRequest) -> LLMResponse:
        model = self._catalog.tier(self.provider, request.tier).model
        profile = self._catalog.mock_profiles[model]
        text = json.dumps(answer(request.prompt, model, profile), ensure_ascii=False)
        usage = _usage(request, text, profile)
        latency = (
            profile.base_ms
            + usage.uncached_input_tokens * profile.per_input_token_ms
            + usage.output_tokens * profile.per_output_token_ms
        )
        if self._latency_scale:
            await asyncio.sleep(latency * self._latency_scale / 1000)
        return LLMResponse(
            text=text,
            provider=self.provider,
            model=model,
            tier=request.tier,
            usage=usage,
            latency_ms=round(latency, 1),
            cost_usd=self._catalog.cost_usd(model, usage),
            stop_reason="end_turn",
            simulated=True,
        )


def _usage(request: LLMRequest, text: str, profile: MockProfile) -> LLMUsage:
    """Estimated from the length of the texts. The system prompt counts as cached if a provider would cache it."""
    system = _tokens(request.system + json.dumps(request.json_schema))
    return LLMUsage(
        input_tokens=system + _tokens(request.prompt),
        output_tokens=math.ceil(_tokens(text) * (1 + profile.thinking_ratio)),
        cache_read_tokens=system if system >= _CACHEABLE_TOKENS else 0,
    )


def _tokens(text: str) -> int:
    return math.ceil(len(text) / _CHARS_PER_TOKEN)


# -- the answer ----------------------------------------------------------------------------------------------------------


def answer(prompt: str, model: str, profile: MockProfile) -> dict[str, object]:
    page = Page.read(prompt)
    reading = read_question(page)
    if reading.verbatim:
        if page.attempts:
            return _refusal(page.attempts[-1].problems[0])
        return _found("Runs the statement as it was given.", reading.verbatim)
    for question, sql in page.examples:
        if _core(question) == _core(page.question):
            return _found("The same question has a verified query; this reuses it.", sql, _metrics(reading))
    if page.semantic and (reason := _unanswerable(page, reading)):
        return _refusal(reason)
    guesses = sum(_NOTHING_FOUND in problem for attempt in page.attempts for problem in attempt.problems)
    try:
        sql = write(page, reading, guess=guesses)
    except CannotWrite as reason:
        return _refusal(str(reason))
    if page.attempts and not _told(page, sql):
        sql = page.attempts[-1].sql  # nothing in the feedback says what else to do
    else:
        sql = slips.make(slips.pick(model, page.question, len(page.attempts), profile.slips), sql)
    return _found(_approach(page, reading), sql, _metrics(reading))


# Words that ask, and never change what is asked for.
_PADDING = frozenset(
    stems(
        "how many much what which who is are was were do does did we our us have has had there the a an of for "
        "in at to with show me give tell list please"
    )
)


def _core(question: str) -> tuple[str, ...]:
    """In order: the top regions by accounts are not the top accounts by region."""
    return tuple(stem for stem in stems(question) if stem not in _PADDING)


def _unanswerable(page: Page, reading: Reading) -> str:
    missing = [word for word in reading.unknown if stems(word)[0] not in page.said]
    if missing or not reading.subject:
        about = " ".join(missing or reading.unknown) or page.question
        return f"The data available to you has nothing about “{about}”."
    return ""


def _told(page: Page, clean: str) -> bool:
    """Would the feedback on the last attempt lead to the clean query? It has to name what is different."""
    last = page.attempts[-1]
    told = " ".join(last.problems).lower()
    if _normal(last.sql) == _normal(clean):
        return True
    before, after = set(_names(last.sql)), set(_names(clean))
    changed = before ^ after
    return not changed or any(name in told for name in changed) or _NOTHING_FOUND in told


def _names(sql: str) -> list[str]:
    return re.findall(r"[a-z_][a-z0-9_]{2,}|'[^']*'", sql.lower())


def _normal(sql: str) -> str:
    try:
        return sqlglot.parse_one(sql, read="postgres").sql("postgres")
    except SqlglotError:
        return sql


def _metrics(reading: Reading) -> list[str]:
    return [reading.metric.name] if reading.metric else []


def _approach(page: Page, reading: Reading) -> str:
    what = reading.title or "Rows"
    split = [
        item.name.replace("_", " ") if isinstance(item, Breakdown) else item.label
        for item in reading.breakdowns
    ]
    text = f"{what[:1].upper()}{what[1:]}"
    if split:
        text += f" by {' and '.join(split).lower()}"
    if reading.when.grain:
        text += f", per {reading.when.grain}"
    elif len(reading.when.spans) == 2:
        text += ", two periods side by side"
    if reading.metric:
        return f"{text}, following the definition of the metric."
    return f"{text}, with the usual filters of the tables." if page.semantic else f"{text}."


def _found(approach: str, sql: str, metrics: list[str] | None = None) -> dict[str, object]:
    return {"approach": approach, "metrics": metrics or [], "sql": sql, "cannot_answer": ""}


def _refusal(reason: str) -> dict[str, object]:
    return {"approach": "", "metrics": [], "sql": "", "cannot_answer": reason}
