"""Turns SQL written by a model into SQL that is safe to run for one reader, or says why it cannot be.

    text -> parse -> allowlist -> table access -> name resolution -> column access -> cost -> k-anonymity
         -> scoped scans + row limit -> render -> verify

Nothing of the original text survives. What runs is generated from the checked tree, in which every physical table has
been replaced by `(SELECT <allowed columns> FROM t WHERE <tenant filter>)`: a restricted column is not filtered out of
the result, it does not exist inside the query.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import date
from difflib import get_close_matches

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.schema import MappingSchema

from metricpilot.semantic.access import AccessView
from metricpilot.semantic.compiler import full_schema, parse_fragment, restrict
from metricpilot.semantic.config import Table
from metricpilot.sql.cost import check_cost
from metricpilot.sql.definition import check_metrics
from metricpilot.sql.dialect import CANONICAL, Dialect, render
from metricpilot.sql.kanon import HIDDEN_PREFIX, protect
from metricpilot.sql.lint import lint
from metricpilot.sql.policy import check_nodes, check_statement, parse_statement, rows_asked_for
from metricpilot.sql.resolve import ResolvedQuery, output_names, projections
from metricpilot.sql.verdict import (
    FilterUse,
    GuardStop,
    KAnonymityPlan,
    MetricUse,
    OutputColumn,
    Rewrite,
    Verdict,
    Violation,
    denied,
    repairable,
    security,
)
from metricpilot.sql.verify import verify

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GovernedQuery:
    """The only thing an engine accepts. Built from an allowed verdict, so there is no way to run raw text."""

    sql: str
    plan_sql: str
    dialect: Dialect
    timeout_ms: int
    max_plan_rows: int
    ordered: bool = False

    @classmethod
    def from_verdict(cls, verdict: Verdict, view: AccessView, dialect: Dialect) -> GovernedQuery:
        if verdict.status != "allowed" or verdict.executable_sql is None or verdict.plan_sql is None:
            raise ValueError("only an allowed verdict can be executed")
        limits = view.tenant.guardrails
        return cls(
            verdict.executable_sql,
            verdict.plan_sql,
            dialect,
            limits.statement_timeout_ms,
            limits.max_plan_rows,
            verdict.ordered,
        )


class SqlSandbox:
    """Bound to one reader. Holds no state between statements."""

    def __init__(self, view: AccessView, dialect: Dialect) -> None:
        self._view = view
        self._dialect = dialect
        self._schema = full_schema(view.tenant)
        self._visible = MappingSchema(
            {name: {c.name: "text" for c in view.visible_columns(name)} for name in view.tables},
            dialect=CANONICAL,
        )

    def check(self, sql: str, *, advise: bool = True, metrics: Collection[str] = ()) -> Verdict:
        """`metrics` are the names the author says the statement uses. An output column named like a metric counts
        as well."""
        try:
            return self._check(sql, advise=advise, metrics=metrics)
        except GuardStop as stop:
            return Verdict.refused(stop.violations, revealed=self._view.reveal)
        except Exception:
            # A guard that crashed has not approved anything.
            logger.exception("the SQL guard failed; the statement is refused")
            violation = security("guard_error", "The query could not be checked, so it was not run.")
            return Verdict.refused([violation], revealed=self._view.reveal)

    def _check(self, sql: str, *, advise: bool, metrics: Collection[str]) -> Verdict:
        parsed = parse_statement(sql)
        if isinstance(parsed, list):
            raise GuardStop(*parsed)
        _stop_on(check_statement(parsed))
        _stop_on(check_nodes(parsed))
        tree = parsed.unnest() if isinstance(parsed, exp.Subquery) else parsed

        rewrites: list[Rewrite] = []
        self._fold_names(tree)
        self._check_tenant_column(tree)
        self._check_tables(tree)
        rewrites += self._pin_clock(tree)
        tree, wildcard = self._resolve_names(tree)
        rewrites += wildcard
        _stop_on(check_nodes(tree))  # resolution can turn a harmless-looking name into a whole-row reference

        resolved = ResolvedQuery(tree)
        self._check_columns(resolved)
        self._check_sensitive_values(resolved)
        _stop_on(check_cost(resolved, self._view.tenant.guardrails))
        advice: list[Violation] = []
        uses: list[MetricUse] = []
        table_filters: list[FilterUse] = []
        if advise:
            claimed = {*metrics, *output_names(tree)}
            kpis = [kpi for name, kpi in self._view.kpis.items() if name in claimed]
            advice, table_filters = lint(resolved, self._view.tables)
            uses, missing = check_metrics(resolved, self._view.tenant, kpis)
            told = {item.code.partition(":")[2] for item in advice}  # the same rule may stand in both places
            advice += [item for item in missing if item.code.partition(":")[2] not in told]
        reads = resolved.reads()
        columns = sorted({f"{scan.table}.{name}" for scan in resolved.scans for name in reads[id(scan.node)]})
        tables = sorted({scan.table for scan in resolved.scans})
        outputs = [_output(resolved, name) for name in output_names(tree)]

        plan = self._protect(resolved)
        if plan is not None:
            rewrites.append(_describe(plan))
        rewrites += self._scope_scans(tree)
        limit, added, note = self._clamp_limit(tree)
        rewrites += note

        executable = render(tree, self._dialect, self._schema)
        self._verify(executable, plan)
        return Verdict(
            status="allowed",
            advice=advice,
            rewrites=rewrites,
            governed_sql=render(tree, CANONICAL, self._schema, pretty=True),
            executable_sql=executable,
            plan_sql=render(_without_distinct_counts(tree), self._dialect, self._schema),
            tables=tables,
            columns=columns,
            outputs=outputs,
            metrics=uses,
            table_filters=table_filters,
            ordered=tree.args.get("order") is not None,
            row_limit=limit,
            limit_added=added,
            k_anonymity=plan,
            revealed=self._view.reveal,
        )

    # -- names ---------------------------------------------------------------------------------------------------------

    def _fold_names(self, tree: exp.Expr) -> None:
        """Quoted or not, a name means its lower-case form: DuckDB folds quoted names too, and so must the checks."""
        for node in tree.find_all(exp.Identifier):
            node.set("this", node.name.lower())
            if node.name.startswith(HIDDEN_PREFIX):
                raise GuardStop(
                    repairable("reserved_name", f"Names may not start with {HIDDEN_PREFIX}.", node.name)
                )
        for cte in tree.find_all(exp.CTE):
            if cte.alias in self._view.tenant.tables_by_name:
                raise GuardStop(
                    denied("table_not_available", f"{cte.alias} cannot be used as a name here.", cte.alias)
                )

    def _check_tenant_column(self, tree: exp.Expr) -> None:
        name = self._view.tenant.warehouse.tenant_column
        for node in tree.find_all(exp.Identifier):
            if node.name != name:
                continue
            if self._is_own_tenant_filter(node.find_ancestor(exp.Predicate)):
                message = "The tenant filter is added to every table automatically. Leave it out."
                raise GuardStop(repairable("tenant_filter_present", message, name))
            message = (
                "A query cannot choose or read the tenant. Every table is limited to your own organisation."
            )
            raise GuardStop(security("cross_tenant", message, name))

    def _is_own_tenant_filter(self, predicate: exp.Expr | None) -> bool:
        """`tenant = 'mine'` or `a.tenant = b.tenant`, as a plain condition. Next to an OR it is not a filter."""
        if not isinstance(predicate, exp.EQ):
            return False
        outer = predicate.parent
        while isinstance(outer, exp.And | exp.Paren):
            outer = outer.parent
        sides = (predicate.this, predicate.expression)
        own = all(
            isinstance(side, exp.Column) or (side.is_string and side.name == self._view.tenant.tenant_id)
            for side in sides
        )
        return own and isinstance(outer, exp.Where | exp.Join)

    def _check_tables(self, tree: exp.Expr) -> None:
        """Unknown and forbidden tables get the same answer, so the answer says nothing about what exists."""
        missing: dict[str, Violation] = {}
        for scope in traverse_scope(tree):
            for source in scope.sources.values():
                if isinstance(source, exp.Table) and source.name not in self._view.tables:
                    message = f"There is no table called {source.name} that you can read."
                    missing[source.name] = denied("table_not_available", message, source.name)
        _stop_on(list(missing.values()))

    def _pin_clock(self, tree: exp.Expr) -> list[Rewrite]:
        """`CURRENT_DATE` means the day of the snapshot, or "last month" would be empty in every old warehouse."""
        day: date = self._view.tenant.warehouse.as_of
        nodes = list(tree.find_all(exp.CurrentDate, exp.CurrentTimestamp, exp.Localtimestamp))
        for node in nodes:
            if isinstance(node, exp.CurrentDate):
                node.replace(exp.cast(exp.Literal.string(day.isoformat()), "date"))
            else:
                node.replace(exp.cast(exp.Literal.string(f"{day.isoformat()} 23:59:59"), "timestamp"))
        return (
            [Rewrite(kind="clock", message=f"Today means {day.isoformat()}, the day of the snapshot")]
            if nodes
            else []
        )

    def _resolve_names(self, tree: exp.Expr) -> tuple[exp.Expr, list[Rewrite]]:
        for node in tree.find_all(exp.Exists):
            inner = node.this.unnest() if isinstance(node.this, exp.Subquery) else node.this
            if isinstance(inner, exp.Select) and all(item.is_star for item in inner.selects):
                inner.set(
                    "expressions", [exp.Literal.number(1)]
                )  # EXISTS returns no columns, so * reads none
        rewrites = list(self._check_wildcards(tree))
        try:
            tree = qualify(
                tree,
                dialect=CANONICAL,
                schema=MappingSchema(
                    self._schema.mapping, visible=self._visible.mapping, dialect=CANONICAL, normalize=False
                ),
                quote_identifiers=False,
                identify=False,
            )
        except SqlglotError as exc:
            raise GuardStop(self._explain_unresolved(str(exc))) from exc
        for select in tree.find_all(exp.Select):
            self._separate_duplicates(select)
        for query in tree.find_all(exp.SetOperation):
            left, right = (len(output_names(side)) for side in (query.left, query.right))
            if left != right:
                message = (
                    f"{query.key.upper()} combines a query of {left} column(s) with one of {right}. "
                    "Both must return the same columns in the same order."
                )
                raise GuardStop(repairable("unequal_columns", message))
        return tree, rewrites

    def _check_wildcards(self, tree: exp.Expr) -> Iterator[Rewrite]:
        """`*` never carries a restricted column: it is refused or spelled out, as the tenant's policy says."""
        for scope in traverse_scope(tree):
            if not isinstance(scope.expression, exp.Select):
                continue
            for item in scope.expression.selects:
                if not item.is_star:
                    continue
                wanted = {item.table} if isinstance(item, exp.Column) else set(scope.selected_sources)
                for alias in wanted:
                    _, source = scope.selected_sources.get(alias, (None, None))
                    if not isinstance(source, exp.Table):
                        continue  # a derived table: its own wildcard has been checked where it is written
                    hidden = [column.name for column in self._view.hidden_columns(source.name)]
                    if not hidden:
                        continue
                    if self._view.tenant.guardrails.wildcard == "block":
                        message = (
                            f"* on {source.name} would include restricted columns. Name the columns you need."
                        )
                        raise GuardStop(security("wildcard_restricted", message, source.name))
                    yield Rewrite(
                        kind="wildcard",
                        message=f"* on {source.name} left out {len(hidden)} restricted column(s)",
                        table=source.name,
                        columns=hidden,
                    )

    @staticmethod
    def _separate_duplicates(select: exp.Select) -> None:
        """Two output columns of one name would let one hide behind the other."""
        seen: set[str] = set()
        for item in list(select.selects):
            name = item.alias_or_name
            if name in seen:
                number = 2
                while f"{name}_{number}" in seen:
                    number += 1
                item.replace(exp.alias_(item.unalias().copy(), f"{name}_{number}"))
                name = f"{name}_{number}"
            seen.add(name)

    def _explain_unresolved(self, detail: str) -> Violation:
        match = re.search(r"Column '\"?([^'\"]+)\"?'|Unknown column: \"?(\w+)|column \"?(\w+)", detail)
        name = next((group for group in match.groups() if group), "").split(".")[-1].lower() if match else ""
        if not name:
            return repairable("unresolved_name", detail.splitlines()[0])
        if any(
            name == column.name for table in self._view.tables for column in self._view.hidden_columns(table)
        ):
            return _restricted(name, None)
        homes = sorted(
            t for t in self._view.tables if any(c.name == name for c in self._view.visible_columns(t))
        )
        if homes:
            where = " or ".join(homes[:3])
            return repairable(
                "unknown_column", f"{name} is ambiguous or not in the FROM clause; it is in {where}.", name
            )
        known = sorted({c.name for table in self._view.tables for c in self._view.visible_columns(table)})
        close = get_close_matches(name, known, n=3, cutoff=0.6)
        hint = f" Did you mean {', '.join(close)}?" if close else ""
        return repairable("unknown_column", f"There is no column called {name}.{hint}", name)

    # -- access --------------------------------------------------------------------------------------------------------

    def _check_columns(self, resolved: ResolvedQuery) -> None:
        found: dict[tuple[str, str], Violation] = {}
        for column in resolved.tree.find_all(exp.Column):
            source = resolved.source_of(column)
            if isinstance(source, exp.Table):
                declared = self._view.tables[source.name].by_name.get(column.name)
                if declared is None:
                    raise GuardStop(
                        repairable(
                            "unknown_column",
                            f"{source.name} has no column called {column.name}.",
                            column.name,
                        )
                    )
                if not self._view.can_read(declared):
                    found[source.name, column.name] = _restricted(column.name, source.name)
            elif source is None and not self._is_output_reference(column):
                raise GuardStop(
                    repairable("unknown_column", f"{column.name} cannot be resolved.", column.name)
                )
        _stop_on(list(found.values()))

    @staticmethod
    def _is_output_reference(column: exp.Column) -> bool:
        """ORDER BY and DISTINCT ON may name an output column of their own query."""
        clause = column.find_ancestor(exp.Order, exp.Distinct)
        if column.table or clause is None or clause.parent is None:
            return False
        return column.name in output_names(clause.parent)

    def _check_sensitive_values(self, resolved: ResolvedQuery) -> None:
        """Rows withheld by a policy are simply not there; asking for them by name must not come back as "0"."""
        if self._view.reveal:
            return
        for column in resolved.tree.find_all(exp.Column):
            for table, name in resolved.origins(column):
                policy = self._view.tables[table].row_policy
                if (
                    policy is None
                    or policy.sensitive_values is None
                    or policy.sensitive_values.column != name
                ):
                    continue
                predicate = column.find_ancestor(exp.Predicate, exp.Case, exp.Query)
                if predicate is None or isinstance(predicate, exp.Query):
                    continue
                for literal in predicate.find_all(exp.Literal):
                    value = literal.name.lstrip("%_").upper()
                    if literal.is_string and value.startswith(policy.sensitive_values.prefixes):
                        raise GuardStop(
                            security("sensitive_value", f"{literal.name}: {policy.reason}.", name)
                        )

    def _protect(self, resolved: ResolvedQuery) -> KAnonymityPlan | None:
        policy = self._view.tenant.k_anonymity
        if policy is None or self._view.reveal:
            return None
        return protect(resolved, policy, self._view.tables)

    # -- rewriting -----------------------------------------------------------------------------------------------------

    def _scope_scans(self, tree: exp.Expr) -> list[Rewrite]:
        """Resolved afresh: the k-anonymity guard may have added columns and copied subqueries."""
        resolved = ResolvedQuery(tree)
        reads = resolved.reads()
        rewrites: dict[tuple[str, str], Rewrite] = {}
        warehouse = self._view.tenant.warehouse
        for scan in resolved.scans:
            table = self._view.tables[scan.table]
            names = [column.name for column in table.columns if column.name in reads[id(scan.node)]]
            columns: list[exp.Expr] = [exp.column(name) for name in names] or [
                exp.alias_(exp.Literal.number(1), f"{HIDDEN_PREFIX}row")
            ]
            inner = exp.select(*columns).from_(exp.Table(this=exp.to_identifier(table.name)))
            restrict(inner, self._scan_filter(table))
            alias = scan.node.args["alias"].this.copy()
            scan.node.replace(exp.Subquery(this=inner, alias=exp.TableAlias(this=alias)))
            rewrites["tenant_filter", table.name] = Rewrite(
                kind="tenant_filter",
                message=f"{warehouse.tenant_column} = '{self._view.tenant.tenant_id}' on every scan of {table.name}",
                table=table.name,
                columns=[warehouse.tenant_column],
            )
            if table.row_policy and not self._view.reveal:
                rewrites["row_policy", table.name] = Rewrite(
                    kind="row_policy", message=table.row_policy.reason, table=table.name
                )
        return list(rewrites.values())

    def _scan_filter(self, table: Table) -> list[exp.Expr]:
        tenant = exp.EQ(
            this=exp.column(self._view.tenant.warehouse.tenant_column),
            expression=exp.Literal.string(self._view.tenant.tenant_id),
        )
        return [tenant, *self._row_policy(table)]

    def _row_policy(self, table: Table) -> list[exp.Expr]:
        return [parse_fragment(table.row_policy.sql)] if table.row_policy and not self._view.reveal else []

    def _clamp_limit(self, tree: exp.Expr) -> tuple[int, bool, list[Rewrite]]:
        ceiling = self._view.tenant.guardrails.max_rows
        asked = rows_asked_for(tree.args.get("limit"))
        limit = min(asked, ceiling) if isinstance(asked, int) else ceiling
        tree.set("limit", exp.Limit(expression=exp.Literal.number(limit)))
        if limit == asked:
            return limit, False, []
        message = f"LIMIT {limit}" + (f" instead of {asked}" if isinstance(asked, int) else "")
        return limit, True, [Rewrite(kind="row_limit", message=message)]

    def _verify(self, sql: str, plan: KAnonymityPlan | None) -> None:
        readable = {name: {c.name for c in self._view.visible_columns(name)} for name in self._view.tables}
        if plan is not None and self._view.tenant.k_anonymity is not None:
            for name, protected in self._view.tenant.k_anonymity.tables.items():
                if name in readable:
                    readable[name].add(protected.subject)
        filters = {
            name: " AND ".join(item.sql(self._dialect) for item in policy)
            for name, table in self._view.tables.items()
            if (policy := self._row_policy(table))
        }
        verify(
            sql,
            self._dialect,
            tenant_column=self._view.tenant.warehouse.tenant_column,
            tenant_id=self._view.tenant.tenant_id,
            readable=readable,
            policy_filters=filters,
            max_rows=self._view.tenant.guardrails.max_rows,
        )


