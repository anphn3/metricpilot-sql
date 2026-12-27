"""The semantic layer as one person may read it."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel

from metricpilot.semantic.access import AccessView
from metricpilot.semantic.compiler import CANONICAL_DIALECT, compile_kpi, references
from metricpilot.semantic.config import (
    Column,
    ColumnType,
    Guardrails,
    Kpi,
    KpiParameter,
    Sensitivity,
    Table,
    Unit,
)


class RuleOut(BaseModel):
    id: str
    sql: str
    reason: str


class ColumnOut(BaseModel):
    name: str
    type: ColumnType
    description: str
    values: dict[str, str]  # stored code -> what it means
    sensitivity: Sensitivity
    readable: bool


class TableOut(BaseModel):
    name: str
    label: str
    entity: str
    description: str
    columns: list[ColumnOut]
    default_filters: list[RuleOut]
    aggregation_rules: list[str]
    withheld_rows: str | None  # why some rows are never shown without a stated purpose
    counts_people: str | None  # whose groups are too small to show below the threshold


class DimensionOut(BaseModel):
    name: str
    label: str


class MetricOut(BaseModel):
    name: str
    label: str
    description: str
    unit: Unit
    better: Literal["up", "down", "neutral"]
    also_called: list[str]
    sql: str
    measure: str
    filters: list[RuleOut]
    dimensions: list[DimensionOut]
    parameters: dict[str, KpiParameter]
    caveats: list[str]
    over_time: bool
    reads: dict[str, list[str]]  # table -> columns


class JoinOut(BaseModel):
    left: str
    right: str
    condition: str
    cardinality: str


class PrivacyOut(BaseModel):
    threshold: int
    complementary: bool
    tables: list[str]


class CatalogOut(BaseModel):
    tenant_id: str
    display_name: str
    industry: str
    description: str
    as_of: date
    fingerprint: str
    metrics: list[MetricOut]
    tables: list[TableOut]
    joins: list[JoinOut]
    closed_tables: int  # how many there are that this role cannot read, not which
    closed_metrics: int
    privacy: PrivacyOut | None
    guardrails: Guardrails


def catalog_of(view: AccessView) -> CatalogOut:
    tenant = view.tenant
    privacy = tenant.k_anonymity
    return CatalogOut(
        tenant_id=tenant.tenant_id,
        display_name=tenant.display_name,
        industry=tenant.industry,
        description=tenant.description,
        as_of=tenant.warehouse.as_of,
        fingerprint=tenant.fingerprint,
        metrics=[_metric(kpi, view) for kpi in view.kpis.values()],
        tables=[_table(table, view) for table in view.tables.values()],
        joins=[JoinOut(**join.model_dump()) for join in view.joins],
        closed_tables=len(tenant.tables) - len(view.tables),
        closed_metrics=len(tenant.kpis) - len(view.kpis),
        privacy=PrivacyOut(
            threshold=privacy.threshold,
            complementary=privacy.complementary,
            tables=[name for name in privacy.tables if name in view.tables],
        )
        if privacy
        else None,
        guardrails=tenant.guardrails,
    )


def _metric(kpi: Kpi, view: AccessView) -> MetricOut:
    tenant = view.tenant
    split = (kpi.default_dimension,) if kpi.default_dimension else ()
    query = compile_kpi(kpi, as_of=tenant.warehouse.as_of, dimensions=split)
    return MetricOut(
        name=kpi.name,
        label=kpi.label,
        description=kpi.description,
        unit=kpi.unit,
        better=kpi.better,
        also_called=list(kpi.synonyms),
        sql=query.sql(CANONICAL_DIALECT, pretty=True),
        measure=kpi.measure,
        filters=[RuleOut(id=item.id, sql=item.sql, reason=item.reason) for item in kpi.filters],
        dimensions=[DimensionOut(name=item.name, label=item.label) for item in kpi.dimensions],
        parameters=kpi.parameters,
        caveats=list(kpi.caveats),
        over_time=kpi.time is not None and kpi.time.kind == "event",
        reads={table: sorted(columns) for table, columns in references(tenant, kpi, split).items()},
    )


def _table(table: Table, view: AccessView) -> TableOut:
    privacy = view.tenant.k_anonymity
    protected = privacy.tables.get(table.name) if privacy else None
    return TableOut(
        name=table.name,
        label=table.label,
        entity=table.entity,
        description=table.description,
        columns=[_column(column, view) for column in table.columns],
        default_filters=[
            RuleOut(id=item.id, sql=item.sql, reason=item.reason) for item in table.default_filters
        ],
        aggregation_rules=[rule.reason for rule in table.aggregation_rules],
        withheld_rows=table.row_policy.reason if table.row_policy else None,
        counts_people=protected.label if protected else None,
    )


def _column(column: Column, view: AccessView) -> ColumnOut:
    return ColumnOut(
        name=column.name,
        type=column.type,
        description=column.description,
        values={code: words[0] for code, words in column.values.items() if words},
        sensitivity=column.sensitivity,
        readable=view.can_read(column),
    )
