"""From what was understood to SQL.

With a metric on the page the model starts from its definition and changes that: a breakdown, a condition, another
day. Everything it needs for that is in the prompt. Without one it puts a query together from the tables, with their
filters and rules if the page has any.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, timedelta
from typing import cast

import sqlglot
from sqlglot import exp

from metricpilot.llm.mock.lexicon import stems
from metricpilot.llm.mock.page import Breakdown, Column, Metric, Page, Table, short_name
from metricpilot.llm.mock.question import Condition, Reading
from metricpilot.llm.mock.times import Span, add_months


class CannotWrite(Exception):
    """The reason, for the person who asked."""


def write(page: Page, reading: Reading, *, guess: int = 0) -> str:
    """`guess` counts how often a made-up code found nothing."""
    if reading.metric is not None:
        return _pretty(_Definition(page, reading, reading.metric).write())
    return _pretty(sqlglot.parse_one(_Assembly(page, reading, guess).write(), read="postgres"))


def _pretty(tree: exp.Expr) -> str:
    return tree.sql("postgres", pretty=True)


def _expression(sql: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read="postgres")


def _alias(text: str) -> str:
    return re.sub(r"\W+", "_", text.strip().lower()).strip("_") or "value"


def _day(day: date) -> str:
    return f"DATE '{day}'"


def _test(reference: str, condition: Condition, codes: Sequence[str]) -> str:
    quoted = [code if condition.column.type in ("integer", "bigint") else f"'{code}'" for code in codes]
    if len(quoted) == 1:
        return f"{reference} {'<>' if condition.negated else '='} {quoted[0]}"
    return f"{reference} {'NOT IN' if condition.negated else 'IN'} ({', '.join(quoted)})"


def _within(column: str, spans: Sequence[Span]) -> str:
    tests = [f"{column} >= {_day(span.start)} AND {column} < {_day(span.end)}" for span in spans]
    if len(spans) == 2 and spans[0].end == spans[1].start:
        return f"{column} >= {_day(spans[0].start)} AND {column} < {_day(spans[1].end)}"
    return tests[0] if len(tests) == 1 else "(" + " OR ".join(f"({test})" for test in tests) + ")"


def _spans(reading: Reading, today: date) -> list[Span]:
    if reading.when.window and not reading.when.window_is_name and not reading.when.spans:
        count, unit = reading.when.window
        if unit in ("day", "week"):
            start = today - timedelta(days=count * (7 if unit == "week" else 1))
        else:
            start = add_months(today, -count * (12 if unit == "year" else 1))
        return [Span(start + timedelta(days=1), today + timedelta(days=1), "range")]
    return reading.when.spans


def _bucket(reading: Reading, spans: Sequence[Span]) -> str:
    """The unit of the period column, or nothing when the question is about one period only."""
    if reading.when.grain:
        return reading.when.grain
    return spans[0].unit if len(spans) == 2 else ""


# -- from a definition ---------------------------------------------------------------------------------------------------


class _Definition:
    def __init__(self, page: Page, reading: Reading, metric: Metric) -> None:
        self.page, self.reading, self.metric = page, reading, metric
        self.tree = cast(exp.Select, _expression(metric.sql))
        self.aliases = {
            source.name: source.alias_or_name
            for source in [
                self.tree.args["from_"].this,
                *(join.this for join in self.tree.args.get("joins") or []),
            ]
            if isinstance(source, exp.Table) and source.name in page.tables
        }

    def write(self) -> exp.Select:
        value = self.tree.selects[-1]
        keep = not self.reading.breakdowns and not self.reading.one_number
        keys = [item.unalias() for item in self.tree.selects[:-1]] if keep else []
        shown = list(self.tree.selects[:-1]) if keep else []
        for breakdown in self.reading.breakdowns:
            key = _expression(self._refer(breakdown))
            keys.append(key)
            label = breakdown.name if isinstance(breakdown, Breakdown) else breakdown.label
            shown.append(exp.alias_(key.copy(), _alias(label)))
        for condition in self.reading.conditions:
            self.tree.where(_test(self._refer(condition.column), condition, condition.codes), copy=False)
        spent = self._parameters()
        period = self._state(spent) if self.metric.state else self._event(spent)
        if period is not None:
            keys.insert(0, period)
            shown.insert(0, exp.alias_(period.copy(), "period"))
        self.tree.set("expressions", [*shown, value])
        self.tree.set("group", exp.Group(expressions=[key.copy() for key in keys]) if keys else None)
        self.tree.set("order", None)
        if self.reading.order and self.reading.breakdowns:
            self.tree.order_by(f"{value.alias} {self.reading.order} NULLS LAST", copy=False)
            if self.reading.limit:
                self.tree.limit(self.reading.limit, copy=False)
        elif keys:
            self.tree.order_by(*[key.copy() for key in keys], copy=False)
        return self.tree

    def _refer(self, what: Breakdown | Column) -> str:
        if isinstance(what, Breakdown):
            if what.join:
                self._join(what.join)
            return what.sql
        if what.table not in self.aliases:
            paths = [path for name in self.aliases if (path := self.page.path(name, what.table))]
            if not paths:
                raise CannotWrite(
                    f"{self.metric.label} cannot be split or restricted by {what.label.lower()}."
                )
            for step in min(paths, key=len):
                if step.one in self.aliases:
                    continue
                alias = short_name(step.one, list(self.aliases.values()))
                condition = step.condition.replace(f"{step.many}.", f"{self.aliases[step.many]}.")
                self.aliases[step.one] = alias
                self._join(f"JOIN {step.one} AS {alias} ON {condition.replace(f'{step.one}.', f'{alias}.')}")
        return f"{self.aliases[what.table]}.{what.name}"

    def _join(self, text: str) -> None:
        [join] = cast(exp.Select, _expression(f"SELECT 1 FROM x {text}")).args["joins"]
        if all(join.this != other.this for other in self.tree.args.get("joins") or []):
            self.tree.append("joins", join)

    def _parameters(self) -> bool:
        """A window in the question is a parameter of the metric if the metric has one in that unit."""
        if not self.reading.when.window:
            return False
        count, unit = self.reading.when.window
        if unit == "year":
            count, unit = 12 * count, "month"
        for parameter in self.metric.parameters:
            if unit in parameter.meaning.lower():
                for literal in list(self.tree.find_all(exp.Literal)):
                    around = literal.parent
                    scales = isinstance(around, exp.Mul) and around.find(exp.Interval) is not None
                    compares = isinstance(around, exp.Predicate) and isinstance(around.this, exp.Column)
                    if literal.name == f"{parameter.default:g}" and (scales or compares):
                        literal.replace(exp.Literal.number(count))
                return True
        return False

    def _event(self, spent: bool) -> exp.Expr | None:
        spans = [] if spent and not self.reading.when.spans else _spans(self.reading, self.page.today)
        if spans:
            self.tree.where(_within(self.metric.time_column, spans), copy=False)
        bucket = _bucket(self.reading, spans)
        return _expression(f"DATE_TRUNC('{bucket}', {self.metric.time_column})") if bucket else None

    def _state(self, spent: bool) -> exp.Expr | None:
        """The metric holds the day it describes as a date, so another day is another date."""
        today = self.page.today
        spans = [] if spent and not self.reading.when.spans else _spans(self.reading, today)
        series = bool(self.reading.when.grain) or any(span.unit == "range" for span in spans)
        if series:
            start, end = (
                (spans[0].start, spans[0].end) if spans else (add_months(today, -11).replace(day=1), today)
            )
            days = _last_days(start, min(end, today + timedelta(days=1)), self.reading.when.grain or "month")
        else:
            days = [min(span.end - timedelta(days=1), today) for span in spans] or [today]
        marks = [
            cast_
            for cast_ in self.tree.find_all(exp.Cast)
            if isinstance(cast_.this, exp.Literal) and cast_.this.name == today.isoformat()
        ]
        if len(days) == 1:
            for mark in marks:
                mark.replace(_expression(_day(days[0])))
            return None
        if not self.metric.time_column or not days:
            raise CannotWrite(f"{self.metric.label} is defined for one day at a time, not as a development.")
        listed = f"{self.metric.time_column} IN ({', '.join(_day(day) for day in days)})"
        for mark in marks:
            if isinstance(mark.parent, exp.EQ):
                mark.parent.replace(_expression(listed))
        return _expression(self.metric.time_column)


def _last_days(start: date, end: date, grain: str) -> list[date]:
    step = {"quarter": 3, "year": 12}.get(grain, 1)
    days: list[date] = []
    month = start.replace(day=1)
    while (after := add_months(month, 1)) <= end:
        if month.month % step == 0:
            days.append(after - timedelta(days=1))
        month = after
    return days


# -- from tables ---------------------------------------------------------------------------------------------------------


class _Assembly:
    """One base table whose rows are counted or added up, and joins that never multiply them."""

    def __init__(self, page: Page, reading: Reading, guess: int) -> None:
        self.page, self.reading, self.guess = page, reading, guess
        self.aliases: dict[str, str] = {}
        self.joins: list[str] = []
        self.used: dict[str, set[str]] = {}
        self.where: list[str] = []

    def write(self) -> str:
        reading = self.reading
        if reading.more_than is not None and reading.entity is not None:
            return self._groups(reading.entity)
        base = self._base()
        self.aliases[base.name] = short_name(base.name, [])
        value, name = self._value(base)
        shown = [
            (self._refer(item), _alias(item.label)) for item in reading.breakdowns if isinstance(item, Column)
        ]
        return self._assemble(base, shown, f"{value} AS {name}", name)

    def _base(self) -> Table:
        reading, tables = self.reading, self.page.tables
        if reading.textbook:
            first = re.findall(r"\{([^}]+)\}", reading.textbook)[0]
            return tables[self._concept(first).table]
        if reading.measure is not None:
            return tables[reading.measure.table]
        if reading.entity is None:
            raise CannotWrite("The question does not say what to count or add up.")
        base = reading.entity
        needed = [item for item in reading.breakdowns if isinstance(item, Column)]
        for column in [*needed, *(condition.column for condition in reading.conditions)]:
            if (
                self.page.path(base.name, column.table) is None
                and self.page.path(column.table, base.name) is not None
            ):
                base = tables[
                    column.table
                ]  # patients with a diagnosis: start from the diagnoses, count the patients
        return base

    def _value(self, base: Table) -> tuple[str, str]:
        reading = self.reading
        if reading.textbook:
            percent = "_pct" if "100.0 *" in reading.textbook else ""
            return self._textbook(base), _alias(reading.title) + percent
        if reading.measure is not None:
            return self._measure(base, reading.measure)
        assert reading.entity is not None
        name = _alias(reading.entity.label)
        if reading.function == "SHARE":
            part = [item for item in reading.conditions if not item.about_all] or reading.conditions
            tests = [_test(self._refer(item.column), item, self._codes(item)) for item in part]
            if not tests:
                raise CannotWrite("The question does not say which part it wants the share of.")
            case = f"SUM(CASE WHEN {' AND '.join(tests)} THEN 1 ELSE 0 END)"
            return f"100.0 * {case} / NULLIF(COUNT(*), 0)", f"share_of_{name}_pct"
        if base is not reading.entity:
            return f"COUNT(DISTINCT {self._refer(reading.entity.columns[reading.entity.id])})", name
        return "COUNT(*)", name

    def _measure(self, base: Table, column: Column) -> tuple[str, str]:
        amount = self._refer(column)
        if column.name.endswith("_cents") or "hundredths" in column.meaning:
            amount = f"{amount} / 100.0"
        for when, use in base.rules:
            if column.name in when:
                amount = f"{amount}{self._in_one_currency(base, use)}"
        in_dollars = "usd" in column.name.split("_") or "USD" in column.meaning or "usd_" in amount
        name = _alias(column.label) + ("_usd" if in_dollars else "")
        if self.reading.function == "MEDIAN":
            return f"PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY {amount})", f"median_{name}"
        prefix = {"AVG": "average_", "MAX": "highest_", "MIN": "lowest_"}.get(self.reading.function, "")
        return f"{self.reading.function}({amount})", f"{prefix}{name}"

    def _in_one_currency(self, base: Table, use: Sequence[str]) -> str:
        """A rule asks for the currency: find the join that uses it, and the rate on the other side."""
        for join in self.page.joins:
            if join.many == base.name and any(f"{base.name}.{name} " in join.condition for name in use):
                rate = next((c for c in self.page.tables[join.one].columns.values() if c.numeric), None)
                if rate is not None:
                    return f" * {self._refer(rate)}"
        return ""

    def _textbook(self, base: Table) -> str:
        def fill(match: re.Match[str]) -> str:
            column = self._concept(match[3] or match[4])
            if self.page.path(base.name, column.table) is not None:
                reference = self._refer(column)
                money = " / 100.0" if column.name.endswith("_cents") else ""
                return (
                    f"{match[1]}({match[2] or ''}{reference}{money})" if match[1] else f"{reference}{money}"
                )
            if match[1]:  # its rows do not belong to rows of the base table, so it is added up on its own
                return f"(SELECT {match[1]}({match[2] or ''}{column.name}) FROM {column.table})"
            raise CannotWrite("The columns for this do not fit together.")

        return re.sub(r"(SUM|COUNT)\((DISTINCT )?\{([^}]+)\}\)|\{([^}]+)\}", fill, self.reading.textbook)

    def _concept(self, words: str) -> Column:
        about, _, name = words.rpartition("|")
        wanted = set(stems(name))
        fitting = [
            column
            for column in self.page.columns()
            if any(wanted <= set(phrase) for phrase in column.phrases)
            and (not about or stems(about) in self.page.tables[column.table].phrases)
        ]
        if not fitting:
            raise CannotWrite(f"There is no column for {name}.")
        return min(fitting, key=lambda column: (column.table not in self.aliases, len(column.phrases[0])))

    def _refer(self, column: Column) -> str:
        if column.table not in self.aliases:
            root = next(iter(self.aliases))
            path = self.page.path(root, column.table)
            if path is None:
                raise CannotWrite(f"Nothing connects {column.label.lower()} to the rest of the question.")
            for step in path:
                if step.one not in self.aliases:
                    self.aliases[step.one] = short_name(step.one, list(self.aliases.values()))
                    condition = step.condition
                    for name in (step.many, step.one):
                        self._use(name, re.findall(rf"\b{name}\.(\w+)", condition))
                        condition = condition.replace(f"{name}.", f"{self.aliases[name]}.")
                    self.joins.append(f"JOIN {step.one} AS {self.aliases[step.one]} ON {condition}")
        self._use(column.table, [column.name])
        return f"{self.aliases[column.table]}.{column.name}"

    def _use(self, table: str, columns: Sequence[str]) -> None:
        self.used.setdefault(table, set()).update(columns)

    def _codes(self, condition: Condition) -> list[str]:
        """After a made-up code found nothing: the usual ways to shorten a word."""
        if self.page.semantic or not self.guess:
            return list(condition.codes)
        return [code if len(code) < 4 else code[: 3 if self.guess == 1 else 1] for code in condition.codes]

    def _assemble(self, base: Table, shown: list[tuple[str, str]], value: str, name: str) -> str:
        reading = self.reading
        self._use(base.name, [])
        for condition in reading.conditions:
            if reading.function != "SHARE" or (condition.about_all and len(reading.conditions) > 1):
                self.where.append(_test(self._refer(condition.column), condition, self._codes(condition)))
        spans = _spans(reading, self.page.today)
        bucket = _bucket(reading, spans)
        if spans or bucket:
            moment = self._refer(self._time_column(base))
            if spans:
                self.where.append(_within(moment, spans))
            if bucket:
                shown.insert(0, (f"DATE_TRUNC('{bucket}', {moment})", "period"))
        source = self._rows_of(base)
        self._default_filters(base)
        lines = [
            f"SELECT {', '.join([*(f'{key} AS {label}' for key, label in shown), value])}",
            f"FROM {source}",
        ]
        lines += self.joins
        if self.where:
            lines.append(f"WHERE {' AND '.join(self.where)}")
        if shown:
            lines.append(f"GROUP BY {', '.join(key for key, _ in shown)}")
        if reading.order and reading.breakdowns:
            lines.append(f"ORDER BY {name} {reading.order} NULLS LAST")
            if reading.limit:
                lines.append(f"LIMIT {reading.limit}")
        elif shown:
            lines.append(f"ORDER BY {', '.join(key for key, _ in shown)}")
        return "\n".join(lines)

    def _time_column(self, base: Table) -> Column:
        asked = self.reading.time_column
        if asked is not None and self.page.path(base.name, asked.table) is not None:
            return asked
        near: list[Table] = [base, *(self.page.tables[j.one] for j in self.page.joins if j.many == base.name)]
        for table in near:
            for column in table.columns.values():
                if column.temporal:
                    return column
        raise CannotWrite("There is no date for this in the data.")

    def _rows_of(self, base: Table) -> str:
        """Some tables hold one thing several times. Their rule says which column tells the copies apart."""
        alias = self.aliases[base.name]
        for when, use in base.rules:
            if "*" not in when:
                continue
            column = base.columns[use[0]]
            if column.numeric:
                key, order = base.id, f"{column.name} DESC"
            else:
                arrival = next((c.name for c in base.columns.values() if c.type == "timestamp"), base.id)
                key, order = column.name, arrival
            self._own_filters(base, "")  # may add columns that the inner query has to pass on
            columns = sorted(self.used[base.name] | {key})
            numbered = f"ROW_NUMBER() OVER (PARTITION BY {key} ORDER BY {order}) AS copy_number"
            self.where.append(f"{alias}.copy_number = 1")
            return f"(SELECT {', '.join(columns)}, {numbered} FROM {base.name}) AS {alias}"
        return f"{base.name} AS {alias}"

    def _default_filters(self, base: Table) -> None:
        for name, alias in self.aliases.items():
            table = self.page.tables[name]
            self.where += self._own_filters(table, f"{alias}.", lookup=table is not base)

    def _own_filters(self, table: Table, prefix: str, *, lookup: bool = False) -> list[str]:
        decided = {item.column for item in self.reading.conditions}
        found: list[str] = []
        for sql, not_for_lookups in table.filters:
            tree = _expression(sql)
            columns = [table.columns[column.name] for column in tree.find_all(exp.Column)]
            if (lookup and not_for_lookups) or set(columns) & decided:
                continue
            self._use(table.name, [column.name for column in columns])
            found.append(re.sub(rf"\b({'|'.join(c.name for c in columns)})\b", rf"{prefix}\1", sql))
        if not self.page.semantic:  # what anybody would do on seeing the name of the column
            found += [f"{prefix}{name} = 0" for name in table.columns if re.match(r"is_(del|test)", name)]
        return found

    def _groups(self, counted: Table) -> str:
        """`patients with more than two visits`: visits per patient first, then the patients that are left."""
        more = self.reading.more_than
        assert more is not None
        base = self.page.tables[more.table]
        if counted.id not in base.columns:
            raise CannotWrite(f"Nothing connects {counted.label.lower()} to {base.label.lower()}.")
        self.aliases[base.name] = short_name(base.name, [])
        key = self._refer(base.columns[counted.id])
        if counted.filters:
            self._refer(counted.columns[counted.id])
        inner = self._assemble(base, [(key, "counted")], "COUNT(*) AS times", "times")
        inner = re.sub(r"\nORDER BY .*", "", inner)
        name = _alias(counted.label)
        return (
            f"SELECT COUNT(*) AS {name} FROM ({inner}\nHAVING COUNT(*) {more.operator} {more.count}) AS found"
        )
