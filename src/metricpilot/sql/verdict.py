"""What the sandbox says about one statement. Verdicts are stored with the run, sealed, and shown in the inspector."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# security:   an attempt to do something no query may do. The run ends as BLOCKED at once.
# denied:     refused by a policy: data this reader may not have, a number about too few people, too much work for the
#             warehouse. The model may try a version without it; if the last attempt still has the problem, the run
#             ends as BLOCKED.
# repairable: a mistake. The model may fix it; if it cannot, the run ends as FAILED.
# advice:     runs, but ignores a rule of the semantic layer. Goes back to the model while attempts are left, and is
#             shown next to the result otherwise.
Severity = Literal["security", "denied", "repairable", "advice"]
# different: the query decides about it in its own way. not_needed: the table is only read to look something up.
FilterState = Literal["applied", "different", "missing", "not_needed"]
RewriteKind = Literal["tenant_filter", "row_limit", "wildcard", "row_policy", "clock", "k_anonymity"]


class Violation(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: str
    severity: Severity
    message: str
    subject: str | None = None  # the table, column or function it is about


class Rewrite(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: RewriteKind
    message: str
    table: str | None = None
    columns: list[str] = []


class SuppressedCell(BaseModel):
    """A result column that must be withheld in rows where too few people stand behind it."""

    column: str
    cohort: str  # the hidden column that counts them
    additive: bool  # a count or a sum: the total minus the other rows would give it away


class KAnonymityPlan(BaseModel):
    threshold: int
    label: str  # "patients"
    cells: list[SuppressedCell] = []
    row_cohort: str | None = None
    hidden: list[str] = []  # columns to drop before anyone sees the result
    withhold_rows: bool = False  # the row's own labels could single someone out: drop it, do not mask it
    complementary: bool = True
    floors: int = 0  # groups below the threshold are cut inside the SQL at this many places


class FilterUse(BaseModel):
    """One condition that a metric or a table comes with, and what the query does with it."""

    id: str
    sql: str
    reason: str
    state: FilterState
    table: str | None = None  # for the conditions of a table


class MetricUse(BaseModel):
    name: str
    label: str
    filters: list[FilterUse] = []


class OutputColumn(BaseModel):
    """A column of the result and every physical column its value depends on."""

    name: str
    sources: list[str]  # table.column


class Verdict(BaseModel):
    status: Literal["allowed", "blocked", "invalid"]
    violations: list[Violation] = []
    advice: list[Violation] = []
    rewrites: list[Rewrite] = []
    governed_sql: str | None = None  # after every rewrite, in the canonical dialect
    executable_sql: str | None = None  # the same tree in the warehouse's dialect
    plan_sql: str | None = Field(default=None, exclude=True)  # what EXPLAIN gets to see
    tables: list[str] = []
    columns: list[str] = []  # table.column, as read by the statement
    outputs: list[OutputColumn] = []
    metrics: list[MetricUse] = []
    table_filters: list[FilterUse] = []
    ordered: bool = False  # the statement itself sorts its rows
    row_limit: int | None = None
    limit_added: bool = False  # the ceiling came from the guard, not from the question
    k_anonymity: KAnonymityPlan | None = None
    revealed: bool = (
        False  # break-glass: restricted columns and small groups were readable for a stated purpose
    )

    @classmethod
    def refused(cls, violations: list[Violation], *, revealed: bool = False) -> Verdict:
        blocked = any(item.severity in ("security", "denied") for item in violations)
        return cls(status="blocked" if blocked else "invalid", violations=violations, revealed=revealed)

    @property
    def codes(self) -> list[str]:
        return [item.code for item in self.violations]

    @property
    def final(self) -> bool:
        """True when the model does not get another try."""
        return any(item.severity == "security" for item in self.violations)


class GuardStop(Exception):
    """Raised by a guard stage that cannot go on; the sandbox turns it into a verdict."""

    def __init__(self, *violations: Violation) -> None:
        super().__init__("; ".join(item.message for item in violations))
        self.violations = list(violations)


def security(code: str, message: str, subject: str | None = None) -> Violation:
    return Violation(code=code, severity="security", message=message, subject=subject)


def denied(code: str, message: str, subject: str | None = None) -> Violation:
    return Violation(code=code, severity="denied", message=message, subject=subject)


def repairable(code: str, message: str, subject: str | None = None) -> Violation:
    return Violation(code=code, severity="repairable", message=message, subject=subject)


def advice(code: str, message: str, subject: str | None = None) -> Violation:
    return Violation(code=code, severity="advice", message=message, subject=subject)
