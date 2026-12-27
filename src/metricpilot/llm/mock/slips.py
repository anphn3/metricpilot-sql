"""Mistakes that real models make, at the rates given in `configs/models.yaml`.

An offline model that never errs would leave the repair loop untested. Which question goes wrong, and how, is decided
by a hash, so every run of the benchmark sees the same mistakes. A mistake is only repaired when the service names it:
see `client.py`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping

import sqlglot
from sqlglot import exp

from metricpilot.semantic.compiler import conjuncts

_LONG = {
    "_cd": "_code",
    "_nm": "_name",
    "_dt": "_date",
    "_ts": "_time",
    "_amt": "_amount",
    "_cnt": "_count",
    "_typ": "_type",
}


def pick(model: str, question: str, attempt: int, rates: Mapping[str, float]) -> str:
    """The kind of mistake this model makes with this question, or an empty string."""
    seed = "|".join([model, " ".join(question.lower().split()), str(attempt)])
    point = int.from_bytes(hashlib.sha256(seed.encode()).digest()[:6]) / 2**48
    for kind, rate in rates.items():
        if point < rate:
            return kind
        point -= rate
    return ""


def make(kind: str, sql: str) -> str:
    """The query with the mistake in it. Unchanged where that mistake is not possible."""
    if kind == "column":  # writes out what the database abbreviates
        for ending, long in _LONG.items():
            if match := re.search(rf"\.(\w+{ending})\b", sql):
                return re.sub(rf"\.{match[1]}\b", f".{match[1].removesuffix(ending)}{long}", sql)
    elif kind == "dialect":  # MySQL
        return re.sub(
            r"DATE_TRUNC\('month', ([\w.]+)\)", r"DATE_FORMAT(\1, '%Y-%m-01')", sql, flags=re.IGNORECASE
        )
    elif kind == "grouping":
        return re.sub(r"\nGROUP BY\n(?:  .*\n?)+", "\n", sql).rstrip()
    elif kind == "syntax":
        return "".join(sql.rsplit(")", 1))
    elif kind == "filter":
        return _forget_a_filter(sql)
    return sql


def _forget_a_filter(sql: str) -> str:
    tree = sqlglot.parse_one(sql, read="postgres")
    where = tree.args.get("where")
    conditions = conjuncts(where.this) if where else []
    plain = [
        item
        for item in conditions
        if isinstance(item, exp.EQ | exp.NEQ) and isinstance(item.this, exp.Column)
    ]
    if len(conditions) < 2 or not plain:
        return sql
    kept = [item for item in conditions if item is not plain[-1]]
    tree.set("where", exp.Where(this=exp.and_(*kept, copy=True)))
    return tree.sql("postgres", pretty=True)
