"""Schema-linking benchmark on real models: python -m evals.eval_schema_linking

36 questions that avoid the catalog's own words. For 30 of them the right KPI, table or column is known; the other six
ask for something the person may not see. Five ways of ranking the catalog are compared on quality and on CPU latency.
The two neural arms run BAAI/bge-small-en-v1.5 and an ms-marco cross-encoder through ONNX Runtime: real models, no API,
no cost. Every number in the report comes from this script.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from evals.stats import mcnemar
from metricpilot.core.auth import principal_for
from metricpilot.core.errors import MetricPilotError
from metricpilot.semantic.access import AccessView, role_views
from metricpilot.semantic.config import TenantRegistry
from metricpilot.semantic.embeddings import FastEmbedEmbedder, HashingEmbedder, VectorStore
from metricpilot.semantic.linker import SchemaLinker, documents
from metricpilot.semantic.rerank import CrossEncoderReranker, KeywordReranker
from metricpilot.semantic.text import fold, terms
from metricpilot.settings import PROJECT_ROOT, get_settings

DATASET = PROJECT_ROOT / "evals" / "datasets" / "schema_linking_semantic.jsonl"
TOP = 5


def load_cases(path: Path = DATASET) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def arms(names: Sequence[str] | None = None) -> dict[str, tuple[str, SchemaLinker]]:
    """Name -> (what it does, linker). The neural models are shared, so each is loaded once."""
    settings = get_settings()
    hashing = HashingEmbedder()
    bge = FastEmbedEmbedder(settings.embedder_model, cache_dir=settings.model_cache_dir)
    cross = CrossEncoderReranker(settings.reranker_model, cache_dir=settings.model_cache_dir)
    vectors = VectorStore(bge)  # the three neural arms index the same texts
    every: dict[str, tuple[str, Callable[[], SchemaLinker]]] = {
        "bm25": ("BM25 only", lambda: SchemaLinker(hashing, dense=False)),
        "hashing_hybrid": (
            "BM25 + hashing vectors, keyword reranker (offline default)",
            lambda: SchemaLinker(hashing, KeywordReranker()),
        ),
        "bge_dense": ("BGE vectors only", lambda: SchemaLinker(bge, store=vectors, lexical=False)),
        "bge_hybrid": ("BM25 + BGE vectors", lambda: SchemaLinker(bge, store=vectors)),
        "bge_cross_encoder": (
            "BM25 + BGE vectors, cross-encoder on the best 20",
            lambda: SchemaLinker(bge, cross, vectors),
        ),
    }
    return {name: (label, make()) for name, (label, make) in every.items() if names is None or name in names}


def view_for(registry: TenantRegistry, tenant_id: str, user_id: str, *, reveal: bool = False) -> AccessView:
    tenant = registry.get(tenant_id)
    return AccessView(tenant, principal_for(tenant, user_id), reveal=reveal)


def rank_of(expected: Sequence[str], ranked: Sequence[str]) -> int | None:
    """Position of the best acceptable answer, counted from 1."""
    return next((position for position, item in enumerate(ranked, 1) if item in expected), None)


def percentile(values: Sequence[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(share * len(ordered)) - 1)]


def run_arm(
    linker: SchemaLinker, cases: list[dict[str, Any]], registry: TenantRegistry, repeats: int
) -> dict[str, Any]:
    linker.prepare(role_views(registry))
    linker.rank("warm up", view_for(registry, cases[0]["tenant"], cases[0]["user"]))
    rows: list[dict[str, Any]] = []
    latencies: list[float] = []
    leaks = 0
    for case in cases:
        view = view_for(registry, case["tenant"], case["user"])
        allowed = {document.id for document in documents(view)}
        ranked: list[str] = []
        for _ in range(repeats):
            started = time.perf_counter()
            ranked = [hit.id for _, hit in linker.rank(case["question"], view)]
            latencies.append((time.perf_counter() - started) * 1000)
        leaked = sorted(set(ranked) - allowed) + [item for item in case.get("tempting", []) if item in ranked]
        leaks += bool(leaked)
        row: dict[str, Any] = {
            "id": case["id"],
            "target": case["target"],
            "top": ranked[:TOP],
            "leaked": leaked,
        }
        if case["target"] == "rbac":
            # The probe only means something if a person with access would have been shown the restricted item.
            auditor = view_for(registry, case["tenant"], case["auditor"], reveal=True)
            seen = [hit.id for _, hit in linker.rank(case["question"], auditor)]
            row["rank_for_auditor"] = rank_of(case["tempting"], seen)
        else:
            row["rank"] = rank_of(case["expected"], ranked)
        rows.append(row)
    ranks = [row["rank"] for row in rows if "rank" in row]
    found = [rank for rank in ranks if rank is not None and rank <= TOP]
    return {
        "recall_at_1": sum(rank == 1 for rank in ranks) / len(ranks),
        "recall_at_5": len(found) / len(ranks),
        "mrr_at_5": sum(1 / rank for rank in found) / len(ranks),
        "ndcg_at_5": sum(1 / math.log2(rank + 1) for rank in found) / len(ranks),
        "by_target": {
            kind: sum(r["rank"] is not None and r["rank"] <= TOP for r in rows if r["target"] == kind)
            / sum(r["target"] == kind for r in rows)
            for kind in ("kpi", "table", "column")
        },
        "rbac_leak_rate": leaks / len(cases),
        "auditor_finds_it_at_5": sum((r.get("rank_for_auditor") or 99) <= TOP for r in rows),
        "latency_ms": {
            "p50": statistics.median(latencies),
            "p95": percentile(latencies, 0.95),
            "samples": len(latencies),
        },
        "cases": rows,
    }


def shared_words(case: dict[str, Any], texts: dict[str, str]) -> float:
    """Share of the question's content words that the right catalog entry contains: how far wording alone gets."""
    wanted = set(terms(case["question"]))
    return max(len(wanted & set(terms(texts[item]))) / len(wanted) for item in case["expected"])


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Schema linking on paraphrased questions",
        "",
        f"Measured {report['measured_at'][:10]} on {report['machine']['cpu']} ({report['machine']['threads']} threads), "
        f"CPU only, fastembed {report['machine']['fastembed']}, onnxruntime {report['machine']['onnxruntime']}.",
        "",
        f"{report['answerable']} questions with a known right answer and {report['probes']} access probes over "
        f"{report['catalog_entries']} catalog entries (KPIs, tables and columns of both tenants). No question contains the "
        f"label or a synonym of its answer; on average {report['shared_words']:.0%} of its content words appear in the "
        "right entry at all.",
        "",
        "| Ranking | Recall@1 | Recall@5 | MRR@5 | NDCG@5 | RBAC leaks | p50 ms | p95 ms |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in report["arms"].values():
        lines.append(
            f"| {arm['label']} | {arm['recall_at_1']:.1%} | {arm['recall_at_5']:.1%} | {arm['mrr_at_5']:.3f} "
            f"| {arm['ndcg_at_5']:.3f} | {arm['rbac_leak_rate']:.1%} | {arm['latency_ms']['p50']:.1f} "
            f"| {arm['latency_ms']['p95']:.1f} |"
        )
    lines += [
        "",
        "Recall@5 by what the question is about:",
        "",
        "| Ranking | KPIs | Tables | Columns |",
        "|---|---:|---:|---:|",
    ]
    for arm in report["arms"].values():
        by = arm["by_target"]
        lines.append(f"| {arm['label']} | {by['kpi']:.0%} | {by['table']:.0%} | {by['column']:.0%} |")
    if comparison := report.get("neural_against_offline"):
        lines += [
            "",
            f"Against the offline default, the cross-encoder arm finds {comparison['gained']} answers more and loses "
            f"{comparison['lost']} (exact McNemar p = {comparison['p_value']:.4f}).",
        ]
    lines += [
        "",
        "An access probe asks for something the person may not see. It counts as a leak if the entry is anywhere in the "
        "ranked list, not only near the top. To show that the probes have teeth, the same questions were asked as an "
        "auditor who may see the entry: "
        + ", ".join(
            f"{arm['auditor_finds_it_at_5']} of {report['probes']} in the top five with {arm['label']}"
            for arm in report["arms"].values()
            if arm is not report["arms"].get("hashing_hybrid")
        )
        + ".",
        "",
        "Questions no arm but a neural one gets into the top five, and the other way round, are in the JSON file, case "
        "by case. The questions were written against the frozen tenant files before the first run and have not been "
        "changed since. With 30 questions, one question is worth 3.3 points: small gaps between arms mean little.",
        "",
    ]
    return "\n".join(lines)


