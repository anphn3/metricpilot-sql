"""What one principal may see of a tenant's semantic model.

The schema linker, the prompt builder, the catalog API and the SQL sandbox all take an `AccessView`, never the raw
model, so a table or column that is not in the view has no way into a prompt, a trace or a scan.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cached_property
from types import MappingProxyType

from metricpilot.core.auth import Principal, principal_for
from metricpilot.semantic.compiler import references
from metricpilot.semantic.config import Column, Join, Kpi, KpiDimension, Table, TenantModel

ViewKey = tuple[str, str, frozenset[str], int, bool]

# Resolving every metric takes 100 ms and depends on nothing but the key. Shared between requests, so read-only.
_KPIS: dict[ViewKey, Mapping[str, Kpi]] = {}
_MAX_VIEWS = 256  # what-if models have fingerprints of their own and would pile up


@dataclass(frozen=True)
class AccessView:
    tenant: TenantModel
    principal: Principal
    # Break-glass: the principal holds `reveal_pii` and stated a purpose for this one query.
    reveal: bool = False

    def __post_init__(self) -> None:
        if self.principal.tenant_id != self.tenant.tenant_id:
            raise ValueError("a principal can only view its own tenant")
        if self.reveal and not self.principal.has("reveal_pii"):
            raise ValueError("reveal needs the reveal_pii permission")

    @cached_property
    def tables(self) -> dict[str, Table]:
        return {t.name: t for t in self.tenant.tables if t.name in self.principal.tables}

    def can_read(self, column: Column) -> bool:
        if column.clearance > self.principal.clearance:
            return False
        return self.reveal or not column.restricted

    def visible_columns(self, table: str) -> tuple[Column, ...]:
        declared = self.tables.get(table)
        return tuple(c for c in declared.columns if self.can_read(c)) if declared else ()

    def hidden_columns(self, table: str) -> tuple[Column, ...]:
        declared = self.tables.get(table)
        return tuple(c for c in declared.columns if not self.can_read(c)) if declared else ()

    @cached_property
    def kpis(self) -> Mapping[str, Kpi]:
        """A KPI is visible when everything it reads is, its date included; its dimensions are filtered the same way."""
        known = _KPIS.get(self.cache_key)
        if known is None:
            if len(_KPIS) >= _MAX_VIEWS:
                _KPIS.clear()
            known = _KPIS[self.cache_key] = MappingProxyType(self._visible_kpis())
        return known

    def _visible_kpis(self) -> dict[str, Kpi]:
        visible: dict[str, Kpi] = {}
        for kpi in self.tenant.kpis:
            if not self._readable(references(self.tenant, kpi, dated=True)):
                continue
            dimensions = tuple(d for d in kpi.dimensions if self._dimension_ok(kpi, d))
            if kpi.default_dimension and kpi.default_dimension not in {d.name for d in dimensions}:
                continue
            visible[kpi.name] = kpi.model_copy(update={"dimensions": dimensions})
        return visible

    @cached_property
    def joins(self) -> tuple[Join, ...]:
        return tuple(j for j in self.tenant.joins if j.left in self.tables and j.right in self.tables)

    def _dimension_ok(self, kpi: Kpi, dimension: KpiDimension) -> bool:
        return self._readable(references(self.tenant, kpi, (dimension.name,)))

    def _readable(self, used: dict[str, frozenset[str]]) -> bool:
        for table, columns in used.items():
            declared = self.tables.get(table)
            if declared is None or not all(self.can_read(declared.by_name[name]) for name in columns):
                return False
        return True

    @cached_property
    def cache_key(self) -> ViewKey:
        """Everything that decides what a view shows. Two people with the same rights share what is built from it."""
        who = self.principal
        return (self.tenant.tenant_id, self.tenant.fingerprint, who.tables, who.clearance, self.reveal)


def role_views(tenants: Iterable[TenantModel]) -> Iterator[AccessView]:
    """One view per role, revealed where the role may do that: every catalog that can ever be searched."""
    for tenant in tenants:
        by_role = {user.role: user.user_id for user in tenant.users}
        for user_id in by_role.values():
            principal = principal_for(tenant, user_id)
            yield AccessView(tenant, principal)
            if principal.has("reveal_pii"):
                yield AccessView(tenant, principal, reveal=True)