def _without_distinct_counts(tree: exp.Expr) -> exp.Expr:
    """DuckDB plans several COUNT(DISTINCT ...) as a chain of joins between the groups and multiplies their estimates
    into nonsense. The counters of the privacy guard must not make a cheap query look like a cartesian product."""
    copy = tree.copy()
    for node in copy.find_all(exp.Count):
        if isinstance(node.this, exp.Distinct):
            node.set("this", node.this.expressions[0].copy())
    return copy


def _stop_on(violations: list[Violation]) -> None:
    if violations:
        raise GuardStop(*violations)


def _restricted(column: str, table: str | None) -> Violation:
    place = f"{table}.{column}" if table else column
    message = f"{place} is restricted. It cannot be selected, filtered, counted or wrapped in a function."
    return security("restricted_column", message, column)


def _output(resolved: ResolvedQuery, name: str) -> OutputColumn:
    origins = {origin for item in projections(resolved.tree, name) for origin in resolved.origins(item)}
    return OutputColumn(name=name, sources=sorted(f"{table}.{column}" for table, column in origins))


def _describe(plan: KAnonymityPlan) -> Rewrite:
    parts = [f"Numbers about fewer than {plan.threshold} {plan.label} are withheld"]
    if plan.floors:
        parts.append(f"smaller groups are removed inside the query at {plan.floors} place(s)")
    return Rewrite(kind="k_anonymity", message="; ".join(parts))
