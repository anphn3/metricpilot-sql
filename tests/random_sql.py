"""Random queries for the guard. Nobody thinks of every way to word a query, so a generator words them.

The seeds are fixed, so a failure can be repeated: the same seed always gives the same statements.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping
from typing import NamedTuple

Columns = Mapping[str, str]  # name -> "number", "text" or "date"
Source = tuple[str, Columns]  # alias and columns

_VALUES = {
    "number": ["0", "1", "5", "100"],
    "text": ["'A'", "'INV'", "'IP'", "'M'", "''"],
    "date": ["DATE '2026-01-01'", "DATE '2026-09-01'", "CURRENT_DATE"],
}


def kind_of(data_type: str) -> str:
    upper = data_type.upper()
    if "DATE" in upper or "TIME" in upper:
        return "date"
    return "text" if "CHAR" in upper or "TEXT" in upper else "number"


class RandomSelect:
    """SELECTs of any shape over the tables it is given: joins, subqueries, set operations, CTEs named like tables."""

    def __init__(self, rng: random.Random, tables: Mapping[str, Columns]) -> None:
        self.rng = rng
        self.tables = dict(tables)
        self._names = 0

    def statement(self) -> str:
        shape = self.rng.random()
        if shape < 0.12:
            word = self.rng.choice(["UNION", "UNION ALL", "INTERSECT", "EXCEPT"])
            width = self.rng.choice([1, 2])
            return f"{self._select(1, width)[0]} {word} {self._select(1, width)[0]}"
        if shape < 0.24:
            inner, columns = self._select(1)
            name = self.rng.choice(["part", *self.tables])
            inside = RandomSelect(self.rng, {**self.tables, name: columns})
            inside._names = self._names + 50
            return f"WITH {name} AS ({inner}) {inside._select(1)[0]}"
        if shape < 0.32:
            table = self.rng.choice(list(self.tables))
            return f"SELECT * FROM {table} AS z WHERE {self._condition([('z', self.tables[table])], 1)}"
        text, columns = self._select(2)
        if self.rng.random() < 0.3:
            text += f" ORDER BY {self.rng.randint(1, len(columns))}"
            text += f" LIMIT {self.rng.choice([1, 5, 50])}" if self.rng.random() < 0.6 else ""
        return text

    def _name(self, letter: str) -> str:
        self._names += 1
        return f"{letter}{self._names}"

    def _source(self, depth: int) -> tuple[str, Source]:
        if depth > 0 and self.rng.random() < 0.25:
            inner, columns = self._select(depth - 1)
            alias = self._name("d")
            return f"({inner}) AS {alias}", (alias, columns)
        table = self.rng.choice(list(self.tables))
        # Now and then an alias that is the name of another table, to see whose columns are meant.
        alias = self._name("s") if self.rng.random() < 0.9 else self.rng.choice(list(self.tables))
        return f"{table} AS {alias}", (alias, self.tables[table])

    def _column(self, sources: list[Source], kind: str | None = None) -> tuple[str, str]:
        alias, columns = self.rng.choice(sources)
        fitting = [name for name, found in columns.items() if kind in (None, found)] or list(columns)
        name = self.rng.choice(fitting)
        return f"{alias}.{name}", columns[name]

    def _expression(self, sources: list[Source]) -> tuple[str, str]:
        column, kind = self._column(sources)
        wrap = self.rng.random()
        if wrap < 0.1:
            return f"COALESCE({column}, {self._value(kind)})", kind
        if wrap < 0.2:
            return f"CASE WHEN {self._condition(sources, 0)} THEN {column} END", kind
        if wrap < 0.3:
            return f"CAST({column} AS TEXT)", "text"
        if wrap < 0.45 and kind == "text":
            return f"SUBSTRING({column}, 1, 2)", "text"
        if wrap < 0.45 and kind == "date":
            return f"DATE_TRUNC('month', {column})", "date"
        return column, kind

    def _value(self, kind: str) -> str:
        return self.rng.choice(_VALUES[kind])

    def _condition(self, sources: list[Source], depth: int) -> str:
        column, kind = self._column(sources)
        form = self.rng.random()
        if form < 0.45:
            return f"{column} {self.rng.choice(['=', '<>', '<', '>'])} {self._value(kind)}"
        if form < 0.55:
            return f"{column} IS {self.rng.choice(['', 'NOT '])}NULL"
        if form < 0.65:
            return f"({self._condition(sources, 0)} OR {self._condition(sources, 0)})"
        if form < 0.72:
            return f"NOT ({self._condition(sources, 0)})"
        if depth > 0 and form < 0.85:
            return f"{column} {self.rng.choice(['', 'NOT '])}IN ({self._select(depth - 1, 1, kind)[0]})"
        if depth > 0:
            table, alias = self.rng.choice(list(self.tables)), self._name("e")
            inner: Source = (alias, self.tables[table])
            theirs, _ = self._column([inner], kind)
            condition = f"{theirs} = {column} AND {self._condition([inner], 0)}"
            return (
                f"{self.rng.choice(['', 'NOT '])}EXISTS (SELECT 1 FROM {table} AS {alias} WHERE {condition})"
            )
        return f"{column} BETWEEN {self._value(kind)} AND {self._value(kind)}"

    def _select(self, depth: int, width: int | None = None, kind: str | None = None) -> tuple[str, Columns]:
        text, first = self._source(depth)
        sources = [first]
        for _ in range(self.rng.choice([0, 0, 1, 1, 2])):
            other, (alias, columns) = self._source(depth)
            shared = [name for name in first[1] if name in columns and name.endswith("_id")]
            if not shared or alias in {known for known, _ in sources}:
                continue
            key = self.rng.choice(shared)
            word = self.rng.choice(["JOIN", "LEFT JOIN", "FULL JOIN"])
            text += f" {word} {other} ON {alias}.{key} = {first[0]}.{key}"
            sources.append((alias, columns))
        where = f" WHERE {self._condition(sources, depth)}" if self.rng.random() < 0.6 else ""
        count = width or self.rng.choice([1, 2, 3])
        if self.rng.random() < 0.6 and kind in (None, "number"):
            labels = [self._expression(sources) for _ in range(count - 1)]
            number = self._column(sources, "number")[0]
            measure = self.rng.choice(
                ["COUNT(*)", f"COUNT(DISTINCT {number})", f"SUM({number})", f"MAX({number})",
                 f"COUNT(*) FILTER (WHERE {self._condition(sources, 0)})",
                 f"SUM(CASE WHEN {self._condition(sources, 0)} THEN 1 ELSE 0 END)"]
            )  # fmt: skip
            items = [*labels, (measure, "number")]
            tail = f" GROUP BY {', '.join(label for label, _ in labels)}" if labels else ""
            tail += " HAVING COUNT(*) > 1" if self.rng.random() < 0.15 else ""
        else:
            items = [self._expression(sources) if kind is None else self._column(sources, kind)]
            items += [self._expression(sources) for _ in range(count - 1)]
            tail = ""
        listed = ", ".join(f"{item} AS c{place}" for place, (item, _) in enumerate(items))
        return f"SELECT {listed} FROM {text}{where}{tail}", {f"c{n}": k for n, (_, k) in enumerate(items)}


# -- breakdowns of patient data ------------------------------------------------------------------------------------------

_LABELS = [
    "d.dept_nm", "p.sex_cd", "p.age_grp_cd", "e.enc_typ", "e.dsch_disp_cd", "e.pay_cls_cd",
    "DATE_TRUNC('month', e.adm_ts)", "DATE_TRUNC('week', e.adm_ts)", "g.icd10_desc", "g.dx_seq",
]  # fmt: skip
_CONDITIONS = [
    "p.sex_cd = 'F'", "p.age_grp_cd = 'PED'", "e.enc_typ = 'ER'", "e.enc_sts = 'CNCL'", "e.dsch_disp_cd = 'EXP'",
    "e.adm_ts >= DATE '2026-11-01'", "g.dx_seq = 1", "g.icd10_cd LIKE 'E%'", "d.dept_nm LIKE 'P%'",
]  # fmt: skip
_STAY = "EXTRACT(EPOCH FROM (e.dsch_ts - e.adm_ts)) / 86400.0"
_DISCHARGED = "e.dsch_ts IS NOT NULL"


class Breakdown(NamedTuple):
    sql: str
    recount: (
        str  # for each group: patients, patients for whom the condition holds, patients for whom it does not
    )
    labels: int


def breakdown(rng: random.Random, *, opened: bool = False) -> Breakdown:
    """A number per group of patients, and an independent count of the patients behind each number. `opened`: for somebody
    who may see sensitive diagnoses as well."""
    labels = rng.sample(_LABELS, rng.choice([1, 1, 2, 2, 3]))
    conditions = rng.sample(_CONDITIONS, rng.choice([0, 1, 1, 2]))
    part = rng.choice(_CONDITIONS)
    measure, counted = rng.choice(
        [
            ("COUNT(*)", None),
            ("COUNT(DISTINCT e.pat_id)", None),
            (f"SUM(CASE WHEN {part} THEN 1 ELSE 0 END)", part),
            (f"COUNT(*) FILTER (WHERE {part})", part),
            (f"100.0 * SUM(CASE WHEN {part} THEN 1 ELSE 0 END) / COUNT(*)", part),
            (f"AVG({_STAY})", _DISCHARGED),
        ]
    )
    used = " ".join([*labels, *conditions, counted or ""])
    source = "his_enc_hdr AS e JOIN his_pat_mstr AS p ON p.pat_id = e.pat_id JOIN his_dept_ward AS d ON d.dept_id = e.dept_id"
    source += " JOIN his_diag_icd AS g ON g.enc_id = e.enc_id" if "g." in used else ""
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    groups = ", ".join(labels)
    named = ", ".join(f"{label} AS l{place}" for place, label in enumerate(labels))
    names = ", ".join(f"l{place}" for place in range(len(labels)))
    base = f"SELECT {named}, {measure} AS v FROM {source}{where} GROUP BY {groups}"
    shapes: list[Callable[[], str]] = [
        lambda: base,
        lambda: f"{base} ORDER BY v DESC LIMIT 5",
        lambda: f"{base} ORDER BY v LIMIT 7",
        lambda: f"{base} HAVING COUNT(*) {rng.choice(['>', '<', '='])} {rng.choice([1, 3, 5, 10])}",
        lambda: (
            f"SELECT {names}, v FROM ({base}) AS q WHERE v {rng.choice(['>', '<'])} {rng.choice([1, 5, 8])}"
        ),
        lambda: f"WITH q AS ({base}) SELECT {names}, v * 2 AS v FROM q",
        lambda: (
            f"SELECT {named}, {measure} AS v, SUM(COUNT(*)) OVER () AS total FROM {source}{where} GROUP BY {groups}"
        ),
        lambda: f"{base} UNION ALL {base}",
    ]
    held = f"COALESCE({counted}, FALSE)" if counted else "TRUE"
    others = "NULL" if counted in (None, _DISCHARGED) else f"CASE WHEN NOT {held} THEN e.pat_id END"
    recount = (
        f"SELECT {groups}, COUNT(DISTINCT e.pat_id), COUNT(DISTINCT CASE WHEN {held} THEN e.pat_id END), "
        f"COUNT(DISTINCT {others}) FROM {source}{where} GROUP BY {groups}"
    )
    return Breakdown(rng.choice(shapes)(), _one_hospital(recount, opened), len(labels))


def _one_hospital(sql: str, opened: bool) -> str:
    """The rows this hospital may count, written out by hand: the guard is what is being tested."""
    for table in ("his_enc_hdr AS e", "his_pat_mstr AS p", "his_dept_ward AS d", "his_diag_icd AS g"):
        name, _, alias = table.partition(" AS ")
        rows = f"SELECT * FROM {name} WHERE tenant_id = 'hospital-ops'"
        rows += " AND is_sens_dx = 0" if alias == "g" and not opened else ""
        sql = sql.replace(table, f"({rows}) AS {alias}")
    return sql
