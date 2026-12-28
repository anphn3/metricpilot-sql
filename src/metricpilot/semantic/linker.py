"""Schema linking: which KPIs, tables, columns and verified queries a question needs.

The corpus is built from an `AccessView`, so a table or column the reader may not see is not filtered out of the
result: it was never in the index, not even in its word statistics.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Literal

from pydantic import BaseModel
from sqlglot import exp

from metricpilot.semantic.access import AccessView, ViewKey
from metricpilot.semantic.compiler import parse_fragment, references
from metricpilot.semantic.config import Cardinality, Column, Join, Kpi, Table
from metricpilot.semantic.embeddings import Embedder, Vector, VectorStore, dot
from metricpilot.semantic.rerank import Reranker
from metricpilot.semantic.text import Bm25, terms

Kind = Literal["kpi", "table", "column"]
LinkedVia = Literal["match", "kpi", "rule", "example", "join"]
_RRF = 60  # the constant of the original reciprocal rank fusion paper


@dataclass(frozen=True)
class Document:
    kind: Kind
    name: str
    text: str
    table: str | None = None  # of a column

    @property
    def id(self) -> str:
        return f"{self.kind}:{self.table}.{self.name}" if self.table else f"{self.kind}:{self.name}"


@dataclass(frozen=True)
class LinkBudget:
    kpis: int = 3
    kpi_rank: int = 15  # a KPI further down has nothing to do with the question, unless the list is long:
    kpi_share: int = 8  # then it has to be in the best eighth
    tables: int = 4
    columns: int = 14  # per table; keys, filter columns and columns of a chosen KPI always stay
    examples: int = 2


class LinkHit(BaseModel):
    id: str
    kind: Kind
    score: float
    lexical_rank: int | None
    dense_rank: int | None


class LinkedTable(BaseModel):
    name: str
    columns: list[str]
    via: LinkedVia


class LinkedJoin(BaseModel):
    left: str
    right: str
    condition: str
    cardinality: Cardinality


class LinkedSchema(BaseModel):
    kpis: list[str]
    tables: list[LinkedTable]
    joins: list[LinkedJoin]
    examples: list[str]
    hits: list[LinkHit]
    embedder: str
    reranker: str


@dataclass(frozen=True)
class Exemplar:
    """A verified query that the reader may run and whose definitions have not changed since."""

    id: str
    question: str
    tables: tuple[str, ...]


def _kpi_text(kpi: Kpi) -> str:
    parts = [f"{kpi.label}. {kpi.description}"]
    if kpi.synonyms:
        parts.append(f"Also called {', '.join(kpi.synonyms)}.")
    if kpi.dimensions:
        parts.append(f"By {', '.join(d.label.lower() for d in kpi.dimensions)}.")
    return " ".join(parts)


def _table_text(table: Table) -> str:
    also = f" Also called {', '.join(table.synonyms)}." if table.synonyms else ""
    return f"{table.label}. {table.description}{also} Each row is one of the {table.entity}. ({table.name})"


def _column_text(table: Table, column: Column) -> str:
    words = [*column.synonyms, *(word for group in column.values.values() for word in group)]
    also = f" Also: {', '.join(words)}." if words else ""
    return f"{column.description}.{also} Column {column.name} of {table.label.lower()}."


def documents(view: AccessView) -> list[Document]:
    found = [Document("kpi", kpi.name, _kpi_text(kpi)) for kpi in view.kpis.values()]
    for table in view.tables.values():
        found.append(Document("table", table.name, _table_text(table)))
        found += [
            Document("column", column.name, _column_text(table, column), table.name)
            for column in view.visible_columns(table.name)
        ]
    return found


def _named(question: str, view: AccessView) -> list[str]:
    """KPIs the question calls by their name, the longest name first. They belong in the prompt however they rank."""
    said = terms(question)
    found: dict[str, int] = {}
    for kpi in view.kpis.values():
        for name in (kpi.label, kpi.name.replace("_", " "), *kpi.synonyms):
            words = terms(name)
            size = len(words)
            if size and any(said[start : start + size] == words for start in range(len(said) - size + 1)):
                found[kpi.name] = max(size, found.get(kpi.name, 0))
    return sorted(found, key=lambda name: -found[name])


def _asked_for_by_rules(chosen: list[str], view: AccessView) -> list[str]:
    """ "Convert the currency" cannot be followed without the table that has the rates."""
    found: list[str] = []
    for name in chosen:
        required = {column for rule in view.tables[name].aggregation_rules for column in rule.require_columns}
        for join in view.joins:
            if join.left == name:
                keys = parse_fragment(join.condition).find_all(exp.Column)
                if any(key.table == name and key.name in required for key in keys):
                    found.append(join.right)
    return found


@dataclass(frozen=True)
class _Index:
    documents: list[Document]
    vectors: list[Vector]

    @cached_property
    def bm25(self) -> Bm25:
        return Bm25([terms(document.text) for document in self.documents])


class SchemaLinker:
    def __init__(
        self,
        embedder: Embedder,
        reranker: Reranker | None = None,
        store: VectorStore | None = None,
        *,
        lexical: bool = True,
        dense: bool = True,
        budget: LinkBudget = LinkBudget(),
    ) -> None:
        if not (lexical or dense):
            raise ValueError("a linker needs at least one way to search")
        self._embedder, self._reranker = embedder, reranker
        self._store = store or VectorStore(embedder)
        self._lexical, self._dense, self._budget = lexical, dense, budget
        self._indexes: dict[ViewKey, _Index] = {}
        self._lock = threading.Lock()

    @property
    def names(self) -> tuple[str, str]:
        return self._embedder.name, self._reranker.name if self._reranker else "none"

    def prepare(self, views: Iterable[AccessView]) -> int:
        """Embed every catalog before the first question. Returns the number of texts."""
        texts = {document.text for view in views for document in self._index(view).documents}
        self._store.save(sorted(texts))
        return len(texts)

    def _index(self, view: AccessView) -> _Index:
        with self._lock:
            index = self._indexes.get(view.cache_key)
            if index is None:
                found = documents(view)
                vectors = self._store.vectors([item.text for item in found]) if self._dense else []
                index = self._indexes[view.cache_key] = _Index(found, vectors)
            return index

    # -- ranking -------------------------------------------------------------------------------------------------------

    def rank(self, question: str, view: AccessView) -> list[tuple[Document, LinkHit]]:
        """KPIs, tables and columns the reader may see, best match first."""
        index = self._index(view)
        channels: list[dict[int, int]] = []
        if self._lexical:
            channels.append(_ranks(index.bm25.scores(terms(question)), above=0.0))
        else:
            channels.append({})
        if self._dense:
            query = self._embedder.embed_query(question)
            channels.append(_ranks([dot(query, vector) for vector in index.vectors]))
        else:
            channels.append({})
        fused = [
            sum(1 / (_RRF + ranks[i]) for ranks in channels if i in ranks)
            for i in range(len(index.documents))
        ]
        # What neither channel found is not a result. Returning it anyway would rank the catalog by its file order.
        order = sorted((i for i, score in enumerate(fused) if score > 0), key=lambda i: (-fused[i], i))
        scores = {i: fused[i] for i in order}
        if self._reranker is not None:
            head, tail = order[: self._reranker.depth], order[self._reranker.depth :]
            texts = [index.documents[i].text for i in head]
            again = self._reranker.scores(question, texts, [fused[i] for i in head], index.bm25.idf)
            scores |= dict(zip(head, again, strict=True))
            order = [*sorted(head, key=lambda i: (-scores[i], -fused[i], i)), *tail]
        lexical, dense = channels
        return [
            (
                index.documents[i],
                LinkHit(
                    id=index.documents[i].id,
                    kind=index.documents[i].kind,
                    score=round(scores[i], 5),
                    lexical_rank=lexical.get(i),
                    dense_rank=dense.get(i),
                ),
            )
            for i in order
        ]

    def similar(self, question: str, exemplars: Sequence[Exemplar]) -> list[Exemplar]:
        """Verified queries that answer much the same question, best first."""
        if not exemplars:
            return []
        query = self._store.vectors([question])[
            0
        ]  # question against question: both sides are encoded the same way
        vectors = self._store.vectors([item.question for item in exemplars])
        scored = sorted(
            ((dot(query, vector), item) for vector, item in zip(vectors, exemplars, strict=True)),
            key=lambda pair: (-pair[0], pair[1].id),
        )
        return [item for score, item in scored if score >= self._embedder.similar_from][
            : self._budget.examples
        ]

    # -- selecting -----------------------------------------------------------------------------------------------------

    def link(self, question: str, view: AccessView, exemplars: Sequence[Exemplar] = ()) -> LinkedSchema:
        ranked = self.rank(question, view)
        examples = self.similar(question, exemplars)
        # At a fixed rank, the few metrics of a large warehouse would lose their places to columns of 500 other tables.
        deep = max(self._budget.kpi_rank, len(ranked) // self._budget.kpi_share)
        likely = [document.name for document, _ in ranked[:deep] if document.kind == "kpi"]
        names = dict.fromkeys([*_named(question, view), *likely])
        kpis = [view.kpis[name] for name in names][: self._budget.kpis]

        chosen: dict[str, LinkedVia] = {}
        for document, _ in ranked:
            if document.kind != "kpi" and len(chosen) < self._budget.tables:
                chosen.setdefault(document.table or document.name, "match")
        needed: dict[str, set[str]] = {}
        for kpi in kpis:
            for split in [(), *[(item.name,) for item in kpi.dimensions]]:
                for table, columns in references(view.tenant, kpi, split, dated=not split).items():
                    needed.setdefault(table, set()).update(columns)
        for table in needed:
            chosen.setdefault(table, "kpi")
        for table in _asked_for_by_rules(list(chosen), view):
            chosen.setdefault(table, "rule")
        for example in examples:
            for table in example.tables:
                chosen.setdefault(table, "example")
        for table in _connect(list(chosen), view.joins):
            chosen.setdefault(table, "join")

        joins = [join for join in view.joins if join.left in chosen and join.right in chosen]
        for join in joins:
            for column in parse_fragment(join.condition).find_all(exp.Column):
                needed.setdefault(column.table, set()).add(column.name)
        order = [(document.table, document.name) for document, _ in ranked if document.kind == "column"]
        embedder, reranker = self.names
        return LinkedSchema(
            kpis=[kpi.name for kpi in kpis],
            tables=[
                LinkedTable(
                    name=name, via=via, columns=self._columns(view, name, needed.get(name, set()), order)
                )
                for name, via in chosen.items()
            ],
            joins=[LinkedJoin.model_validate(join.model_dump()) for join in joins],
            examples=[example.id for example in examples],
            hits=[hit for _, hit in ranked[:10]],
            embedder=embedder,
            reranker=reranker,
        )

    def _columns(
        self, view: AccessView, name: str, needed: set[str], ranked: list[tuple[str | None, str]]
    ) -> list[str]:
        table = view.tables[name]
        visible = [column.name for column in view.visible_columns(name)]
        if len(visible) <= self._budget.columns:
            return visible
        keep = {*table.primary_key, *needed}
        for item in table.default_filters:
            keep |= {column.name for column in parse_fragment(item.sql).find_all(exp.Column)}
        for rule in table.aggregation_rules:
            keep |= {*rule.when_aggregating, *rule.require_columns}
        for owner, column in ranked:
            if owner == name and len(keep) < self._budget.columns:
                keep.add(column)
        return [column for column in visible if column in keep]


def _ranks(scores: Sequence[float], above: float = float("-inf")) -> dict[int, int]:
    order = sorted((i for i in range(len(scores)) if scores[i] > above), key=lambda i: (-scores[i], i))
    return {i: rank for rank, i in enumerate(order, 1)}


def _connect(tables: list[str], joins: Sequence[Join]) -> list[str]:
    """Tables in between, so that everything found can be joined to the best match."""
    neighbours: dict[str, list[str]] = {}
    for join in joins:
        neighbours.setdefault(join.left, []).append(join.right)
        neighbours.setdefault(join.right, []).append(join.left)
    if not tables:
        return []
    came_from: dict[str, str | None] = {tables[0]: None}
    queue = deque([tables[0]])
    while queue:
        current = queue.popleft()
        for following in neighbours.get(current, []):
            if following not in came_from:
                came_from[following] = current
                queue.append(following)
    between: dict[str, None] = {}
    for table in tables[1:]:
        step = came_from.get(table)
        while step is not None:
            between[step] = None
            step = came_from[step]
    return [table for table in between if table not in tables]
