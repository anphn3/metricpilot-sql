"""Shared fixtures. The warehouse is seeded once, before any worker starts; everything else is built per test."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from functools import cache

import pytest

from metricpilot.core.auth import principal_for
from metricpilot.semantic.access import AccessView
from metricpilot.semantic.config import TenantRegistry
from metricpilot.settings import PROJECT_ROOT, Settings
from metricpilot.sql.engine import DuckDBEngine, Execution
from metricpilot.sql.resultset import ResultSet, apply_k_anonymity
from metricpilot.sql.sandbox import GovernedQuery, SqlSandbox
from metricpilot.sql.verdict import Verdict
from scripts.seed_warehouses import seed_duckdb

WAREHOUSE = PROJECT_ROOT / "data" / "warehouse.duckdb"
SAAS, HOSPITAL = "saas-analytics", "hospital-ops"


def pytest_configure(config: pytest.Config) -> None:
    if not hasattr(config, "workerinput"):  # the controller, or the only process
        seed_duckdb(WAREHOUSE)


@cache
def load_registry() -> TenantRegistry:
    return TenantRegistry.load(PROJECT_ROOT / "configs" / "tenants")


def view_of(user_id: str, *, reveal: bool = False) -> AccessView:
    """The people of both demo tenants have different names, so a name is enough."""
    for tenant in load_registry():
        if tenant.user(user_id):
            return AccessView(tenant, principal_for(tenant, user_id), reveal)
    raise LookupError(user_id)


@pytest.fixture(scope="session")
def registry() -> TenantRegistry:
    return load_registry()


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, metricpilot_env="test")


@pytest.fixture
async def engine() -> AsyncIterator[DuckDBEngine]:
    engine = DuckDBEngine(WAREHOUSE)
    yield engine
    await engine.close()


class Desk:
    """One reader at the governed warehouse: check a statement, or check and run it."""

    def __init__(self, engine: DuckDBEngine, view: AccessView) -> None:
        self.engine, self.view = engine, view
        self.sandbox = SqlSandbox(view, engine.dialect)

    def check(self, sql: str) -> Verdict:
        return self.sandbox.check(sql)

    async def execute(self, sql: str) -> tuple[Verdict, Execution]:
        verdict = self.check(sql)
        assert verdict.status == "allowed", verdict.violations
        return verdict, await self.engine.run(
            GovernedQuery.from_verdict(verdict, self.view, self.engine.dialect)
        )

    async def ask(self, sql: str) -> ResultSet:
        verdict, execution = await self.execute(sql)
        if verdict.k_anonymity is None:
            return execution.result
        return apply_k_anonymity(execution.result, verdict.k_anonymity)


@pytest.fixture
def desk(engine: DuckDBEngine) -> Callable[..., Desk]:
    def open_desk(user_id: str, *, reveal: bool = False) -> Desk:
        return Desk(engine, view_of(user_id, reveal=reveal))

    return open_desk
