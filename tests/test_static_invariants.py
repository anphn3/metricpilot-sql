"""Rules about the source itself. They read the files, so a violation fails here even if no code path reaches it."""

from __future__ import annotations

import ast
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from metricpilot.settings import PROJECT_ROOT
from tests.conftest import load_registry

SRC = PROJECT_ROOT / "src" / "metricpilot"
SOURCES = sorted(SRC.rglob("*.py"))
PYTHON = [
    path
    for folder in ("src", "tests", "evals", "scripts")
    for path in sorted((PROJECT_ROOT / folder).rglob("*.py"))
    if path != Path(__file__)
]


def _tenant_names() -> set[str]:
    """Everything that belongs to a customer: taken from the tenant files, so a new tenant is covered as well."""
    names: set[str] = set()
    for tenant in load_registry():
        names |= {tenant.tenant_id, tenant.tenant_id.replace("-", "_"), tenant.display_name}
        names |= {table.name for table in tenant.tables}
        names |= {kpi.name for kpi in tenant.kpis}
        names |= {user.user_id for user in tenant.users} | {user.display_name for user in tenant.users}
        # Short or ordinary words ("dob", "acct_id") are left out: they are examples in comments, not branches.
        names |= {
            c.name for table in tenant.tables for c in table.columns if len(c.name) > 7 and "_" in c.name
        }
    return {name.casefold() for name in names}


def test_core_code_knows_no_customer() -> None:
    names = _tenant_names()
    assert len(names) > 80
    pattern = re.compile("|".join(rf"(?<![a-z0-9_]){re.escape(name)}(?![a-z0-9_])" for name in sorted(names)))
    found = [
        f"{path.relative_to(PROJECT_ROOT)}:{number}: {match.group()}"
        for path in SOURCES
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if (match := pattern.search(line.casefold()))
    ]
    assert found == []


def test_nothing_is_left_unfinished_or_skipped() -> None:
    unfinished = re.compile(
        r"\b(TODO|FIXME|XXX|HACK)\b|NotImplementedError|pytest\.(skip|mark\.skip|xfail|mark\.xfail)"
    )
    found = [
        f"{path.relative_to(PROJECT_ROOT)}:{number}"
        for path in PYTHON
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if unfinished.search(line)
    ]
    assert found == []


def test_no_file_names_somebodys_home_directory() -> None:
    """Every tracked file, pictures included: a path like that tells the world a user name."""
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=PROJECT_ROOT, capture_output=True, check=True)
    names = [name for name in listed.stdout.decode().split("\0") if name]
    assert len(names) > 100
    home = re.compile(rb"(?:\b[A-Za-z]:|/[a-z])?[\\/]+(?:Users|home)[\\/]+[A-Za-z0-9]")
    assert home.search(b"C:" + b"\\Users\\" + b"somebody")
    assert home.search(b"cd /c" + b"/Users/" + b"somebody")
    found = [
        name
        for name in names
        if (PROJECT_ROOT / name).is_file() and home.search((PROJECT_ROOT / name).read_bytes())
    ]
    assert found == []


def _imports(path: Path) -> Iterator[str]:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


@pytest.mark.parametrize("driver", ["duckdb", "asyncpg", "psycopg", "sqlite3"])
def test_only_the_engine_talks_to_a_warehouse_driver(driver: str) -> None:
    users = [path.name for path in SOURCES if any(name.split(".")[0] == driver for name in _imports(path))]
    assert users in ([], ["engine.py"])


def test_governed_queries_are_only_made_from_verdicts() -> None:
    """`GovernedQuery(...)` in src would be a way around the sandbox. The one constructor call is `cls(...)`."""
    calls = [
        f"{path.name}:{node.lineno}"
        for path in SOURCES
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "GovernedQuery"
    ]
    assert calls == []


def test_the_oracle_shares_no_code_with_the_system_it_checks() -> None:
    names = set(_imports(PROJECT_ROOT / "evals" / "oracle.py"))
    assert not [name for name in names if name.startswith("metricpilot")]
