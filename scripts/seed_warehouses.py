"""Builds the messy legacy warehouse: `python -m scripts.seed_warehouses [--engine duckdb|postgres]`.

The same rows go into a local DuckDB file or into Postgres. The generator is deterministic, and the loader stamps the
warehouse with the fingerprint of the rows it holds, so a second run with unchanged code has nothing to do.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import tempfile
import time
from decimal import Decimal
from pathlib import Path

import duckdb

from metricpilot.core.jsonutil import sha256_hex
from metricpilot.settings import PROJECT_ROOT, get_settings
from scripts.warehouse_data import SEED_VERSION, build
from scripts.warehouse_data.common import Dataset, TableData

META = "mp_seed_meta"
_TYPES = {
    "text": ("VARCHAR", "TEXT"),
    "integer": ("INTEGER", "INTEGER"),
    "bigint": ("BIGINT", "BIGINT"),
    "numeric": ("DECIMAL(18, 8)", "NUMERIC(18, 8)"),
    "date": ("DATE", "DATE"),
    "timestamp": ("TIMESTAMP", "TIMESTAMP"),
}
# What a real warehouse of this size has: the tenant first, then the column joins and filters use most.
_INDEXES = {
    "tbl_org_acct_mstr": "acct_id", "tbl_sub_hdr_v2": "acct_id", "tbl_inv_ledg": "acct_id", "tbl_pmt_evt_raw": "acct_id",
    "tbl_usg_dly_agg": "acct_id", "tbl_supp_tkt_log": "acct_id", "tbl_fx_rt_dly": "rt_dt", "his_pat_mstr": "pat_id",
    "his_enc_hdr": "enc_id", "his_er_triage_log": "enc_id", "his_clm_hdr": "enc_id", "his_diag_icd": "enc_id",
    "his_proc_chg": "enc_id", "his_readm_lnk": "idx_enc_id", "his_bed_census_dly": "dept_id",
}  # fmt: skip


def seed_fingerprint() -> str:
    """Of the generator's code: unchanged code writes unchanged rows."""
    folder = Path(__file__).parent / "warehouse_data"
    sources = [Path(__file__), *sorted(folder.glob("*.py"))]
    return sha256_hex([SEED_VERSION, *(p.read_text(encoding="utf-8") for p in sources)])[:24]


def _ddl(table: TableData, *, postgres: bool, schema: str = "") -> str:
    columns = ", ".join(f"{name} {_TYPES[kind][int(postgres)]}" for name, kind in table.columns)
    return f"CREATE TABLE {schema}{table.name} ({columns})"


def seed_duckdb(path: Path, data: Dataset | None = None) -> bool:
    """Returns False when the file already holds these rows. Builds beside the file and swaps it in when complete."""
    fingerprint = seed_fingerprint()
    if path.is_file() and duckdb_fingerprint(path) == fingerprint:
        return False
    data = data or build()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".seed-") as folder:
        fresh = Path(folder) / "warehouse.duckdb"
        connection = duckdb.connect(str(fresh))
        try:
            for table in data.values():
                connection.execute(_ddl(table, postgres=False))
                source = Path(folder) / f"{table.name}.csv"
                with source.open("w", newline="", encoding="utf-8") as handle:
                    csv.writer(handle).writerows(table.rows)
                connection.execute(
                    f"COPY {table.name} FROM '{source.as_posix()}' (FORMAT csv, HEADER false, DELIMITER ',', QUOTE '\"')"
                )
                source.unlink()
            connection.execute(f"CREATE TABLE {META} (fingerprint VARCHAR)")
            connection.execute(f"INSERT INTO {META} VALUES (?)", [fingerprint])
            connection.execute("CHECKPOINT")
        finally:
            connection.close()
        os.replace(fresh, path)
    return True


def duckdb_fingerprint(path: Path) -> str | None:
    try:
        connection = duckdb.connect(str(path), read_only=True)
    except duckdb.Error:
        return None
    try:
        row = connection.execute(f"SELECT fingerprint FROM {META}").fetchone()
        return str(row[0]) if row else None
    except duckdb.Error:
        return None
    finally:
        connection.close()


async def seed_postgres(admin_dsn: str, *, schema: str, reader: str, data: Dataset | None = None) -> bool:
    """Loads with an owner role, then lets `reader` SELECT and nothing else."""
    import asyncpg

    fingerprint = seed_fingerprint()
    connection = await asyncpg.connect(admin_dsn)
    try:
        exists = await connection.fetchval("SELECT to_regclass($1)", f"{schema}.{META}")
        if exists and await connection.fetchval(f"SELECT fingerprint FROM {schema}.{META}") == fingerprint:
            return False
        data = data or build()
        async with connection.transaction():
            await connection.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            await connection.execute(f"CREATE SCHEMA {schema}")
            for table in data.values():
                await connection.execute(_ddl(table, postgres=True, schema=f"{schema}."))
                numeric = {i for i, (_, kind) in enumerate(table.columns) if kind == "numeric"}
                records = table.rows
                if numeric:
                    records = [
                        tuple(
                            Decimal(str(v)) if i in numeric and v is not None else v
                            for i, v in enumerate(row)
                        )
                        for row in table.rows
                    ]
                await connection.copy_records_to_table(
                    table.name, schema_name=schema, records=records, columns=table.column_names
                )
                if column := _INDEXES.get(table.name):
                    await connection.execute(f"CREATE INDEX ON {schema}.{table.name} (tenant_id, {column})")
            await connection.execute(f"CREATE TABLE {schema}.{META} (fingerprint TEXT)")
            await connection.execute(f"INSERT INTO {schema}.{META} VALUES ($1)", fingerprint)
            await connection.execute(f"GRANT USAGE ON SCHEMA {schema} TO {reader}")
            await connection.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {reader}")
        await connection.execute(f"ANALYZE {', '.join(f'{schema}.{name}' for name in data)}")
        return True
    finally:
        await connection.close()


def main() -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=["duckdb", "postgres"], default=settings.warehouse_engine)
    parser.add_argument("--path", type=Path, default=settings.warehouse_duckdb_path)
    parser.add_argument(
        "--admin-dsn", default=os.environ.get("WAREHOUSE_ADMIN_DSN"), help="owner role used to load Postgres"
    )
    parser.add_argument("--reader", default="metricpilot_ro", help="role that is granted SELECT")
    args = parser.parse_args()

    started = time.perf_counter()
    data = build()
    if args.engine == "duckdb":
        changed = seed_duckdb(args.path, data)
        target = str(
            args.path.relative_to(PROJECT_ROOT) if args.path.is_relative_to(PROJECT_ROOT) else args.path
        )
    else:
        if not args.admin_dsn:
            parser.error("Postgres needs --admin-dsn or WAREHOUSE_ADMIN_DSN")
        schema = settings.warehouse_postgres_schema
        changed = asyncio.run(seed_postgres(args.admin_dsn, schema=schema, reader=args.reader, data=data))
        target = f"schema {schema}"
    rows = sum(len(table.rows) for table in data.values())
    state = "seeded" if changed else "already up to date:"
    print(
        f"{args.engine} {state} {target}: {len(data)} tables, {rows:,} rows in {time.perf_counter() - started:.1f} s"
    )
    for table in data.values():
        print(f"  {table.name:<20} {len(table.rows):>8,}")


if __name__ == "__main__":
    main()
