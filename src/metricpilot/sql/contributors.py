"""Who stands behind one aggregate? The answer decides whether a number may be shown.

A group of a thousand patients is no protection for `SUM(CASE WHEN code = 'X' THEN 1 ELSE 0 END)`: that number is
about the two who have X. So every aggregate is cut into slices, conditions that select the rows it depends on, and
each slice has to hold nobody or at least k people. The other side of a yes/no condition is a slice as well, because
`COUNT(*)` minus the number gives it away.

What may stand inside an aggregate over people is an allowlist too: linear arithmetic, CASE, and time differences. A
string or rounding function can hide a yes/no question in a number that looks harmless, so it is refused.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from metricpilot.semantic.config import KAnonymity, Table
from metricpilot.sql.resolve import Origin, ResolvedQuery, projections
from metricpilot.sql.verdict import GuardStop, denied

COARSE_UNITS = {"MONTH", "QUARTER", "YEAR", "HOUR", "DOW", "ISODOW", "DAYOFWEEK"}
# These return a value somebody has, not a summary of everybody.
PICKS_ONE = (exp.Min, exp.Max, exp.PercentileDisc, exp.PercentileCont, exp.Median)
_SPREADS = (
    exp.Sum,
    exp.Avg,
    exp.Stddev,
    exp.StddevPop,
    exp.StddevSamp,
    exp.Variance,
    exp.VariancePop,
    exp.Corr,
)
_PREDICATES = (
    exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.In, exp.Between, exp.Like, exp.ILike, exp.Is, exp.Exists,
    exp.NullSafeEQ, exp.NullSafeNEQ, exp.And, exp.Or, exp.Not,
)  # fmt: skip


@dataclass(frozen=True)
class Slice:
    condition: exp.Expr
    never: bool = (
        False  # the people for whom the condition holds in no row, instead of those for whom it does in one
    )

    def people(self, person: exp.Expr) -> exp.Expr:
        """How many there are. Nobody is not a small group, so 0 becomes NULL and LEAST skips it."""
        matching = count_people(exp.Case(ifs=[exp.If(this=self.condition.copy(), true=person.copy())]))
        size = exp.Sub(this=count_people(person.copy()), expression=matching) if self.never else matching
        return exp.Nullif(this=size, expression=exp.Literal.number(0))


def count_people(person: exp.Expr) -> exp.Expr:
    return exp.Count(this=exp.Distinct(expressions=[person]))


def unprovable(
    detail: str, hint: str = "Group the protected tables in one plain SELECT ... GROUP BY."
) -> GuardStop:
    return GuardStop(
        denied("k_anonymity_unprovable", f"This cannot be checked for small groups: {detail}. {hint}")
    )


class Contributors:
    def __init__(self, resolved: ResolvedQuery, policy: KAnonymity, tables: dict[str, Table]) -> None:
        self._resolved = resolved
        self._policy = policy
        self._tables = tables
        self.keys: frozenset[Origin] = frozenset(
            (table, column)
            for table, item in policy.tables.items()
            for column in (item.subject, *item.record_keys)
        )

    # -- slices --------------------------------------------------------------------------------------------------------

    def slices(self, call: exp.Expr, optional: frozenset[str]) -> list[Slice]:
        """`optional` names the sources on the empty side of an outer join, whose columns can be NULL."""
        found = self._of(call, optional)
        wrapper = call.parent.parent if isinstance(call.parent, exp.WithinGroup) else call.parent
        if isinstance(wrapper, exp.Filter):
            only = wrapper.expression.this
            found = [Slice(exp.and_(only, item.condition), item.never) for item in found]
            found += _both(only)
        return found

    def _of(self, call: exp.Expr, optional: frozenset[str]) -> list[Slice]:
        if isinstance(call, exp.CountIf):
            return _both(call.this)
        found: list[Slice] = []
        for value in arguments(call):
            if isinstance(call, exp.Count):
                if self._never_null(value, optional):
                    continue
                counted = _not_null(value)
                found += _both(counted)
                if isinstance(call.this, exp.Distinct):
                    found += self._distinct(value)
                    if self._resolved.values(value) & self.keys:
                        found.append(Slice(counted, never=True))
            elif isinstance(call, PICKS_ONE):
                self._check_picked(call, value)
                found += [Slice(_not_null(value)), *self._discrete(value)]
            elif isinstance(call, _SPREADS):
                found += self._discrete(value)
                found.append(Slice(_not_null(value) if self._is_temporal(value) else _not_zero(value)))
            else:
                raise unprovable(f"{_name(call)} over single records")
        return found

    def _discrete(self, value: exp.Expr) -> list[Slice]:
        """The parts of a number that answer a yes/no question. An offset such as `flag + 1` does not hide them."""
        value = value.unnest()
        if isinstance(value, exp.Literal | exp.Null | exp.Interval) or self.is_duration(value):
            return []
        if isinstance(value, exp.Column):
            return _both(_not_zero(value)) if self._is_flag(value) else []
        if isinstance(value, exp.Cast) and isinstance(value.this.unnest(), _PREDICATES):
            return _both(value.this.unnest())
        if isinstance(value, exp.Neg | exp.Cast):
            return self._discrete(value.this)
        if isinstance(value, exp.Extract):
            return []
        if isinstance(value, exp.Coalesce):
            return [item for part in (value.this, *value.expressions) for item in self._discrete(part)]
        if isinstance(value, exp.Add | exp.Sub):
            return [*self._discrete(value.this), *self._discrete(value.expression)]
        if isinstance(value, exp.Mul | exp.Div):
            left, right = value.this.unnest(), value.expression.unnest()
            if right.find(exp.Column) and (isinstance(value, exp.Div) or left.find(exp.Column)):
                raise unprovable(
                    "an aggregate multiplies or divides columns", "Combine finished aggregates instead."
                )
            return [*self._discrete(left), *self._discrete(right)]
        if isinstance(value, exp.Case):
            return self._branches(value, self._discrete)
        name = value.sql_name() if isinstance(value, exp.Func) else value.key.upper()
        raise unprovable(
            f"{name} inside an aggregate", "Apply functions to the finished aggregate, or use CASE."
        )

    def _distinct(self, value: exp.Expr) -> list[Slice]:
        value = value.unnest()
        if isinstance(value, exp.Column | exp.Literal | exp.Null):
            return []
        if isinstance(value, exp.Case):
            return self._branches(value, self._distinct)
        if isinstance(value, exp.TimestampTrunc | exp.DateTrunc | exp.Extract | exp.Cast):
            return []
        raise unprovable(
            "COUNT(DISTINCT ...) over an expression", "Count a column, or CASE WHEN ... THEN column END."
        )

    @staticmethod
    def _branches(case: exp.Case, inside: Callable[[exp.Expr], list[Slice]]) -> list[Slice]:
        """Every branch of a CASE, and what falls through all of them."""
        found: list[Slice] = []
        earlier: list[exp.Expr] = []
        operand = case.args.get("this")
        for branch in case.args["ifs"]:
            condition = (
                exp.EQ(this=operand.copy(), expression=branch.this.copy()) if operand else branch.this.copy()
            )
            reached = exp.and_(*(_not_true(item) for item in earlier), condition)
            earlier.append(condition)
            found.append(Slice(reached))
            found += [
                Slice(exp.and_(reached, item.condition), item.never) for item in inside(branch.args["true"])
            ]
        rest = exp.and_(*(_not_true(item) for item in earlier))
        found.append(Slice(rest))
        if (default := case.args.get("default")) is not None:
            found += [Slice(exp.and_(rest, item.condition), item.never) for item in inside(default)]
        return found

    def _check_picked(self, call: exp.Expr, value: exp.Expr) -> None:
        texts = any(
            self._tables[table].by_name[column].type == "text"
            for table, column in self._resolved.values(value)
            if table in self._policy.tables
        )
        if self.shows_one_person(value) or (texts and not value.find(exp.Case)):
            raise GuardStop(
                denied(
                    "individual_value",
                    f"{_name(call)} over an id, a label or an exact date returns one person's value. "
                    "Use a count, an average or a month instead.",
                )
            )

    # -- facts about expressions ---------------------------------------------------------------------------------------

    def _types(self, value: exp.Expr) -> set[str]:
        return {self._tables[table].by_name[column].type for table, column in self._resolved.values(value)}

    def _is_temporal(self, value: exp.Expr) -> bool:
        return bool(self._types(value) & {"date", "timestamp"})

    def is_duration(self, value: exp.Expr) -> bool:
        """The difference of two dates says how long, not when."""
        value = value.unnest()
        if isinstance(value, exp.Extract):
            return self.is_duration(value.expression)
        if isinstance(value, exp.Cast):
            return self.is_duration(value.this)
        if isinstance(value, exp.Column):
            behind = self._behind(value)
            return bool(behind) and all(self.is_duration(item) for item in behind)
        if isinstance(value, exp.Mul | exp.Div):
            return not value.expression.find(exp.Column) and self.is_duration(value.this)
        if not isinstance(value, exp.Sub):
            return False
        return all(self._is_temporal(side) for side in (value.this, value.expression))

    def _behind(self, column: exp.Column) -> list[exp.Expr]:
        source = self._resolved.source_of(column)
        found = projections(source.expression, column.name) if isinstance(source, Scope) else []
        return [item.unalias() for item in found]

    def _is_flag(self, column: exp.Column) -> bool:
        """Could the column be a yes/no answer? In a derived table, whatever is not plainly a quantity may be one."""
        source = self._resolved.source_of(column)
        if isinstance(source, exp.Table):
            return self._tables[source.name].by_name[column.name].type == "flag"
        return any(self._may_be_flag(item) for item in self._behind(column))

    def _may_be_flag(self, value: exp.Expr) -> bool:
        value = value.unnest()
        if isinstance(value, exp.Literal) or self.is_duration(value):
            return False
        if isinstance(value, exp.Column):
            return self._is_flag(value)
        if isinstance(value, exp.Add | exp.Sub | exp.Mul | exp.Div):
            return self._may_be_flag(value.this) or self._may_be_flag(value.expression)
        return True

    def _never_null(self, value: exp.Expr, optional: frozenset[str]) -> bool:
        value = value.unnest()
        if isinstance(value, exp.Star | exp.Literal):
            return True
        if not isinstance(value, exp.Column) or value.table in optional:
            return False
        source = self._resolved.source_of(value)
        if not isinstance(source, exp.Table):
            return False
        return (source.name, value.name) in self.keys or value.name in self._tables[source.name].primary_key

    def is_record(self, key: exp.Expr) -> bool:
        key = key.unnest()
        return isinstance(key, exp.Column) and bool(self._resolved.values(key) & self.keys)

    def shows_one_person(self, value: exp.Expr) -> bool:
        """Does the value carry a quasi-identifier at full detail? A month is fine, a time stamp is not."""
        value = value.unalias().unnest()
        if (
            isinstance(value, exp.TimestampTrunc | exp.DateTrunc)
            and value.text("unit").upper() in COARSE_UNITS
        ):
            return False
        if isinstance(value, exp.Extract) and value.name.upper() in COARSE_UNITS:
            return False
        if self.is_duration(value) or isinstance(value, exp.Query):
            return False
        if isinstance(value, exp.Column):
            source = self._resolved.source_of(value)
            if isinstance(source, exp.Table):
                return self._tables[source.name].by_name[value.name].quasi_identifier
            return any(self.shows_one_person(item) for item in self._behind(value))
        if isinstance(value, exp.AggFunc) and not isinstance(value, PICKS_ONE):
            return False
        return any(self.shows_one_person(child) for child in value.iter_expressions())


def arguments(call: exp.Expr) -> list[exp.Expr]:
    if isinstance(call.parent, exp.WithinGroup):
        return [item.this for item in call.parent.expression.expressions]
    value = call.this
    if isinstance(value, exp.Distinct):
        return list(value.expressions)
    second = call.args.get("expression")
    return [item for item in (value, second) if isinstance(item, exp.Expr)]


def _name(node: exp.Expr) -> str:
    return node.sql_name() if isinstance(node, exp.Func) else node.key.upper()


def _operand(value: exp.Expr) -> exp.Expr:
    return value.copy() if isinstance(value, exp.Column | exp.Paren) else exp.paren(value.copy())


def _not_null(value: exp.Expr) -> exp.Expr:
    return exp.Not(this=exp.Is(this=_operand(value), expression=exp.Null()))


def _not_zero(value: exp.Expr) -> exp.Expr:
    return exp.NEQ(this=_operand(value), expression=exp.Literal.number(0))


def _not_true(condition: exp.Expr) -> exp.Expr:
    return exp.Not(this=exp.Is(this=exp.paren(condition.copy()), expression=exp.true()))


def _both(condition: exp.Expr) -> list[Slice]:
    return [Slice(condition), Slice(_not_true(condition))]
