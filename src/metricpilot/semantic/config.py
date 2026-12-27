"""The declarative semantic layer: one validated YAML file per tenant.

Everything that makes a customer different lives here: legacy tables, coded values, governed KPI definitions, who may
see what, which rows need a clearance, and how small a patient group may get before its numbers are withheld. Core
code never branches on a tenant.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from metricpilot.core.errors import ConfigError
from metricpilot.core.jsonutil import sha256_hex

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z_][a-z0-9_]{0,62}$")]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# flag: an integer that is 0 or 1. The privacy guard has to know that a sum over it is a head count.
ColumnType = Literal["text", "integer", "bigint", "numeric", "date", "timestamp", "flag"]
Sensitivity = Literal["none", "pii", "phi", "confidential"]
Permission = Literal["reveal_pii", "approve_verified_queries", "run_simulator", "view_all_runs"]
Cardinality = Literal["one_to_one", "many_to_one", "one_to_many", "many_to_many"]
Unit = Literal["usd", "percent", "count", "days", "minutes", "months"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Self:
        """Pydantic copies cached properties along. A changed definition must not keep the old fingerprint."""
        copied = super().model_copy(update=update, deep=deep)
        for name in set(copied.__dict__) - set(type(self).model_fields):
            del copied.__dict__[name]
        return copied


class Column(_Model):
    name: Identifier
    type: ColumnType
    description: Text
    synonyms: tuple[Text, ...] = ()
    values: dict[str, tuple[Text, ...]] = Field(
        default_factory=dict
    )  # stored code -> words people use for it
    sensitivity: Sensitivity = "none"
    clearance: int = Field(default=0, ge=0, le=9)
    # With other columns it can single a person out (a birth year, an admission time).
    quasi_identifier: bool = False

    @property
    def restricted(self) -> bool:
        return self.sensitivity != "none"


class DefaultFilter(_Model):
    """Rows that never count unless a question asks for them: soft deletes, test accounts, cancelled visits."""

    id: Identifier
    sql: Text
    reason: Text
    # A closed ward still has a name: joined only to label rows of another table, the table needs no filter.
    unless_lookup: bool = False


class AggregationRule(_Model):
    """A sum over these columns is wrong unless the query also looks at the required ones (currency, event id)."""

    id: Identifier
    when_aggregating: tuple[Identifier | Literal["*"], ...] = Field(
        min_length=1
    )  # "*": any aggregate, COUNT(*) too
    require_columns: tuple[Identifier, ...] = Field(min_length=1)
    reason: Text


class SensitiveValues(_Model):
    column: Identifier
    prefixes: tuple[Text, ...] = Field(min_length=1)


class RowPolicy(_Model):
    """Rows withheld from everyone who has not revealed restricted data for a stated purpose."""

    id: Identifier
    sql: Text
    reason: Text
    # Asking for one of these by name is refused outright: silently counting zero would be a wrong answer.
    sensitive_values: SensitiveValues | None = None


class Table(_Model):
    name: Identifier
    label: Text
    description: Text
    entity: Text  # what one row is, in the plural ("support tickets")
    synonyms: tuple[Text, ...] = ()
    primary_key: tuple[Identifier, ...] = Field(min_length=1)
    columns: tuple[Column, ...] = Field(min_length=1)
    default_filters: tuple[DefaultFilter, ...] = ()
    aggregation_rules: tuple[AggregationRule, ...] = ()
    row_policy: RowPolicy | None = None

    @cached_property
    def by_name(self) -> dict[str, Column]:
        return {column.name: column for column in self.columns}

    @model_validator(mode="after")
    def _check(self) -> Table:
        names = [column.name for column in self.columns]
        if len(set(names)) != len(names):
            raise ValueError(f"{self.name}: duplicate column")
        used = set(self.primary_key)
        for rule in self.aggregation_rules:
            used |= {*rule.when_aggregating, *rule.require_columns} - {"*"}
        if self.row_policy and self.row_policy.sensitive_values:
            used.add(self.row_policy.sensitive_values.column)
        if missing := used - set(names):
            raise ValueError(f"{self.name}: unknown column(s) {sorted(missing)}")
        return self


class Join(_Model):
    left: Identifier
    right: Identifier
    condition: Text  # written with table names as qualifiers; "on" is a boolean in YAML 1.1
    cardinality: Cardinality


class KpiParameter(_Model):
    label: Text
    default: int | float
    minimum: int | float
    maximum: int | float

    @model_validator(mode="after")
    def _check(self) -> KpiParameter:
        if not self.minimum <= self.default <= self.maximum:
            raise ValueError("a parameter's default must lie between its minimum and maximum")
        return self


class KpiCte(_Model):
    name: Identifier
    sql: Text


class KpiFilter(_Model):
    id: Identifier
    sql: Text
    reason: Text
    in_ctes: tuple[Identifier, ...] = ()  # applied inside these CTEs instead of the outer query


class KpiDimension(_Model):
    name: Identifier
    label: Text
    sql: Text
    join: Text | None = None  # joined only when the dimension is used
    synonyms: tuple[Text, ...] = ()


class KpiTime(_Model):
    label: Text
    # event: any period can be filtered or grouped. snapshot: the KPI is a state on one day (default: the as-of day).
    kind: Literal["event", "snapshot"] = "event"
    # The column that carries the date. A snapshot may do without: its fragments use :as_of themselves.
    sql: Text | None = None

    @model_validator(mode="after")
    def _check(self) -> KpiTime:
        if self.kind == "event" and self.sql is None:
            raise ValueError("an event KPI needs a date column")
        return self


class Kpi(_Model):
    name: Identifier
    label: Text
    description: Text
    unit: Unit
    better: Literal["up", "down", "neutral"] = "neutral"
    synonyms: tuple[Text, ...] = ()
    caveats: tuple[Text, ...] = ()
    parameters: dict[Identifier, KpiParameter] = Field(default_factory=dict)
    ctes: tuple[KpiCte, ...] = ()
    source: Text  # what follows FROM, joins included
    measure: Text
    filters: tuple[KpiFilter, ...] = ()
    dimensions: tuple[KpiDimension, ...] = ()
    time: KpiTime | None = None
    default_dimension: Identifier | None = None  # for KPIs that only make sense as a breakdown

    @model_validator(mode="after")
    def _check(self) -> Kpi:
        for kind, names in (
            ("filter", [item.id for item in self.filters]),
            ("dimension", [item.name for item in self.dimensions]),
            ("CTE", [item.name for item in self.ctes]),
        ):
            if len(set(names)) != len(names):
                raise ValueError(f"{self.name}: duplicate {kind}")
        if missing := {name for f in self.filters for name in f.in_ctes} - {cte.name for cte in self.ctes}:
            raise ValueError(f"{self.name}: a filter names unknown CTE(s) {sorted(missing)}")
        if self.default_dimension and self.default_dimension not in {d.name for d in self.dimensions}:
            raise ValueError(f"{self.name}: unknown default dimension {self.default_dimension!r}")
        return self

    def dimension(self, name: str) -> KpiDimension:
        for item in self.dimensions:
            if item.name == name:
                return item
        raise ConfigError(f"KPI {self.name} has no dimension {name!r}")


class ProtectedTable(_Model):
    subject: Identifier  # the column that says whose record a row is
    # Columns that point at one record of one subject. Grouping by one of them is still row-level data.
    record_keys: tuple[Identifier, ...] = ()
    label: Text = "patients"


class KAnonymity(_Model):
    threshold: int = Field(ge=2, le=100)
    # When exactly one cell is withheld, withhold the next smallest too, or the total gives it away.
    complementary: bool = True
    tables: dict[Identifier, ProtectedTable] = Field(min_length=1)


class Role(_Model):
    name: Identifier
    label: Text
    clearance: int = Field(ge=0, le=9)
    tables: tuple[Identifier, ...] = Field(min_length=1)
    permissions: tuple[Permission, ...] = ()


class User(_Model):
    user_id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{1,63}$")]
    display_name: Text
    title: Text
    role: Identifier


class Guardrails(_Model):
    max_rows: int = Field(default=500, ge=1, le=10_000)
    statement_timeout_ms: int = Field(default=8_000, ge=50, le=120_000)
    max_joins: int = Field(default=8, ge=0, le=30)
    max_subquery_depth: int = Field(default=5, ge=1, le=12)
    max_plan_rows: int = Field(default=5_000_000, ge=1_000)
    # expand: `*` becomes the columns the reader may see. block: refuse `*` on a table that holds restricted columns.
    wildcard: Literal["expand", "block"] = "expand"


class RouterRules(_Model):
    """Which model tier writes the SQL. Everything not named here goes to the fast tier."""

    frontier_if_comparison: bool = True
    frontier_if_no_metric: bool = False
    frontier_if_tables_over: int = Field(default=4, ge=1)  # tables among the ten best matches
    frontier_from_attempt: int = Field(default=2, ge=1, le=3)


class Warehouse(_Model):
    tenant_column: Identifier = "tenant_id"
    as_of: date  # the day the snapshot was taken; "last month" counts back from here


class TenantModel(_Model):
    tenant_id: Slug
    display_name: Text
    industry: Text
    description: Text
    warehouse: Warehouse
    guardrails: Guardrails = Guardrails()
    router: RouterRules = RouterRules()
    roles: tuple[Role, ...] = Field(min_length=1)
    users: tuple[User, ...] = Field(min_length=1)
    tables: tuple[Table, ...] = Field(min_length=1)
    joins: tuple[Join, ...] = ()
    kpis: tuple[Kpi, ...] = ()
    k_anonymity: KAnonymity | None = None

    @model_validator(mode="after")
    def _check(self) -> TenantModel:
        tables = {table.name for table in self.tables}
        roles = {role.name for role in self.roles}
        for kind, names in (
            ("table", [t.name for t in self.tables]),
            ("role", [r.name for r in self.roles]),
            ("user", [u.user_id for u in self.users]),
            ("KPI", [k.name for k in self.kpis]),
        ):
            if len(set(names)) != len(names):
                raise ValueError(f"duplicate {kind}")
        for role in self.roles:
            if missing := set(role.tables) - tables:
                raise ValueError(f"role {role.name}: unknown table(s) {sorted(missing)}")
        for user in self.users:
            if user.role not in roles:
                raise ValueError(f"user {user.user_id}: unknown role {user.role!r}")
        for join in self.joins:
            if missing := {join.left, join.right} - tables:
                raise ValueError(f"join {join.left} -> {join.right}: unknown table(s) {sorted(missing)}")
        for table in self.tables:
            if self.warehouse.tenant_column in table.by_name:
                raise ValueError(
                    f"{table.name}: do not declare {self.warehouse.tenant_column}; the sandbox owns that column"
                )
        if self.k_anonymity:
            for name, protected in self.k_anonymity.tables.items():
                declared = self.table(name).by_name if name in tables else {}
                if missing := {protected.subject, *protected.record_keys} - set(declared):
                    raise ValueError(f"k_anonymity: {name} does not declare {sorted(missing)}")
        return self

    @cached_property
    def tables_by_name(self) -> dict[str, Table]:
        return {table.name: table for table in self.tables}

    @cached_property
    def kpis_by_name(self) -> dict[str, Kpi]:
        return {kpi.name: kpi for kpi in self.kpis}

    def table(self, name: str) -> Table:
        for table in self.tables:
            if table.name == name:
                return table
        raise ConfigError(f"{self.tenant_id} has no table {name!r}")

    def kpi(self, name: str) -> Kpi:
        try:
            return self.kpis_by_name[name]
        except KeyError:
            raise ConfigError(f"{self.tenant_id} has no KPI {name!r}") from None

    def role(self, name: str) -> Role:
        for role in self.roles:
            if role.name == name:
                return role
        raise ConfigError(f"{self.tenant_id} has no role {name!r}")

    def user(self, user_id: str) -> User | None:
        return next((user for user in self.users if user.user_id == user_id), None)

    @cached_property
    def fingerprint(self) -> str:
        """Changes when a definition changes; people, roles and guardrails are not part of what a query means."""
        return sha256_hex(
            {
                "as_of": self.warehouse.as_of,
                "tables": [table.model_dump(mode="json") for table in self.tables],
                "joins": [join.model_dump(mode="json") for join in self.joins],
                "kpis": [kpi.model_dump(mode="json") for kpi in self.kpis],
            }
        )[:16]

    def definition_hash(self, kind: Literal["kpi", "table"], name: str) -> str | None:
        """The hash of one definition, or None when the tenant no longer declares it."""
        item = self.kpis_by_name.get(name) if kind == "kpi" else self.tables_by_name.get(name)
        return sha256_hex(item.model_dump(mode="json"))[:16] if item is not None else None


class TenantRegistry:
    def __init__(self, tenants: list[TenantModel]) -> None:
        self._tenants: dict[str, TenantModel] = {}
        for tenant in tenants:
            self.add(tenant)

    @classmethod
    def load(cls, directory: Path) -> TenantRegistry:
        paths = sorted(directory.glob("*.yaml"))
        if not paths:
            raise ConfigError(f"no tenant files in {directory}")
        return cls([load_tenant(path) for path in paths])

    def add(self, tenant: TenantModel) -> None:
        if tenant.tenant_id in self._tenants:
            raise ConfigError(f"tenant {tenant.tenant_id!r} is declared twice")
        self._tenants[tenant.tenant_id] = tenant

    def get(self, tenant_id: str) -> TenantModel:
        try:
            return self._tenants[tenant_id]
        except KeyError:
            raise ConfigError(f"unknown tenant {tenant_id!r}") from None

    def __iter__(self) -> Iterator[TenantModel]:
        return iter(self._tenants.values())


def load_tenant(path: Path) -> TenantModel:
    from metricpilot.semantic.compiler import check_definitions  # the compiler imports this module

    try:
        tenant = TenantModel.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise ConfigError(f"invalid tenant file {path.name}: {exc}") from exc
    check_definitions(tenant)
    return tenant
