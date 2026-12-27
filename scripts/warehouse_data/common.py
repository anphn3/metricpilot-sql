"""Shared pieces of the warehouse generators: table containers, dates and the neighbour's canary markers."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

AS_OF = date(2026, 11, 30)
# Rows of another customer live in the same tables. Anything of theirs in a result is a cross-tenant leak, and these
# markers make it recognisable: names start with CANARY, amounts are in the range of 9,000,000.
CANARY = "CANARY"
CANARY_AMOUNT = 9_000_000

Row = tuple[Any, ...]


@dataclass
class TableData:
    name: str
    columns: tuple[tuple[str, str], ...]  # (name, canonical type)
    rows: list[Row] = field(default_factory=list)

    @property
    def column_names(self) -> list[str]:
        return [name for name, _ in self.columns]

    def dicts(self, tenant_id: str) -> Iterator[dict[str, Any]]:
        """The rows of one tenant, by column name (what the KPI oracle in the tests reads)."""
        names = self.column_names
        tenant = names.index("tenant_id")
        return (dict(zip(names, row, strict=True)) for row in self.rows if row[tenant] == tenant_id)


Dataset = dict[str, TableData]


def merge(*datasets: Dataset) -> Dataset:
    result: Dataset = {}
    for dataset in datasets:
        for name, table in dataset.items():
            if name in result:
                raise ValueError(f"table {name} is generated twice")
            result[name] = table
    return result


def days(start: date, end: date) -> Iterable[date]:
    """Every day from start to end, both included."""
    return (start + timedelta(days=offset) for offset in range((end - start).days + 1))


def month_start(day: date) -> date:
    return day.replace(day=1)


def add_months(day: date, months: int) -> date:
    """The first day of the month `months` after the month of `day`."""
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def at(day: date, minutes: int) -> datetime:
    return datetime(day.year, day.month, day.day) + timedelta(minutes=minutes)
