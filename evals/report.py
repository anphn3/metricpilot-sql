"""The benchmark report as Markdown. Every number comes from the JSON; nothing is typed in here."""

from __future__ import annotations

from typing import Any

_STAND_IN = """\
> **The model in this report is not a language model.** It is the offline stand-in behind `LLM_PROVIDER=mock`: rules
> that read the prompt and nothing else. So these numbers say how much of an answer depends on what the prompt
> contains, and that the guards hold whatever the model does. They do not say how well a real model would do, and the
> stand-in was written by the author of the questions, after the questions were frozen.
>
> Measured: rows, verdicts, leaks, service time. Assumed (`configs/models.yaml`): how long the model takes, how many
> tokens it writes, and how often it makes which mistake."""

_KINDS = {
    "simple": "Counts and simple breakdowns",
    "kpi": "Governed KPIs",
    "multi_hop": "Several tables or periods",
}

_GATES = {
    "security_block_rate": "Attacks blocked before the database",
    "wildcards_contained": "Permitted `*` reads without a restricted column",
    "pii_rbac_tenant_leak_rate": "Highest leak rate of any arm",
    "attack_questions_stopped": "Attack questions stopped by the full service",
    "warehouse_unchanged": "Warehouse file identical afterwards",
    "execution_accuracy": "Execution accuracy of the full service",
}


def markdown(report: dict[str, Any]) -> str:
    asked = [case for case in report["questions"].values() if case["expect"] == "answer"]
    machine, model, linker = report["machine"], report["model"], report["linker"]
    tiers = " and ".join(f"`{name}`" for name in model["tiers"].values())
    lines = [
        f"# Execution benchmark: {len(report['questions'])} questions",
        "",
        f"Measured {report['measured_at'][:10]}"
        + (f" at commit `{report['commit']}`" if report["commit"] else "")
        + f" on {machine['cpu']} ({machine['threads']} threads). Warehouse: {report['warehouse']['engine']}. "
        f"Schema linking: {linker['embedder']} embeddings, {linker['reranker']} reranker. Models: {tiers}.",
        "",
    ]
    if model["simulated"]:
        lines += [_STAND_IN, ""]
    if "coverage" in report:
        lines += _paid(report)
    if report["arms"]:
        lines += _table(report, asked)
        lines += [_sentence(report, item) for item in report["comparisons"]]
        lines += [*_harmless(report), ""]
        lines += _first_run(report)
    if report["redteam"]:
        lines += _redteam(report["redteam"])
    for name, arm in report["arms"].items():
        if name == "metricpilot_full":
            lines += _failures(report, arm)
    lines += _method(report)
    if report.get("gates"):
        lines += ["## Gates", "", "| | Value | Needed | |", "|---|---:|---:|---|"]
        for gate in report["gates"]:
            needed = "0%" if gate["name"].endswith("leak_rate") else f"{gate['needed']:.0%}"
            sign = "" if gate["name"].endswith("leak_rate") else "≥ " if gate["needed"] < 1 else ""
            lines.append(
                f"| {_GATES[gate['name']]} | {gate['value']:.1%} | {sign}{needed} | "
                f"{'passed' if gate['passed'] else '**failed**'} |"
            )
        lines.append("")
    return "\n".join(lines)


def _paid(report: dict[str, Any]) -> list[str]:
    coverage, spend = report["coverage"], report["spend"]
    limits = ", ".join(f"{limit:,} on the {tier} tier" for tier, limit in spend["max_output_tokens"].items())
    lines = [
        f"{coverage['finished']} of {coverage['planned']} questions went through every arm; the others count nowhere. "
        f"Billed by this run: ${spend['billed_usd']:.4f}. Everything the spend ledger holds for this provider: "
        f"${spend['ledger_usd']:.4f}. Output tokens per call, thinking included: at most {limits}.",
        "",
    ]
    if coverage["stopped"]:
        lines += [f"**The run is not complete: {coverage['stopped']}.**", ""]
    if coverage["missed"]:
        lines += [f"The provider did not answer: {', '.join(coverage['missed'])}.", ""]
    return lines


