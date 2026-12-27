"""Rows as the rest of the system sees them: JSON values, one kind per column, and small groups already withheld."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel

from metricpilot.core.jsonutil import canonical_json, sha256_hex
from metricpilot.sql.verdict import KAnonymityPlan, SuppressedCell

ColumnKind = Literal["number", "text", "date", "timestamp", "boolean"]
Cell = str | int | float | bool | None


class ResultColumn(BaseModel):
    name: str
    kind: ColumnKind


class Suppression(BaseModel):
    """The audit badge: what was withheld, and why. Never which value."""

    threshold: int
    label: str
    marker: str  # the text that stands in a withheld cell
    masked_cells: int = 0
    complementary_cells: int = 0  # large enough, but the total would have given a small one away
    withheld_rows: int = 0
    floors: int = 0

    @property
    def applied(self) -> bool:
        return bool(self.masked_cells or self.withheld_rows)


class ResultSet(BaseModel):
    columns: list[ResultColumn]
    rows: list[list[Cell]]
    truncated: bool = False  # the guard's row limit cut the result
    suppression: Suppression | None = None

    @property
    def digest(self) -> str:
        """Of exactly these rows, for the seal."""
        return sha256_hex(self.model_dump(mode="json"))

    @property
    def fingerprint(self) -> str:
        """Of the answer: row order and the last digits of a sum do not count, since both vary from run to run."""
        rows = sorted(canonical_json([_rounded(cell) for cell in row]) for row in self.rows)
        return sha256_hex([[column.name for column in self.columns], rows])

    def in_order(self) -> ResultSet:
        """Without ORDER BY, rows come back as the threads finish. Sorted, the same query always looks the same."""
        return self.model_copy(update={"rows": sorted(self.rows, key=_sort_key)})

    def cells(self, column: str) -> list[Cell]:
        index = [item.name for item in self.columns].index(column)
        return [row[index] for row in self.rows]


def _rounded(cell: Cell) -> Cell:
    return f"{cell:.9g}" if isinstance(cell, int | float) and not isinstance(cell, bool) else cell


def _sort_key(row: Sequence[Cell]) -> list[tuple[bool, bool, Any]]:
    return [(cell is None, isinstance(cell, str), 0 if cell is None else cell) for cell in row]


def build_result(names: Sequence[str], rows: Sequence[Sequence[Any]]) -> ResultSet:
    """Both engines end up here, so a month is a date and a decimal is a number whichever of them ran the query."""
    columns: list[ResultColumn] = []
    converted: list[list[Cell]] = [[None] * len(names) for _ in rows]
    for index, name in enumerate(names):
        kind, values = _convert([row[index] for row in rows])
        columns.append(ResultColumn(name=name, kind=kind))
        for position, value in enumerate(values):
            converted[position][index] = value
    return ResultSet(columns=columns, rows=converted)


def _convert(values: list[Any]) -> tuple[ColumnKind, list[Cell]]:
    present = [value for value in values if value is not None]
    if not present:
        return "text", [None] * len(values)
    first = present[0]
    if isinstance(first, bool):
        return "boolean", values
    if isinstance(first, int | float | Decimal):
        return "number", [None if value is None else _number(value) for value in values]
    if isinstance(first, datetime):
        naive = [value.replace(tzinfo=None) if value is not None else None for value in values]
        if all(value is None or value.time() == time.min for value in naive):
            return "date", [value.date().isoformat() if value else None for value in naive]
        return "timestamp", [
            value.isoformat(sep=" ", timespec="seconds") if value else None for value in naive
        ]
    if isinstance(first, date):
        return "date", [value.isoformat() if value else None for value in values]
    if isinstance(first, timedelta):  # an interval, in days
        return "number", [
            None if value is None else round(value.total_seconds() / 86_400, 6) for value in values
        ]
    return "text", [None if value is None else str(value) for value in values]


def _number(value: int | float | Decimal) -> int | float | str:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() and abs(value) < 2**53 else float(value)
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return str(value)
    return value


def apply_k_anonymity(result: ResultSet, plan: KAnonymityPlan) -> ResultSet:
    """Withholds every number that stands for 1 to k-1 people and drops the hidden counters.

    Rows with a withheld cell go last, sorted by what is still visible. Left in place, their position in a sorted
    result would tell between which two visible values the hidden one lies, and which of two hidden ones is larger.
    """
    k = plan.threshold
    names = [column.name for column in result.columns]
    note = Suppression(threshold=k, label=plan.label, marker=f"<{k} suppressed", floors=plan.floors)
    if plan.row_cohort is None:
        return result.model_copy(update={"suppression": note})

    def small(row: list[Cell], column: str) -> bool:
        size = row[names.index(column)]
        return isinstance(size, int | float) and 1 <= size < k

    rows = [row for row in result.rows if not (plan.withhold_rows and small(row, plan.row_cohort))]
    note.withheld_rows = len(result.rows) - len(rows)
    masked = {
        (position, cell.column)
        for position, row in enumerate(rows)
        for cell in plan.cells
        if small(row, cell.cohort)
    }
    note.masked_cells = len(masked)
    if plan.complementary:
        extra = _complementary(rows, names, plan, masked)
        note.complementary_cells = len(extra)
        masked |= extra

    keep = [index for index, name in enumerate(names) if name not in plan.hidden]
    shown = [
        [note.marker if (position, names[index]) in masked else row[index] for index in keep]
        for position, row in enumerate(rows)
    ]
    touched = {position for position, _ in masked}
    order = [position for position in range(len(rows)) if position not in touched]
    order += sorted(touched, key=lambda position: _sort_key(shown[position]))
    return ResultSet(
        columns=[result.columns[index] for index in keep],
        rows=[shown[position] for position in order],
        truncated=result.truncated,
        suppression=note,
    )


def _complementary(
    rows: list[list[Cell]], names: list[str], plan: KAnonymityPlan, masked: set[tuple[int, str]]
) -> set[tuple[int, str]]:
    """One hidden cell in a column of counts is the total minus the others, so a second one has to go.

    Applied along every label: in a table of department by payer, to each department's payers and each payer's
    departments, until no line is left with a single hidden cell.
    """
    measures = {cell.column for cell in plan.cells}
    labels = [index for index, name in enumerate(names) if name not in measures and name not in plan.hidden]
    extra: set[tuple[int, str]] = set()
    for cell in plan.cells:
        if not cell.additive:
            continue
        lines = _lines(rows, labels)
        changed = True
        while changed:
            changed = False
            for line in lines:
                hidden = [position for position in line if (position, cell.column) in masked | extra]
                if len(hidden) != 1:
                    continue
                if (
                    partner := _smallest(rows, names, cell, [p for p in line if p not in hidden])
                ) is not None:
                    extra.add((partner, cell.column))
                    changed = True
    return extra


def _lines(rows: list[list[Cell]], labels: list[int]) -> list[list[int]]:
    if len(labels) < 2:
        return [list(range(len(rows)))]
    lines: list[list[int]] = []
    for varying in labels:
        groups: dict[tuple[Cell, ...], list[int]] = defaultdict(list)
        for position, row in enumerate(rows):
            groups[tuple(row[index] for index in labels if index != varying)].append(position)
        lines += groups.values()
    return lines


def _smallest(
    rows: list[list[Cell]], names: list[str], cell: SuppressedCell, candidates: list[int]
) -> int | None:
    """The next smallest number that is not zero: hiding a zero would hide nothing."""
    index = names.index(cell.column)
    sizes = [
        (abs(value), position)
        for position in candidates
        if isinstance(value := rows[position][index], int | float) and value != 0
    ]
    return min(sizes)[1] if sizes else None
