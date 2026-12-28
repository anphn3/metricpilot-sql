"""How to read a result: what each column is called, counts in, and means by its codes. For people and for charts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Literal, cast

from pydantic import BaseModel
from sqlglot import exp

from metricpilot.semantic.access import AccessView
from metricpilot.semantic.compiler import parse_fragment
from metricpilot.semantic.config import Column, Unit
from metricpilot.sql.resultset import Cell, ResultSet
from metricpilot.sql.verdict import Verdict

Grain = Literal["day", "month", "quarter", "year", "month_end"]

# The prompt asks for these endings. A governed metric brings its own unit.
_ENDINGS: Mapping[str, Unit] = {
    "usd": "usd", "pct": "percent", "percent": "percent", "days": "days", "min": "minutes", "minutes": "minutes",
    "months": "months",
}  # fmt: skip


class ColumnInfo(BaseModel):
    name: str
    label: str
    unit: Unit | None = None
    grain: Grain | None = None  # what one value of a time column stands for: 2026-10-01 is October, or Q4
    meanings: dict[str, str] = {}  # of the stored codes that occur


def describe_columns(result: ResultSet, verdict: Verdict, view: AccessView, sql: str) -> list[ColumnInfo]:
    kpis = {item.name: view.kpis[item.name] for item in verdict.metrics if item.name in view.kpis}
    numbers = [column.name for column in result.columns if column.kind == "number"]
    if (
        len(kpis) == 1 and len(numbers) == 1
    ):  # one metric, one number: that is it, whatever the column is called
        kpis = {numbers[0]: next(iter(kpis.values()))}
    sources = {item.name: item.sources for item in verdict.outputs}
    found: list[ColumnInfo] = []
    for column in result.columns:
        passed_on = _passed_on(view, sources.get(column.name, []))
        named = _heading(passed_on) if passed_on and passed_on.name == column.name else ""
        info = ColumnInfo(name=column.name, label=named or _spoken(column.name.split("_")))
        if column.kind == "number" and (kpi := kpis.get(column.name)):
            info.label, info.unit = kpi.label, kpi.unit
        elif column.kind == "number":
            *words, last = column.name.lower().split("_")
            if words and last in _ENDINGS:
                info.label, info.unit = named or _spoken(words), _ENDINGS[last]
            elif passed_on and passed_on.type in ("text", "date", "timestamp"):  # a count under its old name
                info.label = _spoken(column.name.split("_"))
        elif column.kind in ("date", "timestamp"):
            info.grain = _grain(sql, column.name, result.cells(column.name))
        else:
            info.meanings = _meanings(passed_on, result.cells(column.name))
        found.append(info)
    return found


def as_date(value: Cell) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _spoken(words: Sequence[str]) -> str:
    text = " ".join(words).strip()
    return text[:1].upper() + text[1:]


def _passed_on(view: AccessView, sources: Sequence[str]) -> Column | None:
    """The one physical column that a result column is made of."""
    if len(sources) != 1:
        return None
    table, _, name = sources[0].partition(".")
    return next((column for column in view.visible_columns(table) if column.name == name), None)


def _heading(column: Column) -> str:
    """`pat_nm` is called `Patient name` in the catalog. A flag is described by its value: "1 when it is closed"."""
    return "" if column.type == "flag" else column.description.split(";")[0]


def _meanings(declared: Column | None, values: Sequence[Cell]) -> dict[str, str]:
    """Only if the result hands on the stored codes unchanged."""
    present = {str(value) for value in values if value is not None}
    if declared is None or not present or not present <= declared.values.keys():
        return {}
    return {code: _in_words(code, declared.values[code]) for code in sorted(present)}


def _in_words(code: str, phrases: Sequence[str]) -> str:
    """The phrases are written for matching, all in lower case. An acronym that comes with a written-out form
    (EMEA: emea, europe) stays as it is."""
    if len(phrases) > 1 and phrases[0].upper() == code:
        return code
    return phrases[0][:1].upper() + phrases[0][1:]


def _grain(sql: str, column: str, values: Sequence[Cell]) -> Grain:
    """The query knows what it truncated to; the dates alone cannot tell April from the second quarter."""
    units = _truncated_to(sql, column)
    if len(units) == 1 and (unit := units.pop()) in ("month", "quarter", "year"):
        return cast(Grain, unit)
    days = [day for day in map(as_date, values) if day is not None]
    if days and not units and all(day.day == 1 for day in days):
        return "month"
    if days and all((day + timedelta(days=1)).day == 1 for day in days):
        return "month_end"
    return "day"


def _truncated_to(sql: str, column: str) -> set[str]:
    """Units of the date_trunc behind an output column, or of all of them if the column only passes one on."""
    tree = parse_fragment(sql)
    selected = tree.selects if isinstance(tree, exp.Query) else []
    named = [item for item in selected if item.alias_or_name == column]
    for place in (*named, tree):
        nodes = place.find_all(exp.TimestampTrunc, exp.DateTrunc)
        if units := {unit.name.lower() for node in nodes if (unit := node.args.get("unit")) is not None}:
            return units
    return set()
