"""Embed the catalog of every tenant and role ahead of time: python -m scripts.index_catalog [--rebuild]

The API does this by itself on its first start. Run it by hand after switching EMBEDDER_PROVIDER, or while building an
image, so that the first request does not wait for a model download.
"""

from __future__ import annotations

import argparse
import sys
import time

from metricpilot.core.errors import MetricPilotError
from metricpilot.semantic.access import role_views
from metricpilot.semantic.config import TenantRegistry
from metricpilot.semantic.embeddings import VectorStore, build_embedder
from metricpilot.semantic.linker import SchemaLinker
from metricpilot.settings import get_settings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rebuild", action="store_true", help="throw away the stored vectors first")
    arguments = parser.parse_args()
    settings = get_settings()
    path = settings.embedding_store_path
    if arguments.rebuild and path is not None:
        path.unlink(missing_ok=True)
    started = time.perf_counter()
    try:
        embedder = build_embedder(settings)
        linker = SchemaLinker(embedder, store=VectorStore(embedder, path))
        count = linker.prepare(role_views(TenantRegistry.load(settings.tenants_dir)))
    except MetricPilotError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    print(f"{count} catalog texts, {embedder.name}, {time.perf_counter() - started:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