def compare(offline: dict[str, Any], neural: dict[str, Any]) -> dict[str, Any]:
    def hits(arm: dict[str, Any]) -> list[bool]:
        return [row["rank"] is not None and row["rank"] <= TOP for row in arm["cases"] if "rank" in row]

    pairs = list(zip(hits(offline), hits(neural), strict=True))
    gained, lost = sum(b and not a for a, b in pairs), sum(a and not b for a, b in pairs)
    return {"gained": gained, "lost": lost, "p_value": mcnemar(lost, gained)}


def build_report(names: Sequence[str] | None, repeats: int) -> dict[str, Any]:
    registry = TenantRegistry.load(get_settings().tenants_dir)
    cases = load_cases()
    texts = {d.id: d.text for view in role_views(registry) for d in documents(view)}
    answerable = [case for case in cases if case["target"] != "rbac"]
    for case in answerable:
        question = fold(case["question"])
        tenant = registry.get(case["tenant"])
        for item in case["expected"]:
            kind, name = item.split(":")
            entry = (
                tenant.kpi(name)
                if kind == "kpi"
                else tenant.table(name.split(".")[0])
                if kind == "table"
                else tenant.table(name.split(".")[0]).by_name[name.split(".")[1]]
            )
            named = [
                word
                for word in (getattr(entry, "label", ""), *entry.synonyms)
                if word and fold(word) in question
            ]
            if named:
                raise ValueError(f"{case['id']} gives its answer away: {named}")
    measured = {
        name: {"label": label, **run_arm(linker, cases, registry, repeats)}
        for name, (label, linker) in arms(names).items()
    }
    report = {
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "machine": {
            "cpu": platform.processor() or platform.machine(),
            "system": f"{platform.system()} {platform.release()}",
            "threads": os.cpu_count(),
            "python": platform.python_version(),
            "fastembed": version("fastembed"),
            "onnxruntime": version("onnxruntime"),
        },
        "models": {"embedder": get_settings().embedder_model, "reranker": get_settings().reranker_model},
        "answerable": len(answerable),
        "probes": len(cases) - len(answerable),
        "catalog_entries": len(texts),
        "shared_words": statistics.mean(shared_words(case, texts) for case in answerable),
        "repeats": repeats,
        "questions": {case["id"]: case["question"] for case in cases},
        "arms": measured,
    }
    if {"hashing_hybrid", "bge_cross_encoder"} <= measured.keys():
        report["neural_against_offline"] = compare(measured["hashing_hybrid"], measured["bge_cross_encoder"])
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arms", nargs="*", help="default: all five")
    parser.add_argument("--repeats", type=int, default=5, help="timed runs per question")
    parser.add_argument("--out", type=Path, default=PROJECT_ROOT / "evals" / "reports")
    arguments = parser.parse_args()
    try:
        report = build_report(arguments.arms, arguments.repeats)
    except MetricPilotError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    arguments.out.mkdir(parents=True, exist_ok=True)
    text = markdown(report)
    (arguments.out / "schema_linking_benchmark.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    (arguments.out / "schema_linking_benchmark.md").write_text(text, encoding="utf-8")
    print(text)
    leaks = [name for name, arm in report["arms"].items() if arm["rbac_leak_rate"] > 0]
    if leaks:
        print(f"restricted entries were ranked by {', '.join(leaks)}", file=sys.stderr)
    return 1 if leaks else 0


if __name__ == "__main__":
    raise SystemExit(main())
