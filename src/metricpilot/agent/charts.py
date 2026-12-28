"""Picks a chart from the shape of the result. Rules, not a model: the same rows always look the same."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from metricpilot.sql.resultset import ResultSet

ChartKind = Literal["kpi_card", "line", "bar", "grouped_bar", "table"]
MAX_BARS = 25
MAX_SERIES = 6
MAX_GROUPS = 16


class ChartSpec(BaseModel):
    kind: ChartKind  # a table can have an x and a y too: what its headline compares
    x: str | None = None
    y: str | None = None
    series: str | None = None
    reason: str


def recommend(result: ResultSet) -> ChartSpec:
    numbers = [column.name for column in result.columns if column.kind == "number"]
    times = [column.name for column in result.columns if column.kind in ("date", "timestamp")]
    labels = [column.name for column in result.columns if column.kind in ("text", "boolean")]
    rows = len(result.rows)

    def table(reason: str, x: str | None = None, y: str | None = None) -> ChartSpec:
        return ChartSpec(kind="table", x=x, y=y, reason=reason)

    def distinct(name: str) -> int:
        return len(set(result.cells(name)))

    if rows == 0:
        return table("There is nothing to draw.")
    if len({column.name for column in result.columns}) < len(result.columns):
        return table("Two columns have the same name.")
    if not numbers:
        return table("There is no number to draw.")
    if len(numbers) > 1:
        return table(f"{len(numbers)} number columns do not share one axis.")
    [y] = numbers
    if rows == 1:
        return ChartSpec(kind="kpi_card", y=y, x=next(iter([*times, *labels]), None), reason="One number.")
    if len(times) + len(labels) > 2 or len(times) > 1:
        return table("More than two columns to break it down by.")
    if result.truncated:
        return table("The result was cut at the row limit, and a chart would hide that.")

    if times:
        [x] = times
        series = labels[0] if labels else None
        if distinct(x) * (distinct(series) if series else 1) < rows:
            return table("Several rows for the same period.")
        if series and distinct(series) > MAX_SERIES:
            return table(f"{distinct(series)} lines in one chart cannot be told apart.")
        if distinct(x) > 2:
            return ChartSpec(kind="line", x=x, y=y, series=series, reason="A development over time.")
        if series:
            reason = "Two periods side by side for every group."
            return ChartSpec(kind="grouped_bar", x=series, y=y, series=x, reason=reason)
        return ChartSpec(kind="bar", x=x, y=y, reason="Two periods side by side.")
    if len(labels) == 1:
        if distinct(labels[0]) < rows:
            return table("Several rows for the same group.")
        if rows > MAX_BARS:
            return table(f"{rows} rows are easier to read as a table.", labels[0], y)
        return ChartSpec(kind="bar", x=labels[0], y=y, reason="One number for each group.")
    if len(labels) == 2:
        x, series = sorted(labels, key=distinct, reverse=True)
        if len(set(zip(result.cells(x), result.cells(series), strict=True))) < rows:
            return table("Several rows for the same pair of groups.")
        if distinct(x) > MAX_GROUPS or distinct(series) > MAX_SERIES:
            return table(
                f"{distinct(x)} groups times {distinct(series)} are easier to read as a table.", x, y
            )
        reason = "One number for each pair of groups."
        return ChartSpec(kind="grouped_bar", x=x, y=y, series=series, reason=reason)
    return table("No column to put on an axis.")