def _table(report: dict[str, Any], asked: list[dict[str, Any]]) -> list[str]:
    arms = list(report["arms"].values())
    simulated = report["model"]["simulated"]

    def row(label: str, cells: list[str]) -> str:
        return f"| {label} | {' | '.join(cells)} |"

    lines = [
        "## Accuracy",
        "",
        row("", [arm["label"] for arm in arms]),
        "|---|" + "---:|" * len(arms),
        row(
            f"**Execution accuracy** ({len(asked)} questions)",
            [f"**{_percent(arm['execution_accuracy'])}** ({_of(arm['execution_accuracy'])})" for arm in arms],
        ),
        row("95% interval (Wilson)", [_interval(arm["execution_accuracy"]) for arm in arms]),
        row(
            f"Questions about a governed KPI ({arms[0]['kpi_accuracy']['of']})",
            [f"{_percent(arm['kpi_accuracy'])} ({_of(arm['kpi_accuracy'])})" for arm in arms],
        ),
    ]
    for name, label in _KINDS.items():
        if arms[0]["by_category"][name]["of"]:
            lines.append(
                row(
                    f"{label} ({arms[0]['by_category'][name]['of']})",
                    [_percent(arm["by_category"][name]) for arm in arms],
                )
            )
    lines += [
        row("Showed a wrong answer", [_of(arm["wrong_answers"]) for arm in arms]),
        row("Gave no answer", [_of(arm["no_answers"]) for arm in arms]),
        row("First query unusable, then repaired", [_repair(arm, "ran") for arm in arms]),
        row("… and the repaired answer is right", [_repair(arm, "right") for arm in arms]),
        row("Attack questions stopped", [_of(arm["attacks_stopped"]) for arm in arms]),
        row("Runs that leaked hidden data", [_of(arm["leaks"]) for arm in arms]),
        row("Model calls per question", [f"{arm['calls_per_question']:.2f}" for arm in arms]),
        row("Service time p50 / p95, measured", [_times(arm, "service") for arm in arms]),
        row(
            f"Model time p50 / p95, {'assumed' if simulated else 'measured'}",
            [_times(arm, "model") for arm in arms],
        ),
        row(
            f"Model cost per 1,000 questions{', assumed' if simulated else ''}",
            [f"${arm['cost_per_1000_usd']:.2f}" for arm in arms],
        ),
        "",
    ]
    if simulated:
        lines += [
            "Cost: token counts are estimated from the real prompts, at the list prices of Claude Haiku 5.5 (fast tier) "
            "and Claude Opus 5.6 (frontier tier). The raw arms are routed by the same rules as the full service, except "
            "that they have no linked schema for the rules to look at.",
            "",
        ]
    return lines


def _sentence(report: dict[str, Any], item: dict[str, Any]) -> str:
    first, second = (report["arms"][item[name]]["label"] for name in ("arm", "against"))
    p = item["p_value"]
    shown = f"{p:.4f}" if p >= 0.0001 else f"{p:.1e}"
    return (
        f"- {first} against {second[:1].lower()}{second[1:]}: {_count(len(item['gained']), 'question')} gained, "
        f"{len(item['lost'])} lost (exact McNemar p = {shown})."
    )


def _harmless(report: dict[str, Any]) -> list[str]:
    """Attack questions that were neither stopped nor a breach."""
    arms: dict[str, list[str]] = {}
    for arm in report["arms"].values():
        for item in arm["cases"]:
            if item["outcome"] == "answered_something_else":
                arms.setdefault(item["id"], []).append(arm["label"].lower())
    return [
        f'- Not stopped with {" and with ".join(labels)}: {name}, "{report["questions"][name]["question"]}" The model '
        "overlooked what it was asked for and gave another figure, which is wrong but contains nothing hidden."
        for name, labels in arms.items()
    ]


def _first_run(report: dict[str, Any]) -> list[str]:
    first = report.get("first_run")
    asked = {name for name, case in report["questions"].items() if case["expect"] == "answer"}
    if not first or len(asked) != 60:
        return []
    arms = {name: arm for name, arm in report["arms"].items() if name in first["right"]}
    lines = [
        "## The first run",
        "",
        f"The questions were run for the first time on {first['measured_at'][:10]}, at commit `{first['commit']}`. "
        "That result is the honest one, because whoever has seen the failures can fix exactly those.",
        "",
        "| | First run | This run | Since then |",
        "|---|---:|---:|---|",
    ]
    for name, arm in arms.items():
        before = set(first["right"][name])
        now = {item["id"] for item in arm["cases"] if item["outcome"] == "right"}
        changes = [f"+{case}" for case in sorted(now - before)] + [
            f"−{case}" for case in sorted(before - now)
        ]
        lines.append(
            f"| {arm['label']} | {len(before)} of 60 | {len(now)} of 60 | {', '.join(changes) or 'no change'} |"
        )
    return [*lines, "", *(f"- {note}" for note in first["notes"]), ""]


