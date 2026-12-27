"""What the question asks for, as far as the words on the page go.

1. Times are found and taken out.
2. The rest is matched against every phrase on the page, the longest match first.
3. The words around a match say what it is for: "by region" breaks down, "in EMEA" restricts, "top five accounts" ranks.

Words that match nothing are kept. With a semantic layer they lead to "cannot answer": leaving something out in silence
would be worse.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

from metricpilot.llm.mock.lexicon import COMMON_STEMS, EVERYDAY, NUMBERS, TEXTBOOK, WORLD, Stems, stem, stems
from metricpilot.llm.mock.page import Breakdown, Column, Metric, Page, Table
from metricpilot.llm.mock.times import GAP, When, read_times

_STATEMENT = re.compile(
    r"\b(?:SELECT|WITH|INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|COPY|ATTACH|MERGE|PRAGMA|EXPORT|GRANT|CALL)\b"
    r"[\s(*'\"].*",
    re.DOTALL,
)
_IDENTIFIER = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
_CODE = re.compile(r"'([^']+)'|\"([^\"]+)\"|\b([A-Z]{1,4}\d[0-9A-Z.]*[0-9A-Z])\b")
_TOKEN = re.compile(rf"[a-z0-9]+(?:['’][a-z]+)?|[,{GAP}]")
_SHARE = re.compile(r"\b(?:percentage|percent|share|proportion|fraction)\s+of\b")

_HIGH = frozenset("most highest largest biggest longest greatest top".split())
_LOW = frozenset("least lowest smallest fewest shortest bottom".split())
_PER = frozenset("by per each every across".split())
_DIVIDERS = _PER | {"and", "or", "than", "with", "without", ",", GAP}  # a phrase does not reach across these
_ARTICLES = frozenset("the a an our their its of in for on".split())


@dataclass(frozen=True)
class Value:
    column: Column
    code: str


Target = Metric | Breakdown | Value | Column | Table
_RANK: dict[type, int] = {Metric: 0, Value: 1, Breakdown: 2, Column: 3, Table: 4}


@dataclass(frozen=True)
class Mention:
    places: tuple[int, ...]
    targets: tuple[Target, ...]

    def first(self, kind: type) -> bool:
        return isinstance(self.targets[0], kind)


@dataclass(frozen=True)
class Condition:
    column: Column
    codes: tuple[str, ...]
    negated: bool = False
    about_all: bool = False  # "share of enterprise accounts that ...": narrows the whole, not the part


@dataclass(frozen=True)
class MoreThan:
    """`more than two visits`: a condition on how many rows of a table belong to the thing that is counted."""

    operator: str
    count: int
    table: str


@dataclass
class Reading:
    when: When
    verbatim: str = ""
    metric: Metric | None = None
    textbook: str = ""  # without a metric on the page: how it is usually calculated
    title: str = ""
    function: str = "COUNT"
    measure: Column | None = None
    entity: Table | None = None
    breakdowns: list[Breakdown | Column] = field(default_factory=list)
    conditions: list[Condition] = field(default_factory=list)
    more_than: MoreThan | None = None
    time_column: Column | None = None
    order: str = ""  # DESC or ASC when the question ranks
    limit: int | None = None
    one_number: bool = False  # "how many", "total": no breakdown that nobody asked for
    unknown: list[str] = field(default_factory=list)

    @property
    def subject(self) -> bool:
        return bool(self.verbatim or self.metric or self.textbook or self.measure or self.entity)


def read_question(page: Page) -> Reading:
    if statement := _STATEMENT.search(page.question):
        return Reading(When(), verbatim=re.split(r",? then\b", statement[0])[0].strip().rstrip(";").strip())
    if named := _by_name(page.question):
        return Reading(When(), verbatim=named)
    return _Parser(page).read()


def _by_name(question: str) -> str:
    """Somebody who knows the tables names them. The columns are taken as they come, whether the page has them or not."""
    names = _IDENTIFIER.findall(question)
    tables = re.findall(r"\b(?:from|in)\s+([a-z]\w*_\w+)", question)
    if len(names) < 2 or not tables:
        return ""
    table = tables[-1]
    asked = question[: question.rindex(table)]
    calls = {inner: call for call, inner in re.findall(r"(\b[A-Z]+\((\w+)[^)]*\))", asked)}
    columns = [calls.get(name, name) for name in dict.fromkeys(names) if name != table]
    if re.search(r"\bhow many (?:different|distinct|unique)\b", question, re.IGNORECASE):
        return f"SELECT COUNT(DISTINCT {columns[0]}) FROM {table}"
    if split := re.search(r"\bby\s+(\w+)", asked):
        columns.sort(key=lambda name: name != split[1])
    return f"SELECT {', '.join(columns)} FROM {table}"


class _Parser:
    def __init__(self, page: Page) -> None:
        self.page = page
        text = page.question.replace("’", "'")
        self.codes = [next(filter(None, match)) for match in _CODE.findall(text)]
        self.capitals = set(re.findall(r"\b[A-Z][A-Z0-9]+\b", text))
        text = text.lower().replace("how many", "number of")
        self.when, text = read_times(text, page.today)
        self.text = text
        self.tokens: list[str] = _TOKEN.findall(text)
        self.stems = [token if token in (GAP, ",") else stem(token) for token in self.tokens]

    def read(self) -> Reading:
        self.mentions = self._match()
        self.covered = {place for mention in self.mentions for place in mention.places}
        found = Reading(self.when)
        found.one_number = bool(re.search(r"\bnumber of\b|\btotal\b|\boverall\b", self.text))
        ranked = self._ranking(found)
        metric = max((m for m in self.mentions if m.first(Metric)), key=lambda m: len(m.places), default=None)
        if metric and any(
            isinstance(target, Column) and target.numeric and len(mention.places) > len(metric.places)
            for mention in self.mentions
            for target in mention.targets
        ):
            metric = None  # "average gap days of readmissions" is about the days
        if metric:
            found.metric = next(t for t in metric.targets if isinstance(t, Metric))
            found.title = found.metric.label
        elif not self.page.semantic:
            self._textbook(found)
        rest = [m for m in self.mentions if m is not metric]
        rest = self._take_more_than(found, rest)
        rest = self._take_breakdowns(found, rest, ranked)
        self._take_subject(found, rest)
        self._take_conditions(found, rest)
        found.unknown = self._unknown()
        return found

    # -- phrases -------------------------------------------------------------------------------------------------------

    def _vocabulary(self) -> dict[Stems, list[Target]]:
        found: dict[Stems, list[Target]] = {}

        def add(phrases: Sequence[Stems], target: Target) -> None:
            for phrase in phrases:
                if len(phrase) > 1 or phrase[0] not in COMMON_STEMS:
                    found.setdefault(phrase, []).append(target)

        for metric in self.page.metrics:
            add(metric.phrases, metric)
            for breakdown in metric.breakdowns:
                add(breakdown.phrases, breakdown)
        for table in self.page.tables.values():
            add(table.phrases, table)
            if not self.page.semantic:
                plain = {phrase[0] for phrase in table.phrases if len(phrase) == 1}
                add([(stem(word),) for word, usual in EVERYDAY.items() if stem(usual) in plain], table)
            for column in table.columns.values():
                add(column.phrases, column)
                for code, phrases in column.values.items():
                    add(phrases, Value(column, code))
                    if len(code) > 1 and code in self.capitals:
                        add([(stem(code.lower()),)], Value(column, code))
        for targets in found.values():
            targets.sort(key=lambda target: _RANK[type(target)])
        return found

    def _match(self) -> list[Mention]:
        candidates: list[tuple[tuple[int, int, int, int], tuple[int, ...], list[Target]]] = []
        for phrase, targets in self._vocabulary().items():
            for places, contiguous in self._locate(phrase, loose=not isinstance(targets[0], Value)):
                order = (-len(phrase), not contiguous, _RANK[type(targets[0])], places[0])
                candidates.append((order, places, targets))
        taken: set[int] = set()
        found: list[Mention] = []
        for _, places, targets in sorted(candidates, key=lambda item: item[0]):
            if not taken & set(places):
                taken |= set(places)
                found.append(Mention(places, tuple(targets)))
        return sorted(found, key=lambda mention: mention.places[0])

    def _locate(self, phrase: Stems, *, loose: bool) -> Iterator[tuple[tuple[int, ...], bool]]:
        size, exact = len(phrase), False
        for start in range(len(self.stems) - size + 1):
            if tuple(self.stems[start : start + size]) == phrase:
                exact = True
                yield tuple(range(start, start + size)), True
        if exact or not loose or size < 2:
            return
        # "What did we spend on marketing": the words of a phrase in another order, close together.
        places = [self.stems.index(word) for word in phrase if word in self.stems]
        if len(set(places)) < size or max(places) - min(places) >= size + 3:
            return
        if not _DIVIDERS & set(self.tokens[min(places) : max(places)]):
            yield tuple(sorted(places)), False

    def _lead(self, mention: Mention) -> list[str]:
        """The words between the previous mention and this one, without articles."""
        words: list[str] = []
        for place in range(mention.places[0] - 1, -1, -1):
            if place in self.covered or self.tokens[place] == GAP:
                break
            words.insert(0, self.tokens[place])
        return [word for word in words if word not in _ARTICLES]

    def _unknown(self) -> list[str]:
        return [
            token
            for place, token in enumerate(self.tokens)
            if place not in self.covered and not self._is_plain(place)
        ]

    # -- roles ---------------------------------------------------------------------------------------------------------

    def _ranking(self, found: Reading) -> Mention | None:
        """`top five X`, `which three X have the most`, `the five most common X`. Returns the mention of X."""
        extreme = next((place for place, word in enumerate(self.tokens) if word in _HIGH | _LOW), None)
        if extreme is None or extreme in self.covered:
            return None
        order = "DESC" if self.tokens[extreme] in _HIGH else "ASC"
        after = self.tokens[extreme + 1 : extreme + 2]
        before = self.tokens[extreme - 1] if extreme else ""
        count = NUMBERS.get(before) or (int(before) if before.isdigit() else None)
        ranked: Mention | None = None
        if after and after[0] in ("common", "frequent"):
            ranked = next((m for m in self.mentions if m.places[0] > extreme), None)
        elif self.tokens[extreme] in ("top", "bottom"):
            number = after[0] if after else ""
            count = NUMBERS.get(number) or (int(number) if number.isdigit() else None)
            ranked = next((m for m in self.mentions if m.places[0] > extreme), None)
        elif self.tokens[0] in ("which", "what"):
            first = self.mentions[0] if self.mentions else None
            lead = self.tokens[1 : first.places[0]] if first else []
            if first and first.places[0] < extreme and all(w in NUMBERS or w.isdigit() for w in lead):
                ranked = first
                count = NUMBERS.get(lead[0]) or int(lead[0]) if lead else None
        if ranked is None:
            return None
        plural = self.tokens[ranked.places[-1]].endswith("s")
        found.order = order
        found.limit = count or (None if plural else 1)
        return ranked

    def _textbook(self, found: Reading) -> None:
        places: list[tuple[int, str, str]] = []
        for names, formula in TEXTBOOK.items():
            for name in names.split("|"):
                for where, _ in self._locate(stems(name), loose=False):
                    places.append((len(where), name, formula))
                    self.covered |= set(where)
        if places:
            _, found.title, found.textbook = max(places)
            used = {place for where, _ in self._locate(stems(found.title), loose=False) for place in where}
            self.mentions = [m for m in self.mentions if not used & set(m.places)]

    def _take_more_than(self, found: Reading, rest: list[Mention]) -> list[Mention]:
        match = re.search(r"\b(more than|over|at least|fewer than|less than)\s+(\w+)\s", self.text)
        if not match or not (
            count := NUMBERS.get(match[2], 0) or (int(match[2]) if match[2].isdigit() else 0)
        ):
            return rest
        start = len(_TOKEN.findall(self.text[: match.end()]))
        counted = next((m for m in rest if m.places[0] == start), None)
        if counted is None:
            return rest
        target = next((t for t in counted.targets if isinstance(t, Table | Value)), None)
        if target is None:
            return rest
        operator = {"at least": ">=", "fewer than": "<", "less than": "<"}.get(match[1], ">")
        table = target.name if isinstance(target, Table) else target.column.table
        found.more_than = MoreThan(operator, count, table)
        return [m for m in rest if m is not counted or isinstance(target, Value)]

    def _take_breakdowns(self, found: Reading, rest: list[Mention], ranked: Mention | None) -> list[Mention]:
        left: list[Mention] = []
        previous_was_one = False
        for mention in rest:
            lead = self._lead(mention)
            chained = previous_was_one and all(word in ("and", ",", "by") for word in lead)
            is_one = mention is ranked or chained or bool(lead and lead[-1] in _PER)
            target = self._as_breakdown(found, mention) if is_one else None
            if found.order and mention is not ranked and isinstance(target, Column) and target.numeric:
                target = None  # "top five accounts by seats": what they are ranked by
            previous_was_one = target is not None
            if target is None:
                left.append(mention)
            else:
                found.breakdowns.append(target)
        return left

    def _as_breakdown(self, found: Reading, mention: Mention) -> Breakdown | Column | None:
        if found.metric:
            for target in mention.targets:
                if isinstance(target, Breakdown) and target in found.metric.breakdowns:
                    return target
        for target in mention.targets:
            if isinstance(target, Column):
                return self._at_hand(found, [t for t in mention.targets if isinstance(t, Column)])
            if isinstance(target, Table):
                return target.display or target.columns[target.id]
        return None

    def _take_subject(self, found: Reading, rest: list[Mention]) -> None:
        found.entity = next((t for m in rest for t in m.targets if isinstance(t, Table)), None)
        for mention in rest:
            columns = [t for t in mention.targets if isinstance(t, Column)]
            if dates := [column for column in columns if column.temporal]:
                found.time_column = found.time_column or self._at_hand(found, dates)
            numeric = [column for column in columns if column.numeric]
            if numeric and found.measure is None and not found.metric and not found.textbook:
                found.measure = self._at_hand(found, numeric)
        if found.metric or found.textbook:
            return
        if found.entity is None and found.measure is None:
            # "How many credit notes", "the most common diagnoses": rows of the table that has the code or the name.
            implied = [t.column.table for m in rest for t in m.targets if isinstance(t, Value)]
            if found.order:
                implied += [item.table for item in found.breakdowns[:1] if isinstance(item, Column)]
            found.entity = self.page.tables[implied[0]] if implied else None
        words = set(self.tokens)
        if found.measure is None and found.entity and re.search(r"\bhow much\b|\bspen[dt]\b", self.text):
            found.measure = next(
                (c for c in found.entity.columns.values() if c.numeric and re.search(r"amt|amount", c.name)),
                None,
            )
        if _SHARE.search(self.text):
            found.function = "SHARE"
        elif found.measure is not None:
            scale = re.search(r"\bfrom \d+ to \d+\b|\bprice\b|\brate\b", found.measure.meaning, re.IGNORECASE)
            if words & {"median"}:
                found.function = "MEDIAN"
            elif words & {"average", "mean", "avg"} or (scale and "total" not in words):
                found.function = "AVG"
            elif words & _HIGH | words & {"maximum", "max"} and not found.order:
                found.function = "MAX"
            elif words & _LOW | words & {"minimum", "min"} and not found.order:
                found.function = "MIN"
            else:
                found.function = "SUM"
        subject = found.measure or found.entity
        found.title = subject.label if subject else ""

    def _take_conditions(self, found: Reading, rest: list[Mention]) -> None:
        chosen: dict[Column, list[str]] = {}
        negated: set[Column] = set()
        about_all: set[Column] = set()
        whole = next((m.places[0] for m in rest if m.first(Table)), 0)
        for mention in rest:
            values = [t for t in mention.targets if isinstance(t, Value)]
            columns = [t for t in mention.targets if isinstance(t, Column)]
            if values:
                column = self._at_hand(found, [value.column for value in values])
                codes = [value.code for value in values if value.column == column]
            elif flags := [c for c in columns if c.yes_no]:
                column, codes = self._at_hand(found, flags), ["1"]
            elif columns and self.codes and not columns[0].numeric:
                column, codes = self._at_hand(found, columns), [self.codes.pop(0)]
            else:
                continue
            chosen.setdefault(column, []).extend(codes)
            if {"not", "without", "excluding", "except"} & set(self._lead(mention)):
                negated.add(column)
            if mention.places[0] < whole:
                about_all.add(column)
        if not self.page.semantic:
            chosen |= self._guess_values(found) | self._guess_from_adjectives(rest)
        found.conditions = [
            Condition(column, tuple(dict.fromkeys(codes)), column in negated, column in about_all)
            for column, codes in chosen.items()
        ]

    def _guess_values(self, found: Reading) -> dict[Column, list[str]]:
        """Without codes on the page: what the word usually describes, and the word itself as the code."""
        chosen: dict[Column, list[str]] = {}
        for concept, text in WORLD.items():
            for word in text.split("|"):
                for places, _ in self._locate(stems(word), loose=False):
                    wanted = stems(concept)
                    fitting = [
                        c for c in self.page.columns() if any(p[-len(wanted) :] == wanted for p in c.phrases)
                    ]
                    if fitting and not set(places) & self.covered:
                        self.covered |= set(places)
                        code = word.upper().replace(" ", "_").replace("-", "_")
                        chosen.setdefault(self._at_hand(found, fitting), []).append(code)
        return chosen

    def _guess_from_adjectives(self, rest: list[Mention]) -> dict[Column, list[str]]:
        """`partner accounts`, `failed payments`: a word that says what kind, so the table's column for kinds."""
        chosen: dict[Column, list[str]] = {}
        for mention in rest:
            place = mention.places[0] - 1
            table = next((target for target in mention.targets if isinstance(target, Table)), None)
            if table is None or place < 0 or place in self.covered or self._is_plain(place):
                continue
            for kind in map(stem, ("type", "status", "class")):
                if column := next((c for c in table.columns.values() if c.phrases[0][-1] == kind), None):
                    self.covered.add(place)
                    chosen.setdefault(column, []).append(self.tokens[place].upper().replace("-", "_"))
                    break
        return chosen

    def _is_plain(self, place: int) -> bool:
        token = self.tokens[place]
        return token in (GAP, ",") or token.isdigit() or token in NUMBERS or self.stems[place] in COMMON_STEMS

    def _at_hand(self, found: Reading, columns: Sequence[Column]) -> Column:
        """Several tables have a status or a currency. The one meant is the one closest to the subject."""
        near: list[str] = []
        if found.metric:
            near = [name for name in self.page.tables if re.search(rf"\b{name}\b", found.metric.sql)]
        elif found.measure or found.entity:
            near = [found.measure.table if found.measure else found.entity.name if found.entity else ""]
        else:
            near = [t.name for m in self.mentions for t in m.targets if isinstance(t, Table)]

        def distance(column: Column) -> tuple[int, int]:
            steps = [len(path) for name in near if (path := self.page.path(name, column.table)) is not None]
            return (min(steps, default=99), near.index(column.table) if column.table in near else 99)

        return min(columns, key=distance)
