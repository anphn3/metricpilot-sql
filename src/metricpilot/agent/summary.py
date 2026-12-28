"""The words around a result: a headline, what stands out, what to watch out for, and where the numbers come from.

Everything is computed from the rows and the verdict. The model never gets to state a number.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from pydantic import BaseModel
from sqlglot import exp

from metricpilot.agent.charts import ChartSpec
from metricpilot.agent.columns import ColumnInfo, Grain, as_date
from metricpilot.semantic.access import AccessView
from metricpilot.semantic.compiler import CANONICAL_DIALECT, parse_fragment
from metricpilot.semantic.config import Unit
from metricpilot.sql.resultset import Cell, ResultSet
from metricpilot.sql.verdict import FilterUse, OutputColumn, Rewrite, Verdict, Violation


class Caveat(BaseModel):
    code: str
    message: str


class LineageMetric(BaseModel):
    name: str
    label: str
    description: str
    filters: list[FilterUse]


class LineageTable(BaseModel):
    name: str
    label: str
    columns: list[str]


class Lineage(BaseModel):
    """Which definitions, tables, conditions and joins are behind the numbers, and what the guard changed."""

    metrics: list[LineageMetric]
    tables: list[LineageTable]
    outputs: list[OutputColumn]
    filters: list[FilterUse]
    joins: list[str]
    rewrites: list[Rewrite]


class Answer(BaseModel):
    headline: str
    points: list[str]
    caveats: list[Caveat]
    columns: list[ColumnInfo]
    chart: ChartSpec
    lineage: Lineage
    approach: str = ""  # the model's own sentence about what it measured


# -- numbers and periods in words ----------------------------------------------------------------------------------------

_AFTER: dict[Unit, str] = {"percent": "%", "days": " days", "minutes": " min", "months": " months"}
_MONTHS: dict[Grain, int] = {"month": 1, "quarter": 3, "year": 12}


def number(value: Cell, unit: Unit | None = None) -> str:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return "no value" if value is None else str(value)
    size = abs(value)
    if float(value).is_integer() or size >= 1000:
        digits = 0
    elif unit == "usd":
        digits = 2
    else:
        digits = 1 if size >= 10 or unit == "percent" else 2
    text = f"{size:,.{digits}f}"
    sign = "-" if value < 0 and text.strip("0.,") else ""
    if unit == "usd":
        return f"{sign}${text}"
    return f"{sign}{text}{_AFTER.get(unit, '') if unit else ''}"


def period(value: Cell, grain: Grain | None) -> str:
    """`Oct 2026`, `Q4 2026`, `2026`, `the end of Oct 2026` or `5 Oct 2026`."""
    day = as_date(value)
    if day is None:
        return "no date" if value is None else str(value)
    if grain == "year":
        return str(day.year)
    if grain == "quarter":
        return f"Q{(day.month + 2) // 3} {day.year}"
    if grain == "month":
        return f"{day:%b %Y}"
    if grain == "month_end":
        return f"the end of {day:%b %Y}"
    return f"{day.day} {day:%b %Y}"


def _when(value: Cell, grain: Grain | None) -> str:
    preposition = {"month_end": "at", "day": "on", None: "on"}.get(grain, "in")
    return f"{preposition} {period(value, grain)}"


# -- the answer ----------------------------------------------------------------------------------------------------------


def compose(
    result: ResultSet,
    verdict: Verdict,
    view: AccessView,
    columns: list[ColumnInfo],
    chart: ChartSpec,
    *,
    sql: str,
    approach: str = "",
) -> Answer:
    headline, points = _describe(result, {column.name: column for column in columns}, chart)
    return Answer(
        headline=headline,
        points=points,
        caveats=_caveats(result, verdict, view, columns),
        columns=columns,
        chart=chart,
        lineage=lineage(verdict, view, sql),
        approach=approach,
    )


@dataclass(frozen=True)
class _Mark:
    """One number of the chart, and what it is about."""

    x: Cell
    group: str  # everything else in the row, in words
    value: float


def _describe(result: ResultSet, about: dict[str, ColumnInfo], chart: ChartSpec) -> tuple[str, list[str]]:
    rows = len(result.rows)
    if rows == 0:
        return "No rows match this question.", []
    if chart.y is None:
        return f"{rows} row{'s' if rows > 1 else ''}.", []
    label, unit = about[chart.y].label, about[chart.y].unit
    names = [column.name for column in result.columns]
    y = names.index(chart.y)

    def words(row: list[Cell]) -> str:
        return ", ".join(
            _say(cell, about[name]) for name, cell in zip(names, row, strict=True) if name != chart.y
        )

    if chart.kind == "kpi_card":
        [only] = result.rows
        amount = number(only[y], unit)
        if chart.x and about[chart.x].grain and len(names) == 2:
            return f"{label} {_when(only[names.index(chart.x)], about[chart.x].grain)}: {amount}", []
        group = words(only)
        return f"{label} for {group}: {amount}" if group else f"{label}: {amount}", []

    assert chart.x is not None
    x, grain = names.index(chart.x), about[chart.x].grain
    marks = [
        _Mark(row[x], words(row), float(value))
        for row in result.rows
        if isinstance(value := row[y], int | float)
    ]
    withheld = sum(isinstance(row[y], str) for row in result.rows)
    points = [f"{withheld} of {rows} values {'is' if withheld == 1 else 'are'} withheld."] if withheld else []
    if not marks:
        return f"{label}: every value is withheld.", points
    of_shown = (
        f", of the {len(marks)} values shown" if withheld else ""
    )  # a hidden one may be higher or lower
    high, low = max(marks, key=lambda mark: mark.value), min(marks, key=lambda mark: mark.value)

    if grain and chart.series is None:
        first, last = min(marks, key=lambda mark: str(mark.x)), max(marks, key=lambda mark: str(mark.x))
        headline = f"{label}: {number(last.value, unit)} {_when(last.x, grain)}"
        if last is not first:
            headline += f", {_change(first.value, last.value, unit)} {period(first.x, grain)}"
        if chart.kind == "line":
            top = f"Highest {_when(high.x, grain)} ({number(high.value, unit)})"
            points.insert(0, f"{top}, lowest {_when(low.x, grain)} ({number(low.value, unit)}){of_shown}.")
        return f"{headline}.", points
    headline = f"{label}: highest for {high.group} at {number(high.value, unit)}"
    if high.value > low.value:
        headline += f", lowest for {low.group} at {number(low.value, unit)}"
    return f"{headline}{of_shown}.", points


def _say(cell: Cell, column: ColumnInfo) -> str:
    if column.grain:
        return period(cell, column.grain)
    return "no value" if cell is None else column.meanings.get(str(cell), str(cell))


def _change(before: float, after: float, unit: Unit | None) -> str:
    difference = after - before
    if difference == 0:
        return "unchanged from"
    direction = "up" if difference > 0 else "down"
    if unit == "percent":
        return f"{direction} {number(abs(difference))} points from"
    if unit in ("days", "minutes", "months") or before <= 0:
        return f"{direction} {number(abs(difference), unit)} from"
    return f"{direction} {number(abs(100 * difference / before), 'percent')} from"


# -- what to watch out for -----------------------------------------------------------------------------------------------


def _caveats(
    result: ResultSet, verdict: Verdict, view: AccessView, columns: list[ColumnInfo]
) -> list[Caveat]:
    found = [Caveat(code=item.code, message=_for_the_reader(item, verdict, view)) for item in verdict.advice]
    as_of = view.tenant.warehouse.as_of
    if running := next(filter(None, (_running(result, column, as_of) for column in columns)), None):
        message = f"{running} is not over yet: the data ends on {period(as_of.isoformat(), 'day')}."
        found.append(Caveat(code="running_period", message=message))
    if result.truncated:
        message = f"Only the first {len(result.rows)} rows are here. There may be more."
        found.append(Caveat(code="row_limit", message=message))
    note = result.suppression
    if note and note.applied:
        message = f"Numbers about fewer than {note.threshold} {note.label} are withheld."
        if note.complementary_cells:
            message += " Some larger ones are too, because the total would give the small ones away."
        found.append(Caveat(code="k_anonymity", message=message))
    if verdict.revealed:
        message = (
            "Restricted columns and small groups were readable for this query. Handle the result accordingly."
        )
        found.append(Caveat(code="revealed", message=message))
    for metric in verdict.metrics:
        if metric.name in view.kpis:
            found += [Caveat(code="definition", message=text) for text in view.kpis[metric.name].caveats]
    return found


def _for_the_reader(item: Violation, verdict: Verdict, view: AccessView) -> str:
    """Advice tells the model how to write the query. The reader has the numbers already and needs to know their flaw."""
    kind, _, rule = item.code.partition(":")
    if kind == "missing_filter":
        uses = [use for use in verdict.table_filters if use.table == item.subject]
    else:
        uses = [use for metric in verdict.metrics if metric.name == item.subject for use in metric.filters]
    if use := next((use for use in uses if use.id == rule), None):
        return f"The usual condition `{use.sql}` is not in this query: {use.reason}."
    if kind == "aggregation_rule" and (table := view.tables.get(item.subject or "")):
        reason = next(known.reason for known in table.aggregation_rules if known.id == rule)
        return f"{table.label}: {reason}. This query does not take that into account."
    if kind == "metric_measure" and (kpi := view.kpis.get(item.subject or "")):
        return f"{kpi.label} is defined differently from how this query calculates it."
    return item.message


def _running(result: ResultSet, column: ColumnInfo, as_of: date) -> str | None:
    """The last quarter looks like a slump when a month of it is still missing."""
    length = _MONTHS.get(column.grain) if column.grain else None
    days = [day for day in map(as_date, result.cells(column.name)) if day is not None] if length else []
    if not days or length is None:
        return None
    months = max(days).year * 12 + max(days).month - 1 + length
    end = date(months // 12, months % 12 + 1, 1)
    return period(max(days).isoformat(), column.grain) if end > as_of + timedelta(days=1) else None


# -- where the numbers come from -----------------------------------------------------------------------------------------


def lineage(verdict: Verdict, view: AccessView, sql: str) -> Lineage:
    columns: dict[str, list[str]] = {}
    for name in verdict.columns:
        table, _, column = name.partition(".")
        columns.setdefault(table, []).append(column)
    joins: list[str] = []
    for join in parse_fragment(sql).find_all(exp.Join):
        if join.args.get("on"):
            source = join.this.alias_or_name
            joins.append(f"{source}: {join.args['on'].sql(CANONICAL_DIALECT)}")
    return Lineage(
        metrics=[
            LineageMetric(
                name=item.name,
                label=item.label,
                description=view.kpis[item.name].description if item.name in view.kpis else "",
                filters=item.filters,
            )
            for item in verdict.metrics
        ],
        tables=[
            LineageTable(name=name, label=view.tables[name].label, columns=columns.get(name, []))
            for name in verdict.tables
        ],
        outputs=verdict.outputs,
        filters=verdict.table_filters,
        joins=list(dict.fromkeys(joins)),
        rewrites=verdict.rewrites,
    )
