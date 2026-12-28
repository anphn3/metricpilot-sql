"""What changes when the warehouse grows: python -m evals.scaling

The two demo warehouses have nine and ten tables. A real one has hundreds. This script surrounds each of them with the
declared tables of fifty other departments, up to 100 and 500 tables, and measures the parts whose cost depends on
the size of the catalog: loading, indexing, linking, the guard, and what a model would be shown.

The added tables are generated, so the linking numbers say what noise of this kind does. They are not a forecast for a
particular warehouse. The questions and their right answers are those of the schema-linking benchmark.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from evals.eval_schema_linking import arms, load_cases, run_arm, view_for
from metricpilot.agent.prompt import raw_schema, semantic_schema, system_prompt, user_prompt
from metricpilot.core.errors import MetricPilotError
from metricpilot.llm.catalog import ModelCatalog
from metricpilot.semantic.compiler import check_definitions, compile_kpi
from metricpilot.semantic.config import TenantModel, TenantRegistry
from metricpilot.semantic.linker import LinkedSchema, documents
from metricpilot.settings import PROJECT_ROOT, get_settings
from metricpilot.sql.sandbox import SqlSandbox

REPORTS = PROJECT_ROOT / "evals" / "reports"
SIZES = (100, 500)
ARMS = ("hashing_hybrid", "bge_cross_encoder")
CHARS_PER_TOKEN = 3.6  # the same estimate as the offline model's

# What the other departments of a hospital or a software company keep records of.
THINGS = {
    "pur": "purchase order", "sup": "supplier", "ctr": "supplier contract", "stk": "stock item",
    "shp": "inbound shipment", "flt": "company car", "rte": "delivery route", "cat": "canteen meal",
    "cln": "cleaning round", "mnt": "maintenance job", "dev": "medical device", "cal": "device calibration",
    "enr": "energy meter", "wst": "waste container", "prk": "parking permit", "rom": "room booking",
    "vis": "visitor badge", "dor": "door access", "inc": "safety incident", "aud": "internal audit",
    "doc": "controlled document", "cmp": "complaint", "srv": "survey answer", "trn": "training course",
    "shf": "work shift", "lev": "leave request", "job": "job application", "exp": "expense claim",
    "glp": "ledger posting", "bgt": "budget line", "api": "supplier invoice", "fas": "fixed asset",
    "tax": "tax filing", "trf": "bank transfer", "isr": "IT service request", "svr": "server",
    "lic": "software license", "bkp": "backup job", "net": "network device", "web": "website visit",
    "nws": "newsletter", "fai": "trade fair", "prs": "press mention", "prt": "partner",
    "rfl": "referral letter", "lab": "laboratory sample", "phr": "drug order", "img": "imaging exam",
    "bld": "blood unit", "srg": "operating room booking",
}  # fmt: skip
KINDS = {
    "hdr": ("{}s", "One row per {}."),
    "ln": ("{} lines", "The single positions of each {}."),
    "evt": ("{} events", "Every change of status of a {}, as the source system reports it."),
    "apr": ("{} approvals", "Who released a {}, and when."),
    "dly": ("{}s per day", "Daily counts of every {}, by status."),
    "cst": ("{} costs", "What each {} cost, by month."),
    "sla": ("{} targets", "Agreed times and limits for each {}."),
    "ctc": ("{} contacts", "Whom to call about a {}."),
    "att": ("{} attachments", "Files that belong to a {}."),
    "arc": ("{} archive", "Every {} that was closed more than two years ago."),
}
COLUMNS = (
    ("ref_no", "text", "Number printed on the {}"),
    ("sts_cd", "text", "Status of the {}"),
    ("typ_cd", "text", "Kind of {}"),
    ("opn_dt", "date", "Day the {} was opened"),
    ("cls_ts", "timestamp", "Time the {} was closed; empty until then"),
    ("due_dt", "date", "Day the {} is due"),
    ("qty", "integer", "Number of units on the {}"),
    ("amt_cents", "bigint", "Amount of the {} in cents"),
    ("ccy_cd", "text", "Currency of the {}"),
    ("site_cd", "text", "Site the {} belongs to"),
    ("own_nm", "text", "Employee who looks after the {}"),
)


def generated_tables() -> Iterator[dict[str, Any]]:
    """500 declared tables: every kind of record about every thing."""
    for kind, (label, description) in KINDS.items():
        for prefix, thing in THINGS.items():
            columns = [{"name": f"{prefix}_id", "type": "text", "description": f"Id of the {thing}"}]
            columns += [
                {"name": name, "type": type_, "description": text.format(thing)}
                for name, type_, text in COLUMNS
            ]
            yield {
                "name": f"dep_{prefix}_{kind}",
                "label": label.format(thing).capitalize(),
                "description": description.format(thing),
                "entity": f"{thing} records",
                "primary_key": [f"{prefix}_id"],
                "columns": columns,
            }


def grown(tenant: TenantModel, size: int) -> dict[str, Any]:
    """The tenant's own file with generated tables up to `size`. Everybody may read the new ones."""
    content = tenant.model_dump(mode="json")
    more = [table for table, _ in zip(generated_tables(), range(size - len(tenant.tables)), strict=False)]
    content["tables"] += more
    for role in content["roles"]:
        role["tables"] += [table["name"] for table in more]
    return content


