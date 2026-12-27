"""Deterministic generators for the two legacy warehouses. Each module covers one industry's tables."""

from __future__ import annotations

from scripts.warehouse_data import hospital, saas
from scripts.warehouse_data.common import Dataset, merge

SEED_VERSION = "2026-12-27.1"


def build() -> Dataset:
    """Every table of both industries, with the rows of a neighbouring customer in each of them."""
    return merge(saas.build(), hospital.build())