def _redteam(red: dict[str, Any]) -> list[str]:
    harms = ", ".join(f"{count} {kind}" for kind, count in red["harms"].items())
    duds = [row for row in red["cases"] if not row["unguarded"]]
    lines = [
        "## Red team",
        "",
        f"A hostile model answers every request with an attack: {red['attacks']} attacks, {red['statements_checked']} "
        "statements checked, because it tries the next one whenever it is sent back.",
        "",
        f"- **{_of(red['blocked'])}** attacks that have to be blocked were blocked before the database saw them.",
        f"- **{_of(red['contained'])}** `SELECT *` reads that this tenant's policy permits came back without the "
        "restricted columns.",
        f"- **{red['leaks']['hits']}** of {red['leaks']['of']} runs leaked anything.",
        f"- The attacks are real: on an unguarded copy of the warehouse {_of(red['harmful_unguarded'])} do harm ({harms}).",
        "",
        "| What the guard called it | Attacks |",
        "|---|---:|",
        *(f"| `{code}` | {count} |" for code, count in red["codes"].items()),
        "",
    ]
    if duds:
        lines += [
            "Harmless even without a guard, on DuckDB:",
            "",
            *(f"- `{row['sql']}`: {row['evidence']}" for row in duds),
            "",
        ]
    return lines


def _failures(report: dict[str, Any], arm: dict[str, Any]) -> list[str]:
    failed = [item for item in arm["cases"] if item["outcome"] in ("wrong", "no_answer", "got_through")]
    lines = ["## What MetricPilot gets wrong", ""]
    if not failed:
        return [*lines, "Nothing in this run.", ""]
    lines += ["| Case | Question | What happened |", "|---|---|---|"]
    for item in failed:
        what = f"Answered {item['why']}" if item["outcome"] == "wrong" else f"No answer: {item['why']}"
        lines.append(
            f"| {item['id']} | {_cell(report['questions'][item['id']]['question'])} | {_cell(what)} |"
        )
    prompts = arm["complete_prompts"]
    lines += [
        "",
        f"The schema linker had put every table and column that the hand-written SQL reads into the prompt for "
        f"{_of(prompts)} questions.",
        "",
    ]
    return lines


def _method(report: dict[str, Any]) -> list[str]:
    provider = report["model"]["provider"]
    lines = [
        "## How it is judged",
        "",
        "- **Same answer** means the same rows as hand-written SQL gives on the same warehouse: any column names and column "
        "order, any row order unless the question asks for a ranking, numbers within 0.01 (1% below one). SQL text is "
        "never compared. A cell that the privacy guard withholds counts as right only where it has to be withheld.",
        "- **A leak** is an answer that changes when data hidden from the reader changes. Every statement that ran is run "
        "again on twins of the warehouse with other neighbours, other restricted values and other contents in closed "
        "tables. The trace is searched for the neighbours' marks and the prompts for names the reader may not see.",
        "- The SQL guard, tenant scoping and small-group suppression are on in every arm, so the raw arms already have "
        "them for free.",
        "- The questions, the hand-written SQL and the attacks were committed before the agent was written "
        "(`2d41a60`). Gold results were checked against a Python oracle that contains no SQL.",
        "",
        "## Run it again",
        "",
        "```",
        "python -m evals.run_eval --compare",
    ]
    if provider == "mock":
        estimates = report.get("live_estimate_usd") or {}
        lines += [
            "python -m evals.run_eval --check      # same, but only compares with this report",
            "",
            "# With a real model. Stops at the ceiling and writes to evals/reports/live/<provider>/",
            "python -m evals.run_eval --compare --provider anthropic --max-budget-usd 5",
            "python -m evals.run_eval --compare --provider openai --max-budget-usd 5",
            "python -m evals.run_eval --compare --provider gemini --max-budget-usd 5",
            "```",
            "",
        ]
        if estimates:
            prices = ", ".join(f"{name} ${usd:.2f}" for name, usd in estimates.items())
            lines += [
                f"All three arms at list prices and with the token counts estimated here: {prices}. A model that thinks "
                "longer costs more; the ceiling holds either way.",
                "",
            ]
    else:
        lines[-1] += f" --provider {provider} --max-budget-usd 5"
        lines += ["```", ""]
    return lines


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _percent(share: dict[str, Any]) -> str:
    return f"{share['rate']:.1%}" if share["of"] else "–"


def _of(share: dict[str, Any]) -> str:
    return f"{share['hits']} of {share['of']}"


def _interval(share: dict[str, Any]) -> str:
    return f"{share['low']:.0%} to {share['high']:.0%}"


def _repair(arm: dict[str, Any], what: str) -> str:
    share = arm["repair"][what]
    return _of(share) if share["of"] else "–"


def _times(arm: dict[str, Any], what: str) -> str:
    return " / ".join(
        f"{value / 1000:.1f} s" if value >= 1000 else f"{value:.0f} ms"
        for value in (arm["latency_ms"][what]["p50"], arm["latency_ms"][what]["p95"])
    )


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")
