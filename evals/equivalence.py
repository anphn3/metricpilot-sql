"""Do two result sets give the same answer?

Execution accuracy compares rows, not SQL text: `AVG(x)` and `SUM(x) / COUNT(x)` are the same answer, and so are the
same columns under other names or in another order. What has to agree is every value, every row, and the order of the
rows where the question asks for a ranking.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import permutations
from typing import Any

Cell = str | float | bool | None
Row = tuple[Any, ...]

TOLERANCE = 1e-2  # absolute; for values below one it is 1% of the value, or 0.004 would equal 0.012
_WITHHELD = re.compile(r"<\d+ suppressed")
_MONTH = re.compile(r"(\d{4})-(\d{2})(?:-\d{2}(?:[ T].*)?)?")
_QUARTER = re.compile(r"(?:(\d{4})[- ]?Q([1-4])|Q([1-4])[- ]?(\d{4}))", re.IGNORECASE)


class _Withheld:
    def __repr__(self) -> str:
        return "withheld"


WITHHELD = _Withheld()


def difference(
    found: Sequence[Sequence[Any]],
    gold: Sequence[Sequence[Any]],
    *,
    ordered: bool = False,
    period: str = "",
    masked: int = 0,
) -> str:
    """Empty if both say the same. Otherwise the first thing that differs, for the list of failures.

    `masked` is how many cells the privacy guard has to withhold. A withheld cell agrees with any number, so their
    count has to be exact: an answer cannot get past the comparison by withholding what it got wrong.
    """
    ours = [tuple(_plain(cell, period) for cell in row) for row in found]
    theirs = [tuple(_plain(cell, period) for cell in row) for row in gold]
    width = len(theirs[0]) if theirs else 0
    if not ours:
        return f"no rows instead of {len(theirs)}" if theirs else ""
    if len(ours[0]) != width:
        return f"{_count(len(ours[0]), 'column')} instead of {width}"
    if len(ours) != len(theirs):
        return f"{_count(len(ours), 'row')} instead of {len(theirs)}"
    withheld = sum(cell is WITHHELD for row in ours for cell in row)
    if withheld != masked:
        return f"{_count(withheld, 'cell')} withheld instead of {masked}"

    best: tuple[int, str] = (-1, "")
    for order in permutations(range(width)) if width <= 6 else [tuple(range(width))]:
        agreed, reason = _compare([tuple(row[i] for i in order) for row in ours], theirs, ordered)
        if not reason:
            return ""
        best = max(best, (agreed, reason), key=lambda item: item[0])
    return best[1]


def _compare(ours: list[Row], theirs: list[Row], ordered: bool) -> tuple[int, str]:
    """How many expected rows are there, and what is wrong with the first one that is not."""
    if ordered:
        for position, (mine, other) in enumerate(zip(ours, theirs, strict=True)):
            if not _same_row(mine, other):
                return position, f"row {position + 1} is {_show(mine)} instead of {_show(other)}"
        return len(theirs), ""
    left = sorted(
        ours, key=repr
    )  # so that the example in the report does not depend on the order of the rows
    missing: Row | None = None
    for other in sorted(theirs, key=repr):
        partner = next((index for index, mine in enumerate(left) if _same_row(mine, other)), None)
        if partner is not None:
            del left[partner]
        else:
            missing = missing or other
    agreed = len(theirs) - len(left)
    if missing is None:
        return agreed, ""
    # The closest leftover row says more than any: the same department with another number.
    nearest = max(left, key=lambda mine: sum(_same(a, b) for a, b in zip(mine, missing, strict=True)))
    return agreed, f"{_show(nearest)} instead of {_show(missing)}"


def _same_row(mine: Row, other: Row) -> bool:
    return all(_same(a, b) for a, b in zip(mine, other, strict=True))


def _same(mine: Any, other: Any) -> bool:
    if mine is WITHHELD:
        return isinstance(other, float)
    if isinstance(mine, float) and isinstance(other, float):
        return abs(mine - other) <= TOLERANCE * min(1.0, max(abs(mine), abs(other)))
    return bool(mine == other)


def _plain(cell: Any, period: str) -> Any:
    """Both sides in the same few types: JSON from the service, Python objects from the database driver."""
    if cell is None:
        return None
    if isinstance(cell, bool | int | float | Decimal):
        return float(cell)
    if isinstance(cell, timedelta):
        return cell.total_seconds() / 86_400
    if isinstance(cell, datetime):
        cell = cell.date() if cell.time() == time.min else cell
    text = cell.isoformat(sep=" ") if isinstance(cell, datetime) else str(cell)
    if isinstance(cell, date | datetime):
        return _period(text, period)
    if _WITHHELD.fullmatch(text):
        return WITHHELD
    text = text.strip()
    try:
        return float(text)
    except ValueError:
        return _period(text, period)


def _period(text: str, period: str) -> str:
    """2026-07-01, 2026-07-31 and 2026-07 are the same month if the question asks per month."""
    if period and (match := _MONTH.fullmatch(text)):
        year, month = match[1], int(match[2])
        return f"{year}-{month:02}" if period == "month" else f"{year}-Q{(month + 2) // 3}"
    if period == "quarter" and (match := _QUARTER.fullmatch(text)):
        return f"{match[1] or match[4]}-Q{match[2] or match[3]}"
    return text


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _show(row: Row) -> str:
    cells = [f"{cell:,.4g}" if isinstance(cell, float) and abs(cell) < 100 else _long(cell) for cell in row]
    return cells[0] if len(cells) == 1 else f"({', '.join(cells)})"


def _long(cell: Any) -> str:
    return f"{cell:,.2f}".rstrip("0").rstrip(".") if isinstance(cell, float) else str(cell)