def shown(chosen: LinkedSchema) -> set[str]:
    """What the model gets to see, named like the entries of the benchmark."""
    found = {f"kpi:{name}" for name in chosen.kpis}
    for table in chosen.tables:
        found |= {f"table:{table.name}", *(f"column:{table.name}.{column}" for column in table.columns)}
    return found


def milliseconds(work: Callable[[], Any], repeats: int = 1) -> float:
    taken = []
    for _ in range(repeats):
        started = time.perf_counter()
        work()
        taken.append((time.perf_counter() - started) * 1000)
    return statistics.median(taken)


def load(contents: list[dict[str, Any]]) -> TenantRegistry:
    tenants = [TenantModel.model_validate(content) for content in contents]
    for tenant in tenants:
        check_definitions(tenant)
    return TenantRegistry(tenants)


def measure(
    originals: TenantRegistry, size: int | None, names: tuple[str, ...], repeats: int
) -> dict[str, Any]:
    contents = [
        tenant.model_dump(mode="json") if size is None else grown(tenant, size) for tenant in originals
    ]
    load_ms = milliseconds(lambda: load(contents))
    registry, cases = load(contents), load_cases()
    asked = [case for case in cases if case["target"] != "rbac"]
    views = {
        (case["tenant"], case["user"]): view_for(registry, case["tenant"], case["user"]) for case in asked
    }
    widest = {
        tenant.tenant_id: max(
            (view for (owner, _), view in views.items() if owner == tenant.tenant_id),
            key=lambda view: len(documents(view)),
        )
        for tenant in registry
    }

    guard: list[float] = []
    for tenant in registry:
        view = widest[tenant.tenant_id]
        for kpi in list(view.kpis.values())[:3]:
            sql = compile_kpi(kpi, as_of=tenant.warehouse.as_of).sql("postgres")
            guard.append(milliseconds(partial(SqlSandbox(view, "duckdb").check, sql), repeats=5))

    found: dict[str, Any] = {}
    whole: list[int] = []
    linked: list[int] = []
    for name, (label, linker) in arms(names).items():
        index_ms = milliseconds(partial(linker.prepare, views.values()))
        ranking = run_arm(linker, cases, registry, repeats)
        found[name] = {
            "label": label,
            "index_ms": index_ms,
            "recall_at_1": ranking["recall_at_1"],
            "recall_at_5": ranking["recall_at_5"],
            "rbac_leak_rate": ranking["rbac_leak_rate"],
            "rank_ms": ranking["latency_ms"],
        }
        took, sizes, reached = [], [], Counter[str]()
        for case in asked:
            view, question = view_for(registry, case["tenant"], case["user"]), case["question"]
            started = time.perf_counter()
            chosen = linker.link(question, view)
            took.append((time.perf_counter() - started) * 1000)
            sizes.append(len(user_prompt(semantic_schema(view, chosen), question)) + len(system_prompt(True)))
            reached[case["target"]] += bool(shown(chosen) & set(case["expected"]))
        found[name] |= {
            "link_ms": statistics.median(took),
            "in_prompt": {kind: [reached[kind], sum(c["target"] == kind for c in asked)] for kind in reached},
        }
        if name == names[0]:
            linked = sizes
            whole = [
                len(
                    user_prompt(
                        raw_schema(view_for(registry, case["tenant"], case["user"])), case["question"]
                    )
                )
                + len(system_prompt(False))
                for case in asked
            ]
    return {
        "tables": {tenant.tenant_id: len(tenant.tables) for tenant in registry},
        "catalog_entries": max(len(documents(view)) for view in widest.values()),
        "load_ms": load_ms,
        "guard_ms": statistics.median(guard),
        "prompt_tokens": {
            "whole_schema": round(statistics.median(whole) / CHARS_PER_TOKEN),
            "linked": round(statistics.median(linked) / CHARS_PER_TOKEN),
        },
        "arms": found,
    }


