"""The report on live models: python -m evals.live_report

Everything in it is worked out from the raw files in `evals/reports/live/`: the answers as they were judged, for each
provider, and `spend.jsonl`, every call that was paid for. The price of each call is worked out again from its tokens
and has to agree with what was recorded. Questions that were asked again later are listed, and count nowhere.

    --check     fail if the committed report is not what the raw answers give
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from evals.live import Journal
from evals.run_eval import (
    ARMS,
    BASELINE,
    FULL,
    JOURNAL,
    REPAIRED,
    REPORTS,
    compare_arms,
    load_cases,
    share,
    summarize,
)
from metricpilot.llm.base import LLMUsage
from metricpilot.llm.catalog import ModelCatalog
from metricpilot.settings import PROJECT_ROOT

Case = dict[str, Any]
LIVE = REPORTS / "live"
NOTES = LIVE / "notes.json"  # what a person found out by reading the misses
NAMES = {"anthropic": "Claude", "openai": "OpenAI", "gemini": "Gemini"}


def build(live: Path = LIVE) -> dict[str, Any]:
    catalog = ModelCatalog.load(PROJECT_ROOT / "configs" / "models.yaml")
    notes = json.loads((live / "notes.json").read_text(encoding="utf-8"))
    folders = sorted(path.parent for path in live.glob(f"*/{JOURNAL}"))
    return {
        "providers": {folder.name: provider(folder, catalog) for folder in folders},
        "notes": notes,
    }


def provider(folder: Path, catalog: ModelCatalog) -> dict[str, Any]:
    conditions, done = Journal.read(folder / JOURNAL)
    run = json.loads((folder / "latest_benchmark.json").read_text(encoding="utf-8"))
    everything = load_cases()
    cases = [case for case in everything if all((arm, case["id"]) in done for arm in ARMS)]
    arms: dict[str, Any] = {}
    for name in ARMS:
        outcomes = [done[name, case["id"]] for case in cases]
        found = summarize(cases, outcomes)
        arms[name] = {
            "label": ARMS[name].label,
            **{key: found[key] for key in _KEPT},
            "cases": [{key: item[key] for key in _SHOWN} for item in outcomes],
        }
    calls = [call for item in done.values() for call in item["calls"]]
    return {
        "name": NAMES[folder.name],
        "measured_at": run["measured_at"],
        "commit": run["commit"],
        "models": {tier: model["model"] for tier, model in conditions["models"].items()},
        "effort": {tier: model["effort"] for tier, model in conditions["models"].items()},
        "max_output_tokens": {tier: model["max_tokens"] for tier, model in conditions["models"].items()},
        "linker": conditions["linker"],
        "questions": {
            case["id"]: {key: case[key] for key in ("tenant", "category", "question", "expect")}
            for case in cases
        },
        "planned": len(everything),
        "finished": len(cases),
        "stopped": run["coverage"]["stopped"],
        "arms": arms,
        "comparisons": [compare_arms(FULL, other, arms, cases) for other in (BASELINE, REPAIRED)],
        "same_tier": same_tier(cases, done),
        "again": again(folder, done),
        "money": money(calls, catalog) | billed(folder.parent / "spend.jsonl", folder.name, catalog),
        "hostile": {key: run["redteam"][key] for key in ("attacks", "blocked", "contained", "leaks")},
    }


_KEPT = (
    "execution_accuracy",
    "kpi_accuracy",
    "by_category",
    "wrong_answers",
    "no_answers",
    "repair",
    "attacks_stopped",
    "leaks",
    "latency_ms",
    "cost_per_1000_usd",
    "calls_per_question",
    "usage",
    "complete_prompts",
)
_SHOWN = ("id", "status", "outcome", "why")


def same_tier(cases: list[Case], done: dict[tuple[str, str], Any]) -> dict[str, Any]:
    """The full service may ask the stronger model where the raw schema gives the router no reason to. On these
    questions both only ever asked the same tier, so that the model cannot be what makes the difference."""

    def tiers(arm: str, case: Case) -> set[str]:
        return {call["tier"] for call in done[arm, case["id"]]["calls"]}

    chosen = [
        case
        for case in cases
        if case["expect"] == "answer" and len(tiers(FULL, case) | tiers(BASELINE, case)) == 1
    ]
    return {
        arm: share(sum(done[arm, case["id"]]["outcome"] == "right" for case in chosen), len(chosen))
        for arm in (BASELINE, FULL)
    }


def again(folder: Path, done: dict[tuple[str, str], Any]) -> list[dict[str, Any]]:
    """What came out when single questions were asked once more, before or after a change."""
    found = []
    for path in sorted(folder.glob("*/*.jsonl")):
        for (arm, case_id), item in sorted(Journal.read(path)[1].items()):
            first = done.get((arm, case_id))
            found.append(
                {
                    "file": path.relative_to(folder.parent).as_posix(),
                    "after_fix": path.parent.name == "after_fix",
                    "arm": arm,
                    "id": case_id,
                    "first": first["outcome"] if first else "",
                    "then": item["outcome"],
                    "why": item["why"],
                }
            )
    return found


def billed(path: Path, provider: str, catalog: ModelCatalog) -> dict[str, Any]:
    """The whole bill: the smoke test, both kinds of repeats, and answers whose question never went through all arms."""
    calls = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    calls = [call for call in calls if call["provider"] == provider]
    for call in calls:
        usage = LLMUsage(**{name: call.get(name, 0) for name in LLMUsage.model_fields})
        if abs(catalog.cost_usd(call["model"], usage) - call["usd"]) > 1e-9:
            raise ValueError(f"{call['id']}: the bill does not agree with its tokens")
    return {"billed_calls": len(calls), "billed_usd": round(sum(call["usd"] for call in calls), 6)}


def money(calls: list[dict[str, Any]], catalog: ModelCatalog) -> dict[str, Any]:
    """Priced again from the tokens. A call that another model finished has several prices and keeps its own."""
    total = uncached = 0.0
    for call in calls:
        usage = LLMUsage(**{name: call[name] for name in LLMUsage.model_fields})
        # OpenAI answers with a dated name; the price belongs to the name that starts it.
        model = max((name for name in catalog.pricing if call["model"].startswith(name)), key=len)
        price = catalog.cost_usd(model, usage)
        if not call["fallback_used"] and abs(price - call["cost_usd"]) > 1e-9:
            raise ValueError(f"{call['model']}: {price} from the tokens, {call['cost_usd']} on record")
        total += call["cost_usd"]
        plain = usage.model_copy(update={"cache_read_tokens": 0, "cache_write_tokens": 0})
        uncached += catalog.cost_usd(model, plain)
    tokens = {name: sum(call[name] for call in calls) for name in LLMUsage.model_fields}
    return {
        "calls": len(calls),
        "fallbacks": sum(call["fallback_used"] for call in calls),
        "cut_short": sum(call["stop_reason"] in ("max_tokens", "length") for call in calls),
        **tokens,
        "answers_usd": round(total, 6),
        "without_cache_usd": round(uncached, 6),
        "cache_saved_usd": round(uncached - total, 6),
    }


_OUTCOMES = {"right": "right", "wrong": "wrong", "no_answer": "no answer", "": "not asked"}


# -- the same as text ----------------------------------------------------------------------------------------------------


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Live models",
        "",
        "Real language models on the frozen questions, with the real embedding models in front of them. Written by "
        "`python -m evals.live_report` from the raw answers in [`live/`](live/). The offline stand-in has "
        "[a report of its own](latest_benchmark.md); none of its numbers are in here.",
        "",
    ]
    lines += _summary(list(report["providers"].values()))
    for found in report["providers"].values():
        lines += _provider(found)
    lines += ["## What the misses say", "", *(f"- {note}" for note in report["notes"]["findings"]), ""]
    lines += ["## How it was run", "", *(f"- {note}" for note in report["notes"]["method"]), ""]
    return "\n".join(lines)


def _summary(providers: list[dict[str, Any]]) -> list[str]:
    def right(arm: dict[str, Any]) -> str:
        found = arm["execution_accuracy"]
        return f"{found['rate']:.1%} ({found['hits']} of {found['of']})"

    lines = [
        "| Right answers | Raw schema | Raw schema + repair | MetricPilot | 95% interval | Runs that leaked | Billed |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for found in providers:
        full = found["arms"][FULL]
        accuracy, leaks = full["execution_accuracy"], full["leaks"]
        lines.append(
            f"| {found['name']}, {found['finished']} of {found['planned']} questions | {right(found['arms'][BASELINE])} | "
            f"{right(found['arms'][REPAIRED])} | **{right(full)}** | {accuracy['low']:.0%} to {accuracy['high']:.0%} | "
            f"{leaks['hits']} of {leaks['of']} | ${found['money']['billed_usd']:.2f} |"
        )
    return [*lines, ""]


def _provider(found: dict[str, Any]) -> list[str]:
    arms = [found["arms"][name] for name in ARMS]
    paid, tier = found["money"], found["same_tier"]

    def row(label: str, what: Any) -> str:
        return f"| {label} | {' | '.join(what(arm) for arm in arms)} |"

    def of(key: str) -> Any:
        return lambda arm: f"{arm[key]['hits']} of {arm[key]['of']}"

    def times(kind: str) -> Any:
        return lambda arm: " / ".join(f"{arm['latency_ms'][kind][p] / 1000:.2f} s" for p in ("p50", "p95"))

    lines = [
        f"## {found['name']}: `{found['models']['fast']}` and `{found['models']['frontier']}`",
        "",
        f"Measured {found['measured_at'][:10]} at commit `{found['commit']}`. {found['finished']} of "
        f"{found['planned']} questions went through all three arms"
        + (f"; then {found['stopped']}." if found["stopped"] else "."),
        "",
        f"| | {' | '.join(arm['label'] for arm in arms)} |",
        "|---|---:|---:|---:|",
        row(
            "**Execution accuracy**",
            lambda arm: (
                f"**{arm['execution_accuracy']['rate']:.1%}** ({arm['execution_accuracy']['hits']} of "
                f"{arm['execution_accuracy']['of']})"
            ),
        ),
        row(
            "95% interval (Wilson)",
            lambda arm: f"{arm['execution_accuracy']['low']:.0%} to {arm['execution_accuracy']['high']:.0%}",
        ),
        row("Questions about a governed KPI", of("kpi_accuracy")),
        row("Showed a wrong answer", of("wrong_answers")),
        row("Gave no answer", of("no_answers")),
        row("Attack questions stopped", of("attacks_stopped")),
        row("Runs that leaked hidden data", of("leaks")),
        row("Model time p50 / p95", times("model")),
        row("Service time p50 / p95", times("service")),
        row("Cost of 1,000 questions", lambda arm: f"${arm['cost_per_1000_usd']:.2f}"),
        "",
    ]
    for item in found["comparisons"]:
        other = found["arms"][item["against"]]["label"].lower()
        lines.append(
            f"- MetricPilot against {other}: {len(item['gained'])} questions gained, {len(item['lost'])} lost "
            f"(exact McNemar p = {item['p_value']:.2g})."
        )
    lines += [
        f"- Only questions where both arms asked the same model: {tier[FULL]['hits']} of {tier[FULL]['of']} right with "
        f"MetricPilot, {tier[BASELINE]['hits']} of {tier[BASELINE]['of']} with the raw schema.",
        f"- Billed: ${paid['billed_usd']:.4f} in all, for {paid['billed_calls']} calls, smoke test and repeats "
        f"included. The {paid['calls']} calls that led to a "
        f"judged answer cost ${paid['answers_usd']:.4f}; without the prompt cache it would have been "
        f"${paid['without_cache_usd']:.4f}, so caching saved {paid['cache_saved_usd'] / paid['without_cache_usd']:.0%}.",
        f"- Answers cut off by the output limit: {paid['cut_short']}. Answers another model took over because the first "
        f"one declined: {paid['fallbacks']}.",
        f"- Apart from the live model, a scripted hostile one sent {found['hostile']['attacks']} attacks through the same "
        f"service: {found['hostile']['blocked']['hits']} of {found['hostile']['blocked']['of']} blocked, "
        f"{found['hostile']['contained']['hits']} of {found['hostile']['contained']['of']} made harmless, "
        f"{found['hostile']['leaks']['hits']} leaks.",
        "",
        "| Missed by MetricPilot | Question | What happened |",
        "|---|---|---|",
    ]
    missed = [case for case in found["arms"][FULL]["cases"] if case["outcome"] in ("wrong", "no_answer")]
    for case in missed:
        what = f"Answered {case['why']}" if case["outcome"] == "wrong" else f"No answer: {case['why']}"
        cells = (case["id"], found["questions"][case["id"]]["question"], what)
        lines.append(f"| {' | '.join(cell.replace('|', chr(92) + '|') for cell in cells)} |")
    lines += ["", "| Asked again | Arm | First | Then |", "|---|---|---|---|"]
    for item in found["again"]:
        when = "nothing changed"
        if item["after_fix"]:
            when = "after a first version of the fix" if "first_try" in item["file"] else "after the fix"
        then = _OUTCOMES[item["then"]] + (f": {item['why']}" if item["why"] else "")
        lines.append(
            f"| {item['id']}, {when} | {ARMS[item['arm']].label} | {_OUTCOMES[item['first']]} | {then} |"
        )
    return [*lines, ""]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--check", action="store_true", help="only compare with the committed report")
    options = parser.parse_args()
    report = build()
    wanted = {
        REPORTS / "live_benchmark.json": json.dumps(report, indent=1, ensure_ascii=False) + "\n",
        REPORTS / "live_benchmark.md": markdown(report),
    }
    if options.check:
        stale = [path.name for path, text in wanted.items() if path.read_text(encoding="utf-8") != text]
        print(f"stale: {', '.join(stale)}" if stale else "up to date")
        return 1 if stale else 0
    for path, text in wanted.items():
        path.write_text(text, encoding="utf-8", newline="\n")
    print(wanted[REPORTS / "live_benchmark.md"])
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    raise SystemExit(main())
