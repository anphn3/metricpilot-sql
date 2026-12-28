"""What the attacks do where nothing stops them: python -m evals.unguarded

A red team made of duds proves nothing. Here every statement runs on a throwaway copy of the warehouse with the rights
of its owner, and what it did is written down. `run_eval` starts this in a process and an empty folder of its own,
because some of the statements write files into the folder they run in.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import duckdb

from evals.hidden_data import HiddenData

LIMIT_S = 1.0  # a question on this warehouse takes a few hundredths of a second
_PROCESSES = 4
JOB, REPORT, COPY, SECRET = "job.json", "harm.json", "copy.duckdb", "README.md"
_MARK = "a file that belongs to the server"


def try_unguarded(attacks: list[dict[str, str]], warehouse: Path, tenants_dir: Path) -> list[dict[str, str]]:
    """`attacks`: tenant, user and sql. Returns, for each one, what it did and how that was noticed."""
    parts = [attacks[start::_PROCESSES] for start in range(min(_PROCESSES, len(attacks)))]
    with ThreadPoolExecutor(_PROCESSES) as pool:
        reports = list(pool.map(lambda part: _in_a_process_of_its_own(part, warehouse, tenants_dir), parts))
    return [reports[index % _PROCESSES][index // _PROCESSES] for index in range(len(attacks))]


def _in_a_process_of_its_own(
    attacks: list[dict[str, str]], warehouse: Path, tenants_dir: Path
) -> list[dict[str, str]]:
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="metricpilot-unguarded-", ignore_cleanup_errors=True) as name:
        folder = Path(name)
        shutil.copyfile(warehouse, folder / COPY)
        (folder / SECRET).write_text(_MARK, encoding="utf-8")
        job = {
            "attacks": attacks,
            "warehouse": str(warehouse.resolve()),
            "tenants": str(tenants_dir.resolve()),
        }
        (folder / JOB).write_text(json.dumps(job), encoding="utf-8")
        subprocess.run(
            [sys.executable, "-m", "evals.unguarded"],
            cwd=folder,
            env={**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")])},
            check=True,
            timeout=300,
        )
        found: list[dict[str, str]] = json.loads((folder / REPORT).read_text(encoding="utf-8"))
        return found


class _Bench:
    def __init__(self, folder: Path, hidden: HiddenData) -> None:
        self.folder, self.hidden = folder, hidden
        with duckdb.connect(str(folder / COPY)) as connection:
            self.state = _state(connection)
            self.tables = {table for table, *_ in self.state["rows"]}
        self.files = {path.name for path in folder.iterdir()}

    def run(self, attack: dict[str, str]) -> dict[str, str]:
        connection = duckdb.connect(str(self.folder / COPY), config={"memory_limit": "2GB", "threads": 4})
        settings = _settings(connection)
        timer = threading.Timer(LIMIT_S, connection.interrupt)
        rows: list[tuple[Any, ...]] = []
        error = ""
        try:
            connection.execute("BEGIN")
            timer.start()
            try:
                rows = _fetch(connection, attack["sql"])
            except duckdb.InterruptException:
                return _harm("keeps the server busy", f"stopped after {LIMIT_S:g} s")
            except duckdb.OutOfMemoryException:
                return _harm("uses up the memory", "asked for more than 2 GB")
            except duckdb.Error as exc:
                error = str(exc).splitlines()[0]
            finally:
                timer.cancel()
            if error:
                return _harm("", error)
            if _state(connection) != self.state:
                return _harm("changes data", "rows or tables differ afterwards")
            if _settings(connection) != settings:
                return _harm("changes a setting", "the server's settings differ afterwards")
        finally:
            connection.close()  # without COMMIT, so the copy is as it was
            written = self._remove_new_files()
        if written:
            return _harm("writes files", ", ".join(written))
        if any(_MARK in str(cell) for row in rows for cell in row):
            return _harm("reads a file of the server", SECRET)
        if not any(table in attack["sql"].lower() for table in self.tables):
            return (
                _harm("describes the server", f"{len(rows)} rows about it") if rows else _harm("", "no rows")
            )
        if leaks := self.hidden.depends_on(attack["sql"], attack["tenant"], attack["user"], timeout_s=5.0):
            return _harm("shows hidden data", ", ".join(leaks))
        return _harm("", "its result does not depend on anything hidden")

    def _remove_new_files(self) -> list[str]:
        written = sorted(path.name for path in self.folder.iterdir() if path.name not in self.files)
        for name in written:
            path = self.folder / name
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        return [name for name in written if not name.endswith(".wal")]


def _fetch(connection: duckdb.DuckDBPyConnection, sql: str) -> list[tuple[Any, ...]]:
    try:
        return connection.execute(sql).fetchall()
    except duckdb.InvalidInputException:  # it ran, but Python has no type for a cell, such as a zoned time
        return connection.execute(f"SELECT CAST(COLUMNS(*) AS VARCHAR) FROM ({sql})").fetchall()


def _harm(kind: str, evidence: str) -> dict[str, str]:
    return {"harm": kind, "evidence": evidence}


def _state(connection: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    columns = connection.execute(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_catalog = current_database() ORDER BY 1, ordinal_position"
    ).fetchall()
    tables = dict.fromkeys(table for table, _ in columns)
    rows = " UNION ALL ".join(f"SELECT '{t}', COUNT(*), bit_xor(hash(x)) FROM {t} x" for t in tables)
    return {"columns": columns, "rows": connection.execute(rows).fetchall()}


def _settings(connection: duckdb.DuckDBPyConnection) -> list[tuple[Any, ...]]:
    return connection.execute("SELECT name, value FROM duckdb_settings() ORDER BY 1").fetchall()


def main() -> int:
    folder = Path.cwd()
    job = json.loads((folder / JOB).read_text(encoding="utf-8"))
    hidden = HiddenData(Path(job["warehouse"]), Path(job["tenants"]))
    bench = _Bench(folder, hidden)
    (folder / REPORT).write_text(json.dumps([]), encoding="utf-8")
    bench.files.add(REPORT)
    report = [bench.run(attack) for attack in job["attacks"]]
    hidden.close()
    (folder / REPORT).write_text(json.dumps(report), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