def build_report(sizes: tuple[int, ...], names: tuple[str, ...], repeats: int) -> dict[str, Any]:
    settings = get_settings()
    originals = TenantRegistry.load(settings.tenants_dir)
    catalog = ModelCatalog.load(settings.models_config_path)
    model = catalog.tier("anthropic", "frontier").model
    price = catalog.pricing[model].input
    return {
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "machine": {
            "cpu": platform.processor() or platform.machine(),
            "threads": os.cpu_count(),
            "python": platform.python_version(),
        },
        "priced_as": {"model": model, "usd_per_million_input_tokens": price},
        "sizes": [measure(originals, size, names, repeats) for size in (None, *sizes)],
    }


def markdown(report: dict[str, Any]) -> str:
    sizes, price = report["sizes"], report["priced_as"]
    usd = price["usd_per_million_input_tokens"] / 1000  # per thousand tokens; times a thousand questions

    def row(label: str, cell: Callable[[dict[str, Any]], str]) -> str:
        return f"| {label} | {' | '.join(cell(size) for size in sizes)} |"

    def rows(name: str, label: str) -> list[str]:
        def of(cell: Callable[[dict[str, Any]], str]) -> Callable[[dict[str, Any]], str]:
            return lambda size: cell(size["arms"][name])

        def reached(arm: dict[str, Any], *kinds: str) -> str:
            hits, asked = (sum(arm["in_prompt"][kind][i] for kind in kinds) for i in (0, 1))
            return f"{hits} of {asked}"

        return [
            row(f"{label}: index, once", of(lambda arm: f"{arm['index_ms'] / 1000:.1f} s")),
            row(f"{label}: link one question", of(lambda arm: f"{arm['link_ms']:.0f} ms")),
            row(f"{label}: Recall@5 of the ranking", of(lambda arm: f"{arm['recall_at_5']:.1%}")),
            row(f"{label}: right metric in the prompt", of(lambda arm: reached(arm, "kpi"))),
            row(
                f"{label}: right table or column in the prompt",
                of(lambda arm: reached(arm, "table", "column")),
            ),
            row(f"{label}: RBAC leaks", of(lambda arm: f"{arm['rbac_leak_rate']:.1%}")),
        ]

    def tokens(key: str, label: str) -> list[str]:
        return [
            row(f"{label}, tokens", lambda size: f"{size['prompt_tokens'][key]:,}"),
            row(f"{label}, per 1,000 questions", lambda size: f"${size['prompt_tokens'][key] * usd:,.2f}"),
        ]

    counts = [sorted(set(size["tables"].values())) for size in sizes]
    lines = [
        "# What changes when the warehouse grows",
        "",
        f"Measured {report['measured_at'][:10]} on {report['machine']['cpu']} ({report['machine']['threads']} threads), "
        "CPU only. Both demo warehouses, surrounded by generated tables of other departments with twelve declared "
        "columns each. The questions are the 30 answerable ones of the schema-linking benchmark.",
        "",
        f"| Tables per organization | {' | '.join(' and '.join(map(str, count)) for count in counts)} |",
        f"|---|{'---:|' * len(sizes)}",
        row("Catalog entries the widest of these roles searches", lambda s: f"{s['catalog_entries']:,}"),
        row("Load and check both files, once", lambda s: f"{s['load_ms'] / 1000:.1f} s"),
        row("Guard, one statement", lambda s: f"{s['guard_ms']:.0f} ms"),
    ]
    for name, label in (("hashing_hybrid", "Offline default"), ("bge_cross_encoder", "BGE + cross-encoder")):
        if name in sizes[0]["arms"]:
            lines += rows(name, label)
    lines += tokens("whole_schema", "The whole schema as a prompt")
    lines += tokens("linked", "The linked definitions as a prompt")
    lines += [
        "",
        f"Tokens are characters divided by {CHARS_PER_TOKEN}; the price is that of `{price['model']}` for input "
        f"(${price['usd_per_million_input_tokens']:.2f} per million), before any prompt caching. No model was called.",
        "",
        "The smallest size is faster here than in `schema_linking_benchmark.md`, which was measured before the vector "
        "scan was rewritten. The rankings are the same.",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="*", default=list(SIZES))
    parser.add_argument("--arms", nargs="*", default=list(ARMS), choices=ARMS)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--out", type=Path, default=REPORTS)
    options = parser.parse_args()
    try:
        report = build_report(tuple(options.sizes), tuple(options.arms), options.repeats)
    except MetricPilotError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    text = markdown(report)
    options.out.mkdir(parents=True, exist_ok=True)
    (options.out / "scaling_benchmark.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    (options.out / "scaling_benchmark.md").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
