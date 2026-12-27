"""Dates and periods in a question. They are found first and taken out, so that the rest is about data only."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from metricpilot.llm.mock.lexicon import MONTHS, NUMBERS

Unit = Literal["day", "week", "month", "quarter", "year", "range"]
GAP = "§"  # stands where a time was, so that phrases do not match across it

_MONTH = "|".join([*MONTHS, *(name[:3] for name in MONTHS), "sept"])
_COUNT = "|".join([r"\d+", *NUMBERS])
_YEAR = r"(?:,?\s+(?:of\s+)?(20\d\d))?"
_ATOM = re.compile(
    rf"""\b(?:
      (?P<iso>\d{{4}}-\d{{2}}-\d{{2}})
    | (?P<dom>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<dm>{_MONTH})\b{_YEAR}
    | (?P<md>{_MONTH})\s+(?P<mdom>\d{{1,2}})(?:st|nd|rd|th)?\b(?!\d){_YEAR}
    | (?P<mon>{_MONTH})\b{_YEAR}
    | q(?P<q>[1-4])\b{_YEAR}
    | (?P<oq>first|second|third|fourth)\s+quarter\b{_YEAR}
    | (?P<rel>last|previous|this|current)\s+(?P<ru>month|quarter|year)\b
    | (?P<now>today|yesterday)\b
    | (?P<yr>20\d\d)\b
    )""",
    re.VERBOSE,
)
_WINDOW = re.compile(
    rf"\b(?:(?:over|in|for|during|within)\s+)?(?:the\s+)?(?:last|past|previous|trailing)\s+({_COUNT})\s+(day|week|month|year)s?\b"
    rf"|\b(\d+)[- ](day|week|month)\b"
)
_GRAIN = re.compile(
    r"\b(?:per|by|each|every)\s+(?:calendar\s+)?(day|week|month|quarter|year)\b"
    r"|\b(day|week|month|quarter|year)[- ](?:by|over|on|to)[- ]\2\b|\bover time\b|\btrend\b"
)
_COMPARE = re.compile(r"\b(?:compar\w+|versus|vs|against|differ\w*|chang\w+)\b")
_EARLIER = re.compile(
    r"\b(?:the\s+)?(?:(?:a|one|the)\s+(year|month|quarter)\s+(?:earlier|before|ago|prior)|same\s+\w+\s+last\s+(year))\b"
)
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4}


@dataclass(frozen=True)
class Span:
    """Half-open: `start` is in, `end` is not."""

    start: date
    end: date
    unit: Unit


@dataclass
class When:
    spans: list[Span] = field(default_factory=list)  # two of them are a comparison
    grain: str = ""
    window: tuple[int, str] | None = None  # "the last 6 months", "60-day"
    window_is_name: bool = False  # "60-day": part of what a metric is called, not a period of the question


def read_times(text: str, today: date) -> tuple[When, str]:
    """`text` is lower case. Returns what was found and the text without it."""
    when = When()
    compared = bool(_COMPARE.search(text))

    def take_window(match: re.Match[str]) -> str:
        count, unit = match[1] or match[3], match[2] or match[4]
        when.window = (NUMBERS.get(count) or int(count), unit)
        when.window_is_name = match[1] is None
        return GAP

    def take_grain(match: re.Match[str]) -> str:
        when.grain = match[1] or match[2] or "month"
        return GAP

    text = _WINDOW.sub(take_window, text)
    text = _GRAIN.sub(take_grain, text)
    earlier = _EARLIER.search(text) if compared else None
    if earlier:
        text = text[: earlier.start()] + GAP + text[earlier.end() :]
    found = [match for match in _ATOM.finditer(text) if not _is_a_verb(match, text)]
    if found:
        when.spans = _relate(found, text, today, compared)
    if earlier:
        unit = earlier[1] or earlier[2]
        base = when.spans[0] if when.spans else _named("this", unit, today)
        when.spans = [_back(base, unit), base]
    for match in reversed(found):
        text = text[: match.start()] + GAP + text[match.end() :]
    return when, text


def _is_a_verb(match: re.Match[str], text: str) -> bool:
    lead = text[: match.start()].split()[-1:]
    return (
        match[0] == "may"
        and lead != []
        and lead[0] not in ("in", "since", "from", "to", "of", "and", "until")
    )


def _relate(found: list[re.Match[str]], text: str, today: date, compared: bool) -> list[Span]:
    years = [
        next((int(group) for group in match.groups()[2:] if group and re.fullmatch(r"20\d\d", group)), 0)
        for match in found
    ]
    known = next((year for year in reversed(years) if year), 0)
    spans = [_span(match, year or known, today) for match, year in zip(found, years, strict=True)]
    lead = text[: found[0].start()].split()[-2:]
    if len(spans) == 1:
        [span] = spans
        tomorrow = today + timedelta(days=1)
        if {"since", "from", "starting"} & set(lead):
            return [Span(span.start, tomorrow, "range")]
        if {"after"} & set(lead):
            return [Span(span.end, tomorrow, "range")]
        if {"until", "through"} & set(lead):
            return [Span(date(2000, 1, 1), span.end, "range")]
        if {"before"} & set(lead):
            return [Span(date(2000, 1, 1), span.start, "range")]
        return spans
    between = text[found[0].end() : found[1].start()].strip()
    ranged = {"since", "from", "between"} & set(lead) and between in (
        "to",
        "until",
        "till",
        "through",
        "and",
        "-",
        "–",
    )
    if ranged and not compared:
        return [Span(spans[0].start, spans[1].end, "range")]
    return sorted(spans[:2], key=lambda span: span.start)


def _span(match: re.Match[str], year: int, today: date) -> Span:
    if match["iso"]:
        day = date.fromisoformat(match["iso"])
        return Span(day, day + timedelta(days=1), "day")
    if match["now"]:
        day = today if match["now"] == "today" else today - timedelta(days=1)
        return Span(day, day + timedelta(days=1), "day")
    if match["rel"]:
        return _named(match["rel"], match["ru"], today)
    if match["yr"]:
        return Span(date(year, 1, 1), date(year + 1, 1, 1), "year")
    if quarter := int(match["q"] or 0) or _ORDINALS.get(match["oq"] or "", 0):
        month, months = 3 * quarter - 2, 3
    else:
        name = match["dm"] or match["md"] or match["mon"]
        month, months = 1 + next(i for i, full in enumerate(MONTHS) if full.startswith(name[:3])), 1
    if not year:
        year = today.year if (month <= today.month) else today.year - 1
    if day_of_month := match["dom"] or match["mdom"]:
        day = date(year, month, int(day_of_month))
        return Span(day, day + timedelta(days=1), "day")
    start = date(year, month, 1)
    return Span(start, add_months(start, months), "quarter" if months == 3 else "month")


def _named(which: str, unit: str, today: date) -> Span:
    months = {"month": 1, "quarter": 3, "year": 12}[unit]
    start = date(today.year, 1 + (today.month - 1) // months * months, 1)
    if which in ("last", "previous"):
        start = add_months(start, -months)
    return Span(
        start, add_months(start, months), "month" if months == 1 else "quarter" if months == 3 else "year"
    )


def _back(span: Span, unit: str) -> Span:
    months = {"month": 1, "quarter": 3, "year": 12}[unit]
    return Span(add_months(span.start, -months), add_months(span.end, -months), span.unit)


def add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    last = (date(year + (month + 1) // 12, (month + 1) % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month + 1, min(day.day, last))
