"""The prompt, read back into objects. The offline model knows nothing that is not on this page.

Both kinds of schema end up in the same shape, so one parser and one writer serve both. The raw kind just leaves most
of it empty: no meanings, no codes, no filters, no metrics.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from typing import Any

import yaml

from metricpilot.llm.mock.lexicon import EVERYDAY, SHORTHAND, Stems, spell_out, stems

_BLOCK = re.compile(r"<(schema|question|attempts)>\n(.*?)</\1>", re.DOTALL)
_NUMERIC = ("integer", "bigint", "numeric", "smallint", "double precision")


@dataclass(frozen=True)
class Column:
    table: str
    name: str
    type: str
    label: str = ""
    meaning: str = ""
    phrases: tuple[Stems, ...] = ()
    values: Mapping[str, tuple[Stems, ...]] = field(default_factory=dict, compare=False)

    @property
    def is_id(self) -> bool:
        return self.name.endswith("_id")

    @property
    def yes_no(self) -> bool:
        return bool(re.match(r"1 (when|while|for) ", self.meaning)) or self.name.startswith("is_")

    @property
    def numeric(self) -> bool:
        return self.type in _NUMERIC and not self.yes_no and not self.is_id

    @property
    def temporal(self) -> bool:
        return self.type in ("date", "timestamp")

    @property
    def names_things(self) -> bool:
        return bool(re.search(r"\bname\b", self.meaning, re.IGNORECASE)) or self.name.endswith(
            ("_nm", "_desc")
        )


@dataclass(frozen=True)
class Table:
    name: str
    label: str
    phrases: tuple[Stems, ...]
    columns: dict[str, Column] = field(compare=False)
    filters: tuple[tuple[str, bool], ...] = ()  # condition, and whether a lookup may skip it
    rules: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = ()  # when adding up these, use those

    @property
    def id(self) -> str:
        return next(iter(self.columns))

    @cached_property
    def display(self) -> Column | None:
        """What a reader would call one row of this table."""
        return next((column for column in self.columns.values() if column.names_things), None)


@dataclass(frozen=True)
class Breakdown:
    name: str
    sql: str
    join: str
    phrases: tuple[Stems, ...]


@dataclass(frozen=True)
class Parameter:
    name: str
    meaning: str
    default: float


@dataclass(frozen=True)
class Metric:
    name: str
    label: str
    sql: str
    phrases: tuple[Stems, ...]
    state: bool = False  # describes one day instead of adding up what happened
    time_column: str = ""
    breakdowns: tuple[Breakdown, ...] = ()
    parameters: tuple[Parameter, ...] = ()


@dataclass(frozen=True)
class Join:
    many: str
    one: str
    condition: str


@dataclass(frozen=True)
class Attempt:
    sql: str
    problems: tuple[str, ...]


@dataclass(frozen=True)
class Page:
    question: str
    today: date
    semantic: bool
    said: frozenset[
        str
    ]  # every word on the page, apart from the examples: it can repeat those, not vary them
    tables: dict[str, Table]
    metrics: tuple[Metric, ...] = ()
    joins: tuple[Join, ...] = ()
    examples: tuple[tuple[str, str], ...] = ()
    attempts: tuple[Attempt, ...] = ()

    @classmethod
    def read(cls, prompt: str) -> Page:
        blocks = dict(_BLOCK.findall(prompt))
        schema = yaml.safe_load(blocks["schema"])
        semantic = isinstance(schema["tables"], list)
        tables = _tables(schema["tables"]) if semantic else _raw_tables(schema["tables"])
        attempts = yaml.safe_load(blocks["attempts"]) if "attempts" in blocks else []
        return cls(
            question=blocks["question"].strip(),
            today=date.fromisoformat(schema["today"]),
            semantic=semantic,
            said=frozenset(stems(blocks["schema"].partition("\nexamples:")[0])),
            tables=tables,
            metrics=tuple(_metric(item) for item in schema.get("metrics", ())),
            joins=tuple(_joins(schema.get("joins", ())) if semantic else _guessed_joins(tables)),
            examples=tuple((item["question"], item["sql"]) for item in schema.get("examples", ())),
            attempts=tuple(Attempt(item["sql"], tuple(item["problems"])) for item in attempts),
        )

    def columns(self) -> Iterator[Column]:
        for table in self.tables.values():
            yield from table.columns.values()

    def path(self, start: str, end: str) -> list[Join] | None:
        """Joins from one table to another that never multiply rows, or None."""
        queue: list[tuple[str, list[Join]]] = [(start, [])]
        seen = {start}
        while queue:
            here, taken = queue.pop(0)
            if here == end:
                return taken
            for join in self.joins:
                if join.many == here and join.one not in seen:
                    seen.add(join.one)
                    queue.append((join.one, [*taken, join]))
        return None


def _phrases(*texts: str) -> tuple[Stems, ...]:
    return tuple(dict.fromkeys(found for text in texts if (found := stems(text))))


def _tables(source: Sequence[Mapping[str, Any]]) -> dict[str, Table]:
    tables: dict[str, Table] = {}
    for item in source:
        columns = {name: _column(item["name"], name, body) for name, body in item["columns"].items()}
        tables[item["name"]] = Table(
            name=item["name"],
            label=item["label"],
            phrases=_phrases(item["label"], item["one_row_per"], *item.get("also_called", ())),
            columns=columns,
            filters=tuple((f["sql"], bool(f.get("not_for_lookups"))) for f in item.get("filters", ())),
            rules=tuple(
                (
                    ("*",) if isinstance(rule["when_adding_up"], str) else tuple(rule["when_adding_up"]),
                    tuple(rule["use"]),
                )
                for rule in item.get("rules", ())
            ),
        )
    return tables


def _column(table: str, name: str, body: Mapping[str, Any]) -> Column:
    meaning = str(body.get("meaning", ""))
    short = re.split(r"[;,(:]", meaning)[0]
    said = [*body.get("also_called", ()), *([short] if len(short.split()) <= 6 else [])]
    values = {str(code): _phrases(*str(text).split(" / ")) for code, text in body.get("values", {}).items()}
    return Column(table, name, body["type"], said[0] if said else name, meaning, _phrases(*said), values)


def _raw_tables(source: Mapping[str, Mapping[str, str]]) -> dict[str, Table]:
    """Only names to go by: spell them out, and let every word of a table name stand for the table."""
    first_words = Counter(name.split("_")[0] for name in source)
    tables: dict[str, Table] = {}
    for table, columns in source.items():
        prefix, _, rest = table.partition("_")
        said = spell_out(
            rest if first_words[prefix] > 1 else table
        )  # a word most names start with says nothing
        found: dict[str, Column] = {}
        for name, kind in columns.items():
            spelled = spell_out(name)
            texts = [" ".join(spelled)]
            if spelled[-1] in ("name", "description", "score", "amount", "count", "quantity"):
                texts.append(" ".join(spelled[:-1]))  # people say "seats", not "seat quantity"
            for word, usual in EVERYDAY.items():
                if usual in spelled:
                    texts.append(" ".join(word if said == usual else said for said in spelled))
            found[name] = Column(table, name, kind, " ".join(spelled), "", _phrases(*texts))
        tables[table] = Table(table, said[-1], _phrases(" ".join(said), *said), found)
    return tables


def _metric(item: Mapping[str, Any]) -> Metric:
    time = item.get("time", {})
    return Metric(
        name=item["name"],
        label=item["label"],
        sql=item["sql"],
        phrases=_phrases(item["label"], item["name"].replace("_", " "), *item.get("also_called", ())),
        state=time.get("kind") == "state",
        time_column=time.get("column", ""),
        breakdowns=tuple(
            Breakdown(
                name,
                body["sql"],
                body.get("join", ""),
                _phrases(name.replace("_", " "), *body.get("also_called", ())),
            )
            for name, body in item.get("breakdowns", {}).items()
        ),
        parameters=tuple(
            Parameter(name, body["meaning"], body["default"])
            for name, body in item.get("parameters", {}).items()
        ),
    )


def _joins(source: Sequence[Mapping[str, Any]]) -> Iterator[Join]:
    for item in source:
        if "many" in item and "one" in item:
            yield Join(item["many"], item["one"], item["on"])
        elif "one" in item:
            left, right = item["one"]
            yield Join(left, right, item["on"])
            yield Join(right, left, item["on"])


def _guessed_joins(tables: Mapping[str, Table]) -> Iterator[Join]:
    for one in tables.values():
        for many in tables.values():
            if many is not one and one.id.endswith(("_id", "_cd")) and one.id in many.columns:
                yield Join(many.name, one.name, f"{many.name}.{one.id} = {one.name}.{one.id}")


def short_name(table: str, taken: Sequence[str]) -> str:
    """An alias: the first letter of what the table is about."""
    said = spell_out(table) or [table]
    letter = next((word[0] for word in said if word in SHORTHAND.values()), said[0][0])
    alias, count = letter, 2
    while alias in taken:
        alias, count = f"{letter}{count}", count + 1
    return alias
