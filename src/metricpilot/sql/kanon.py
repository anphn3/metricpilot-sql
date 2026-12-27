"""k-anonymity for grouped results: no number may stand for fewer than k people.

The guard follows every relation of a query from the protected tables outwards. A relation is `rows` (each row belongs
to one person, and a hidden column says which one), `cohort` (each row is a statistic, and a hidden column says how many
people are behind it) or open. Three things follow from that:

* The final statistics are masked cell by cell, by the people who contribute to that very aggregate (contributors.py).
* Wherever a statistic is used to filter, group, rank or compute something else, small groups are removed inside the
  SQL (a "floor"). Masking the output would be too late: `HAVING COUNT(*) = 3` already answers the question.
* A shape the guard cannot follow is refused.

A check per query cannot see the difference between two queries. Someone who asks for a total, and then for the same
total without one patient group, can subtract. The audit trail records both; this module does not prevent it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from metricpilot.semantic.compiler import conjuncts
from metricpilot.semantic.config import KAnonymity, Table
from metricpilot.sql.contributors import Contributors, count_people, unprovable
from metricpilot.sql.resolve import (
    Origin,
    ResolvedQuery,
    aggregates,
    output_names,
    own_nodes,
    projections,
    unwrap,
)
from metricpilot.sql.verdict import GuardStop, KAnonymityPlan, SuppressedCell, Violation, security

HIDDEN_PREFIX = "mp_"
_ADDITIVE = (exp.Sum, exp.Count, exp.CountIf)


def protect(resolved: ResolvedQuery, policy: KAnonymity, tables: dict[str, Table]) -> KAnonymityPlan | None:
    """Instruments the query in place. Returns None when it touches no protected table."""
    if not any(scan.table in policy.tables for scan in resolved.scans):
        return None
    return _Guard(resolved, policy, tables).run()


class _Relation:
    """What a query (or a table) hands to the query around it."""

    kind: Literal["open", "rows", "cohort"] = "open"
    measures: frozenset[str] = frozenset()  # output columns that are statistics about people

    def subjects(self) -> list[str]:
        """Names of the hidden columns that say whose row it is. Adds them on first use."""
        return []

    def cohort(self) -> str:
        """Name of the hidden column with the number of people behind the row. Adds it on first use."""
        raise TypeError(f"a relation of kind {self.kind!r} has no cohort")

    def floor(self) -> None:
        """Remove rows that stand for fewer than k people, inside the SQL."""


class _Rows(_Relation):
    kind = "rows"

    def __init__(self, select: exp.Select, people: Callable[[], list[exp.Expr]], *, grouped: bool) -> None:
        self._select, self._people, self._grouped = select, people, grouped
        self._names: list[str] | None = None

    def subjects(self) -> list[str]:
        if self._names is None:
            self._names = []
            for index, person in enumerate(self._people()):
                name = f"{HIDDEN_PREFIX}s{index}"
                value = exp.Min(this=person) if self._grouped else person
                self._select.select(exp.alias_(value, name), copy=False)
                self._names.append(name)
        return self._names


class _Cohort(_Relation):
    kind = "cohort"

    def __init__(
        self,
        select: exp.Select,
        measures: Iterable[str],
        size: Callable[[], exp.Expr],
        floor: Callable[[], None],
    ) -> None:
        self._select, self.measures = select, frozenset(measures)
        self._size, self._floor = size, floor
        self._name: str | None = None
        self._floored = False

    def cohort(self) -> str:
        if self._name is None:
            self._name = f"{HIDDEN_PREFIX}k"
            self._select.select(exp.alias_(self._size(), self._name), copy=False)
        return self._name

    def floor(self) -> None:
        if not self._floored:
            self._floored = True
            self._floor()


class _Union(_Relation):
    """UNION ALL of relations of one kind; open branches are padded with NULL."""

    def __init__(
        self,
        branches: list[tuple[exp.Select | None, _Relation]],
        kind: Literal["rows", "cohort"],
        measures: Iterable[str],
    ) -> None:
        self._branches, self.kind, self.measures = branches, kind, frozenset(measures)
        self._names: list[str] | None = None

    def subjects(self) -> list[str]:
        if self._names is None:
            width = max(len(relation.subjects()) for _, relation in self._branches)
            self._names = [f"{HIDDEN_PREFIX}s{index}" for index in range(width)]
            for select, relation in self._branches:
                for name in self._names[len(relation.subjects()) :]:
                    _pad(select, name, "text")
        return self._names

    def cohort(self) -> str:
        if self._names is None:
            self._names = [f"{HIDDEN_PREFIX}k"]
            for select, relation in self._branches:
                if relation.kind == "cohort":
                    relation.cohort()
                else:
                    _pad(select, self._names[0], "bigint")
        return self._names[0]

    def floor(self) -> None:
        for _, relation in self._branches:
            relation.floor()


def _pad(select: exp.Select | None, name: str, kind: str) -> None:
    if select is None:
        raise unprovable("it nests set operations of different kinds")
    select.select(exp.alias_(exp.cast(exp.Null(), kind), name), copy=False)


_OPEN = _Relation()


@dataclass(eq=False)
class _Source:
    alias: str
    nullable: bool  # on the empty side of an outer join
    relation: _Relation
    table: str | None = None  # set for a protected physical table
    keys: frozenset[Origin] = frozenset()  # columns that point at one record of one person
    subjects: frozenset[Origin] = frozenset()


@dataclass
class _Grouping:
    """One aggregating SELECT: how many people are behind the row and behind each of its numbers."""

    base: list[exp.Expr]
    cells: dict[str, list[exp.Expr]] = field(default_factory=dict)
    additive: dict[str, bool] = field(default_factory=dict)

    def row(self) -> exp.Expr:
        return _least(self.base)

    def cell(self, column: str) -> exp.Expr:
        return _least([*self.base, *self.cells[column]])

    def all(self, extra: Sequence[exp.Expr] = ()) -> exp.Expr:
        return _least([*self.base, *(part for cell in self.cells.values() for part in cell), *extra])


class _Guard:
    def __init__(self, resolved: ResolvedQuery, policy: KAnonymity, tables: dict[str, Table]) -> None:
        self._resolved = resolved
        self._policy = policy
        self._facts = Contributors(resolved, policy, tables)
        self._relations: dict[int, _Relation] = {}
        self._groupings: dict[int, _Grouping] = {}
        self._floors = 0

    # -- entry ---------------------------------------------------------------------------------------------------------

    def run(self) -> KAnonymityPlan:
        if (single := self._single_person_filter()) is not None:
            raise GuardStop(single)
        for scope in self._resolved.scopes:
            query = scope.expression
            if isinstance(query, exp.SetOperation):
                self._relations[id(query)] = self._set_operation(query)
            elif isinstance(query, exp.Select):
                self._relations[id(query)] = self._select(scope, query)
            else:
                raise unprovable(f"{query.key} is not a plain SELECT")
        return self._finish(unwrap(self._resolved.tree))

    def _finish(self, root: exp.Expr) -> KAnonymityPlan:
        relation = self._relations[id(root)]
        plan = KAnonymityPlan(
            threshold=self._policy.threshold, label=self._label(), complementary=self._policy.complementary
        )
        if relation.kind == "rows":
            raise GuardStop(
                security(
                    "row_level_data",
                    f"This would list single {plan.label}. Row-level records need the reveal permission and a stated "
                    "purpose; ask for a count, a sum or an average instead.",
                )
            )
        if relation.kind == "cohort":
            names = output_names(root)
            measures = [name for name in names if name in relation.measures]
            plan.withhold_rows = any(
                self._facts.shows_one_person(item)
                for name in names
                if name not in relation.measures
                for item in projections(root, name)
            )
            grouping = self._groupings.get(id(root))
            if grouping is not None and isinstance(root, exp.Select):
                plan.row_cohort = f"{HIDDEN_PREFIX}k0"
                hidden = [(plan.row_cohort, grouping.row())]
                for index, column in enumerate(measures, start=1):
                    hidden.append((f"{HIDDEN_PREFIX}k{index}", grouping.cell(column)))
                    plan.cells.append(
                        SuppressedCell(
                            column=column, cohort=hidden[-1][0], additive=grouping.additive[column]
                        )
                    )
                for name, value in hidden:
                    root.select(exp.alias_(value, name), copy=False)
                plan.hidden = [name for name, _ in hidden]
            else:
                plan.row_cohort = relation.cohort()
                plan.hidden = [plan.row_cohort]
                plan.cells = [
                    SuppressedCell(column=column, cohort=plan.row_cohort, additive=False)
                    for column in measures
                ]
        plan.floors = self._floors
        return plan

    def _label(self) -> str:
        labels = {
            p.label
            for name, p in self._policy.tables.items()
            for s in self._resolved.scans
            if s.table == name
        }
        subject_labels = sorted(labels, key=lambda label: (label != "patients", label))
        return subject_labels[0]

    # -- one SELECT ----------------------------------------------------------------------------------------------------

    def _select(self, scope: Scope, select: exp.Select) -> _Relation:
        sources = self._sources(scope, select)
        rows = [item for item in sources if item.relation.kind == "rows" or item.table]
        cohorts = [item for item in sources if item.relation.kind == "cohort"]
        self._subqueries(scope, rows)
        if not rows and not cohorts:
            return _OPEN
        self._distinct_to_group(select)
        calls = [call for item in select.selects for call in aggregates(item)]
        grouped = bool(calls or select.args.get("having") or select.args.get("group"))
        if not rows:
            return self._over_statistics(select, cohorts, grouped=grouped)
        for item in cohorts:
            item.relation.floor()  # joined to single rows, a statistic can no longer be masked by its own cohort
        if not grouped or any(self._facts.is_record(key) for key in _group_keys(select)):
            return self._rows(select, rows, grouped=grouped)
        return self._group_rows(select, rows)

    @staticmethod
    def _distinct_to_group(select: exp.Select) -> None:
        """SELECT DISTINCT a, b is GROUP BY a, b, and a group has a size."""
        distinct = select.args.get("distinct")
        if distinct is None:
            return
        shaped = select.args.get("group") or any(aggregates(item) for item in select.selects)
        if (
            distinct.args.get("on")
            or shaped
            or any(isinstance(node, exp.Window) for node in own_nodes(select))
        ):
            raise unprovable("DISTINCT is combined with grouping or window functions")
        keys = [
            item.unalias().copy() for item in select.selects if not isinstance(item.unalias(), exp.Literal)
        ]
        if not keys:
            raise unprovable("SELECT DISTINCT over constants")
        select.set("distinct", None)
        select.group_by(*keys, copy=False)

    def _rows(self, select: exp.Select, rows: list[_Source], *, grouped: bool) -> _Relation:
        for node in own_nodes(select):
            if isinstance(node, exp.Window):
                keys = node.args.get("partition_by") or []
                if not any(self._facts.is_record(key) for key in keys):
                    raise unprovable("a window function compares records of different people")

        def people() -> list[exp.Expr]:
            return [person for item in self._distinct_people(select, rows) for person in self._people(item)]

        return _Rows(select, people, grouped=grouped)

    def _people(self, source: _Source) -> list[exp.Expr]:
        names = [self._policy.tables[source.table].subject] if source.table else source.relation.subjects()
        return [exp.column(name, table=source.alias) for name in names]

    def _group_rows(self, select: exp.Select, rows: list[_Source]) -> _Relation:
        """GROUP BY over rows that belong to people: count the people behind the row and behind every number."""
        counted = self._distinct_people(select, rows)
        certain = [item for item in counted if not item.nullable]
        people = [person for item in certain or counted for person in self._people(item)]
        optional = frozenset(item.alias for item in rows if item.nullable)

        def sizes(expression: exp.Expr) -> list[exp.Expr]:
            found: list[exp.Expr] = []
            for call in aggregates(expression):
                named = {column.table for column in call.find_all(exp.Column)}
                found += [
                    part.people(person) for part in self._facts.slices(call, optional) for person in people
                ]
                # A source that is not tied to the counted people by a key brings people of its own.
                found += [
                    exp.Nullif(this=count_people(person), expression=exp.Literal.number(0))
                    for item in (counted if certain else [])
                    if item.nullable and item.alias in named
                    for person in self._people(item)
                ]
            return found

        # An aggregate over no rows at all is about nobody, and 0 may be told.
        grouping = _Grouping(
            [exp.Nullif(this=count_people(p), expression=exp.Literal.number(0)) for p in people]
        )
        for item in select.selects:
            if calls := aggregates(item):
                grouping.cells[item.alias_or_name] = sizes(item)
                grouping.additive[item.alias_or_name] = _is_additive(item, calls)
        clauses = [select.args[name] for name in ("having", "order") if select.args.get(name) is not None]
        extra = [size for clause in clauses for size in sizes(clause)]
        return self._statistic(select, grouping, extra)

    def _over_statistics(self, select: exp.Select, cohorts: list[_Source], *, grouped: bool) -> _Relation:
        """A query over results that are statistics already."""
        measures = {(item.alias, name) for item in cohorts for name in item.relation.measures}

        def used_by(expression: exp.Expr) -> set[str]:
            return {c.table for c in expression.find_all(exp.Column) if (c.table, c.name) in measures}

        probed = {alias for node in _deciding_expressions(select) for alias in used_by(node)}
        for call in (call for item in select.selects for call in aggregates(item)):
            whole = call.parent if isinstance(call.parent, exp.Filter | exp.WithinGroup) else call
            if whole is call and _is_linear(call.this):
                continue
            # CASE, FILTER and products can pick one group out of a sum again. By a number, small groups are gone
            # before it is compared; by a label, removing them would answer 0 where the truth is "a few".
            if any((column.table, column.name) not in measures for column in whole.find_all(exp.Column)):
                raise unprovable(
                    "an aggregate picks groups out of a finished statistic", "Filter in the inner query."
                )
            probed |= {item.alias for item in cohorts}
        for item in cohorts:
            if item.alias in probed:
                item.relation.floor()

        def sizes(expression: exp.Expr | None = None) -> list[exp.Expr]:
            named = used_by(expression) if expression is not None else set()
            chosen = [item for item in cohorts if item.alias in named] or cohorts
            return [exp.column(item.relation.cohort(), table=item.alias) for item in chosen]

        if not grouped:

            def floor_sources() -> None:
                for item in cohorts:
                    item.relation.floor()

            names = [item.alias_or_name for item in select.selects if used_by(item)]
            return _Cohort(select, names, lambda: _least(sizes()), floor_sources)

        # A sum over groups is about at least as many people as its largest group; a minimum may be its smallest one.
        grouping = _Grouping([exp.Max(this=size) for size in sizes()])
        for output in select.selects:
            if calls := aggregates(output):
                grouping.additive[output.alias_or_name] = False
                grouping.cells[output.alias_or_name] = [
                    (exp.Max if isinstance(call, (*_ADDITIVE, exp.Avg)) else exp.Min)(this=size)
                    for call in calls
                    for size in sizes(call)
                ]
        return self._statistic(select, grouping, [])

    def _statistic(self, select: exp.Select, grouping: _Grouping, extra: list[exp.Expr]) -> _Relation:
        self._groupings[id(select)] = grouping

        def floor() -> None:
            self._floors += 1
            threshold = exp.Literal.number(self._policy.threshold)
            large = exp.GTE(
                this=exp.func("COALESCE", grouping.all(extra), threshold.copy()), expression=threshold
            )
            having = select.args.get("having")
            select.set(
                "having", exp.Having(this=exp.and_(having.this, large) if having is not None else large)
            )

        relation = _Cohort(select, grouping.cells, lambda: grouping.all(), floor)
        shown = {call.sql() for item in select.selects for call in aggregates(item)}
        order = select.args.get("order")
        sorts_by_unseen = order is not None and any(call.sql() not in shown for call in aggregates(order))
        # Labels alone are the answer when there is no aggregate, and a condition, a rank or an order by a number that
        # is not shown answers questions about groups that would be masked later. All of them need small groups gone.
        ranks = any(isinstance(node, exp.Window) and aggregates(node) for node in own_nodes(select))
        if not grouping.cells or select.args.get("having") is not None or ranks or sorts_by_unseen:
            relation.floor()
        return relation

    # -- set operations ------------------------------------------------------------------------------------------------

    def _set_operation(self, query: exp.SetOperation) -> _Relation:
        sides = [unwrap(query.left), unwrap(query.right)]
        relations = [self._relations[id(side)] for side in sides]
        kinds = {item.kind for item in relations} - {"open"}
        if not kinds:
            return _OPEN
        if len(kinds) > 1:
            raise unprovable("it combines single records with statistics")
        rows = "rows" in kinds
        if not isinstance(query, exp.Union) or query.args.get("distinct"):
            if rows:
                raise unprovable(
                    "a set operation compares single records", "Use IN or EXISTS on an id instead."
                )
            for item in relations:
                item.floor()  # a hidden column would change which rows are equal, so the small groups go first
            return _OPEN
        names = [output_names(side) for side in sides]
        measures = {
            names[0][names[index].index(column)]
            for index, item in enumerate(relations)
            for column in item.measures
        }
        branches = [
            (side if isinstance(side, exp.Select) else None, item)
            for side, item in zip(sides, relations, strict=True)
        ]
        return _Union(branches, "rows" if rows else "cohort", measures)

    # -- where the rows come from --------------------------------------------------------------------------------------

    def _sources(self, scope: Scope, select: exp.Select) -> list[_Source]:
        found: list[_Source] = []
        start = select.args.get("from_")
        items = [(start.this, "")] if start else []
        items += [(join.this, join.side.upper()) for join in select.args.get("joins") or []]
        for node, side in items:
            if side in ("RIGHT", "FULL"):
                for earlier in found:
                    earlier.nullable = True
            alias = node.alias_or_name
            _, origin = scope.selected_sources[alias]
            nullable = side in ("LEFT", "FULL")
            if isinstance(origin, exp.Table):
                used = {origin.name} & set(self._policy.tables)
                relation: _Relation = _OPEN
            else:
                relation = self._relations[id(origin.expression)]
                used = self._protected_below(origin) if relation.kind == "rows" else set()
            subjects = frozenset((name, self._policy.tables[name].subject) for name in used)
            keys = (
                frozenset((name, key) for name in used for key in self._policy.tables[name].record_keys)
                | subjects
            )
            table = origin.name if isinstance(origin, exp.Table) and used else None
            found.append(_Source(alias, nullable, relation, table, keys, subjects))
        return found

    def _protected_below(self, scope: Scope) -> set[str]:
        return self._resolved.tables_below(scope) & set(self._policy.tables)

    def _distinct_people(self, select: exp.Select, rows: list[_Source]) -> list[_Source]:
        """Sources joined on a record key talk about the same person, so one of them is enough to count people."""
        by_alias = {item.alias: item for item in rows}
        kept = list(rows)
        for left, right in _column_links(select):
            for column, other in ((left, right), (right, left)):
                source, anchor = by_alias.get(column.table), by_alias.get(other.table)
                if (
                    source is None
                    or anchor is None
                    or source is anchor
                    or source not in kept
                    or anchor not in kept
                ):
                    continue
                mine, theirs = self._resolved.values(column), self._resolved.values(other)
                if anchor.nullable or not mine or not theirs or not theirs <= anchor.keys:
                    continue
                same_kind = self._kinds(source) == self._kinds(anchor)
                # The anchor's record belongs to one person. The source is about that person when it names the record
                # by its own subject (an emergency visit) or when both count the same kind of subject (patients).
                if (mine <= source.keys and same_kind) or (
                    mine <= source.subjects and not theirs <= anchor.subjects
                ):
                    kept.remove(source)
        return kept

    def _kinds(self, source: _Source) -> set[str]:
        return {self._policy.tables[table].label for table, _ in source.subjects}

    # -- subqueries outside FROM ---------------------------------------------------------------------------------------

    def _subqueries(self, scope: Scope, rows: list[_Source]) -> None:
        for inner in scope.subquery_scopes:
            relation = self._relations[id(inner.expression)]
            if relation.kind == "cohort":
                relation.floor()
            elif relation.kind == "rows" and not (rows and self._selects_same_people(inner, rows)):
                raise unprovable(
                    "a subquery picks single records and the outer query does not count them",
                    "Join the tables, or use IN / EXISTS on a patient or encounter id.",
                )

    def _selects_same_people(self, inner: Scope, rows: list[_Source]) -> bool:
        """`key IN (SELECT key ...)` or a correlated EXISTS on a key: the outer count is about the people picked."""
        query = inner.expression
        parent = query.parent
        while isinstance(parent, exp.Subquery | exp.Paren):
            parent = parent.parent
        outer = frozenset(key for item in rows for key in item.keys)
        tables = self._protected_below(inner)
        local = frozenset(key for key in self._facts.keys if key[0] in tables)
        if isinstance(parent, exp.In):
            target = parent.this.unnest()
            picked = projections(query, output_names(query)[0])
            return (
                isinstance(target, exp.Column)
                and _within(self._resolved.values(target), outer)
                and all(
                    isinstance(p.unalias(), exp.Column) and _within(self._resolved.values(p), local)
                    for p in picked
                )
            )
        if isinstance(parent, exp.Exists) and isinstance(query, exp.Select):
            for left, right in _column_links(query):
                for mine, theirs in ((left, right), (right, left)):
                    if (
                        mine.table in inner.selected_sources
                        and theirs.table not in inner.selected_sources
                        and _within(self._resolved.values(mine), local)
                        and _within(self._resolved.values(theirs), outer)
                    ):
                        return True
        return False

    # -- naming one person ---------------------------------------------------------------------------------------------

    def _single_person_filter(self) -> Violation | None:
        """A record id next to a literal picks one person, wherever it is written."""
        boundary = (
            exp.And, exp.Or, exp.Not, exp.Paren, exp.Query, exp.Alias, exp.If, exp.Case, exp.Where, exp.Having, exp.Join,
            exp.Group, exp.Order, exp.Ordered, exp.AggFunc, exp.Window,
        )  # fmt: skip
        for column in self._resolved.tree.find_all(exp.Column):
            if not self._resolved.values(column) & self._facts.keys:
                continue
            node: exp.Expr = column
            while node.parent is not None and not isinstance(node.parent, boundary):
                node = node.parent
            beside = [node, *own_nodes(node)]
            switch = isinstance(node.parent, exp.Case) and node.arg_key == "this"
            if switch or any(isinstance(item, exp.Literal) for item in beside):
                return security(
                    "single_person_filter",
                    f"{column.name} is matched with a fixed value, which picks out one record. That needs the reveal "
                    "permission and a stated purpose.",
                    column.name,
                )
        return None


def _within(origins: frozenset[Origin], keys: frozenset[Origin]) -> bool:
    return bool(origins) and origins <= keys


def _group_keys(select: exp.Select) -> list[exp.Expr]:
    group = select.args.get("group")
    return list(group.expressions) if group else []


def _join_conditions(select: exp.Select) -> list[exp.Expr]:
    where = select.args.get("where")
    found = [join.args["on"] for join in select.args.get("joins") or [] if join.args.get("on")]
    return [*found, where.this] if where else found


def _column_links(select: exp.Select) -> list[tuple[exp.Column, exp.Column]]:
    """`a.x = b.y` in ON and WHERE."""
    found: list[tuple[exp.Column, exp.Column]] = []
    for condition in _join_conditions(select):
        for part in conjuncts(condition):
            if isinstance(part, exp.EQ):
                left, right = part.this.unnest(), part.expression.unnest()
                if isinstance(left, exp.Column) and isinstance(right, exp.Column):
                    found.append((left, right))
    return found


def _deciding_expressions(select: exp.Select) -> list[exp.Expr]:
    """Everything that decides which rows exist or how they are grouped, ranked or labelled."""
    found: list[exp.Expr] = [*_join_conditions(select), *_group_keys(select)]
    if (having := select.args.get("having")) is not None:
        found.append(having.this)
    if (
        select.args.get("limit") is not None
        and select.args.get("order") is not None
        and select.parent is not None
    ):
        found.append(select.args["order"])
    for node in own_nodes(select):
        if isinstance(node, exp.Case):
            found += [branch.this for branch in node.args["ifs"]] + (
                [node.this] if node.args.get("this") else []
            )
        elif isinstance(node, exp.Filter | exp.Window):
            found.append(node)
    return found


def _is_linear(value: exp.Expr) -> bool:
    """Every group counts with a fixed weight, so none can be singled out."""
    value = value.unnest()
    if isinstance(value, exp.Column | exp.Literal | exp.Star):
        return True
    if isinstance(value, exp.Add | exp.Sub):
        return _is_linear(value.this) and _is_linear(value.expression)
    if isinstance(value, exp.Mul | exp.Div):
        return _is_linear(value.this) and not value.expression.find(exp.Column)
    if isinstance(value, exp.Neg | exp.Cast):
        return _is_linear(value.this)
    if isinstance(value, exp.Coalesce):
        return all(_is_linear(part) for part in (value.this, *value.expressions))
    return False


def _is_additive(item: exp.Expr, calls: Sequence[exp.Expr]) -> bool:
    return all(isinstance(call, _ADDITIVE) for call in calls) and item.find(exp.Div) is None


def _least(parts: Sequence[exp.Expr]) -> exp.Expr:
    """The smallest of the counts. Both engines skip NULLs in LEAST, and NULL here means nobody."""
    copies = [part.copy() for part in {part.sql(): part for part in parts}.values()]
    return (
        copies[0]
        if len(copies) == 1
        else exp.Least(this=copies[0], expressions=copies[1:], ignore_nulls=True)
    )
