"""Builds everything a process needs from its settings, and closes it again."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from metricpilot.agent.memory import VerifiedQueries
from metricpilot.agent.simulator import Simulator
from metricpilot.agent.workflow import Copilot
from metricpilot.core.auth import TokenService
from metricpilot.governance.seal import Sealer
from metricpilot.governance.store import Store
from metricpilot.llm.base import LLMClient
from metricpilot.llm.catalog import ModelCatalog
from metricpilot.llm.factory import build_llm
from metricpilot.semantic.access import role_views
from metricpilot.semantic.config import TenantRegistry
from metricpilot.semantic.embeddings import VectorStore, build_embedder
from metricpilot.semantic.linker import SchemaLinker
from metricpilot.semantic.rerank import build_reranker
from metricpilot.settings import Settings
from metricpilot.sql.engine import WarehouseEngine, build_engine

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Services:
    settings: Settings
    registry: TenantRegistry
    models: ModelCatalog
    engine: WarehouseEngine
    linker: SchemaLinker
    llm: LLMClient
    store: Store
    tokens: TokenService
    copilot: Copilot
    simulator: Simulator
    approvals: VerifiedQueries


@asynccontextmanager
async def open_services(settings: Settings) -> AsyncIterator[Services]:
    """Stops here, not at the first question, when a tenant file is invalid, a warehouse file is missing, a live
    provider has no spend ceiling, or stored vectors were made by another embedder."""
    registry = TenantRegistry.load(settings.tenants_dir)
    models = ModelCatalog.load(settings.models_config_path)
    embedder = build_embedder(settings)
    linker = SchemaLinker(
        embedder, build_reranker(settings), VectorStore(embedder, settings.embedding_store_path)
    )
    await asyncio.to_thread(linker.prepare, role_views(registry))
    llm = build_llm(settings, models)
    engine = build_engine(settings)
    store = Store(settings.database_url, Sealer(settings.seal_key()))
    try:
        await store.create_schema()
        if abandoned := await store.close_abandoned_runs():
            logger.warning("closed %d runs that an earlier process left unfinished", abandoned)
        yield Services(
            settings=settings,
            registry=registry,
            models=models,
            engine=engine,
            linker=linker,
            llm=llm,
            store=store,
            tokens=TokenService(settings.auth_secret.get_secret_value(), settings.token_ttl_minutes),
            copilot=Copilot(registry, engine, linker, llm, store),
            simulator=Simulator(engine, store),
            approvals=VerifiedQueries(store, engine),
        )
    finally:
        await store.close()
        await engine.close()
        await llm.close()
