"""The documents keep their word: links lead somewhere, numbers are those of the reports, commands exist, and the
onboarding example in the README works as it is printed."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml

from evals import run_eval
from evals.stats import wilson
from metricpilot.core.errors import ConfigError
from metricpilot.settings import PROJECT_ROOT
from scripts.doc_links import DOCUMENTS, stale_links
from tests.conftest import WAREHOUSE, Client, serving, settings_for

TEXT = {name: (PROJECT_ROOT / name).read_text(encoding="utf-8") for name in DOCUMENTS}
README, ARCHITECTURE, DEMO, INTERVIEW = (TEXT[name] for name in DOCUMENTS)
REPORTS = PROJECT_ROOT / "evals" / "reports"
FENCE = re.compile(r"^ *```(\w*)\n(.*?)^ *```$", re.MULTILINE | re.DOTALL)
CODE = re.compile(r"`([^`\n]+)`")


def report(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((REPORTS / f"{name}.json").read_text(encoding="utf-8"))
    return loaded


# -- links -----------------------------------------------------------------------------------------------------------------


def anchors(markdown: str) -> set[str]:
    """The ids that GitHub gives to headings."""
    headings = re.findall(r"^#+ (.+)$", FENCE.sub("", markdown), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}


@pytest.mark.parametrize("name", DOCUMENTS)
def test_links_lead_somewhere(name: str) -> None:
    folder, lost = (PROJECT_ROOT / name).parent, []
    links = re.findall(r"\]\(([^)\s]+)\)", FENCE.sub("", TEXT[name]))
    for link in links:
        path, _, anchor = link.partition("#")
        if path.startswith("http"):
            continue
        target = (folder / path).resolve() if path else PROJECT_ROOT / name
        if not target.exists():
            lost.append(link)
        elif anchor and not re.fullmatch(r"L\d+", anchor):
            lost += [] if anchor in anchors(target.read_text(encoding="utf-8")) else [link]
    assert links
    assert lost == []


@pytest.mark.parametrize("name", DOCUMENTS)
def test_line_numbers_are_up_to_date(name: str) -> None:
    """When this fails: python -m scripts.doc_links --write"""
    assert list(stale_links(PROJECT_ROOT / name)) == []


def test_the_tests_that_are_named_exist() -> None:
    source = "\n".join(path.read_text(encoding="utf-8") for path in (PROJECT_ROOT / "tests").glob("*.py"))
    for name in sorted(set(re.findall(r"\btest_\w+", "\n".join(TEXT.values())))):
        assert f"def {name}(" in source or (PROJECT_ROOT / "tests" / f"{name}.py").exists(), name


# -- numbers ---------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", DOCUMENTS)
def test_copied_rows_are_those_of_the_report(name: str) -> None:
    for source, table in re.findall(r"<!-- rows from (\S+) -->\n(.*?)\n\n", TEXT[name] + "\n\n", re.DOTALL):
        original = (PROJECT_ROOT / source).read_text(encoding="utf-8").splitlines()
        _, _, *rows = table.splitlines()  # a header may be shorter than the original
        assert rows
        assert [row for row in rows if row not in original] == []


def test_counts_are_those_of_the_benchmark() -> None:
    """Every "n of 60" and its like, wherever it stands."""
    benchmark, attacks = report("latest_benchmark"), report("latest_benchmark")["redteam"]
    arms = benchmark["arms"].values()
    keys = ("execution_accuracy", "wrong_answers", "no_answers", "kpi_accuracy", "attacks_stopped", "leaks")
    known = {(arm[key]["hits"], arm[key]["of"]) for arm in arms for key in keys}
    known |= {(attacks[key]["hits"], attacks[key]["of"]) for key in ("blocked", "leaks", "harmful_unguarded")}
    questions = benchmark["arms"]["metricpilot_full"]
    known.add(
        (questions["execution_accuracy"]["of"] - questions["kpi_accuracy"]["of"], 60)
    )  # about no metric
    for live in report("live_benchmark")["providers"].values():
        known.add((live["finished"], live["planned"]))
        known |= {(arm[key]["hits"], arm[key]["of"]) for arm in live["arms"].values() for key in keys}
    for name, text in TEXT.items():
        found = re.findall(r"\b(\d+) of (?:the |my |its |the benchmark's )?(60|74|78|80)\b", text)
        assert {(int(hits), int(of)) for hits, of in found} <= known, name
        assert found or name == "ARCHITECTURE.md"


def test_sentences_with_numbers_agree_with_the_reports() -> None:
    benchmark, linking = report("latest_benchmark"), report("schema_linking_benchmark")
    full, raw, repair = (
        benchmark["arms"][key] for key in ("metricpilot_full", "raw_schema", "raw_plus_heal")
    )
    attacks, price = benchmark["redteam"], benchmark["live_estimate_usd"]
    against_raw, against_repair = benchmark["comparisons"][:2]
    real, default = (linking["arms"][key] for key in ("bge_cross_encoder", "hashing_hybrid"))
    small, _, large = report("scaling_benchmark")["sizes"]
    harms = attacks["harms"]
    at_most = f"{wilson(0, attacks['attacks'])[1]:.1%}"
    guard = f"{large['guard_ms']:.0f} ms instead of {small['guard_ms']:.0f}"
    metrics, others = (
        [
            sum(size["arms"]["bge_cross_encoder"]["in_prompt"][kind][0] for kind in kinds)
            for size in (small, large)
        ]
        for kinds in (("kpi",), ("table", "column"))
    )
    said = {
        "README.md": [
            f"{full['execution_accuracy']['hits']} of 60 questions right with it, "
            f"{raw['execution_accuracy']['hits']} of 60 without",
            f"{attacks['blocked']['hits']} of {attacks['blocked']['of']} attacks that must be blocked were blocked",
            f"a true rate of up to {at_most}",
            f"{len(against_raw['gained'])} questions gained, none lost (exact McNemar test, "
            f"p = {against_raw['p_value']:.1e})",
            f"Against raw schema with repair: {len(against_repair['gained'])} gained, none lost",
            f"{attacks['attacks']} attacks, {attacks['statements_checked']} statements",
            f"{harms['shows hidden data']} show hidden data, {harms['changes data']} change data, "
            f"{harms['keeps the server busy']} keep the server busy",
            f"among the first five for {real['recall_at_5']:.1%} of {linking['answerable']} questions",
            f"The offline default manages {default['recall_at_5']:.1%}",
            f"finds {linking['neural_against_offline']['gained']} more than the offline default and loses "
            f"{linking['neural_against_offline']['lost']} (p = {linking['neural_against_offline']['p_value']:.4f})",
            f"takes {real['latency_ms']['p50']:.0f} ms on a laptop CPU",
            f"The guard needs {guard}",
            f"for {metrics[1]} of 15 questions",
            f"for {others[1]} of 15, down from all {others[0]}",
            f"${price['anthropic']:.2f} for Claude, ${price['openai']:.2f} for OpenAI and "
            f"${price['gemini']:.2f} for Gemini",
        ],
        "docs/DEMO_SCRIPT.md": [
            f"{full['execution_accuracy']['hits']} of 60 right, with the bare schema "
            f"{raw['execution_accuracy']['hits']}",
            f"I had a hostile model send {attacks['attacks']} attacks",
            f"{attacks['harmful_unguarded']['hits']} of them do damage",
            f"{real['recall_at_5']:.0%}".replace("%", " percent of the time"),
        ],
        "docs/INTERVIEW_DEEP_DIVE.md": [
            f"{real['recall_at_5']:.1%}, against {default['recall_at_5']:.1%}",
            f"{real['latency_ms']['p50']:.0f} ms and {real['latency_ms']['p95']:.0f} ms",
            f"{full['latency_ms']['service']['p50']:.0f} ms and {full['latency_ms']['service']['p95']:.0f} ms",
            f"${price['anthropic']:.2f}, ${price['openai']:.2f}, ${price['gemini']:.2f}",
            f"{full['execution_accuracy']['low']:.0%} to {full['execution_accuracy']['high']:.0%}",
            f"a true rate of {at_most}",
            f"The guard takes {guard}",
            f"for {others[1]} of 15 questions, and with ten tables it was all {others[0]}",
            f"{len(against_raw['gained'])} gained, none lost",
        ],
    }
    assert repair["repair"]["right"] == {
        **repair["repair"]["right"],
        "hits": 1,
        "of": 5,
    }  # "four of those five"
    assert metrics[0] == metrics[1]  # "metrics are found as often as with ten tables"
    for name, sentences in said.items():
        text = " ".join(TEXT[name].split())
        assert [sentence for sentence in sentences if sentence not in text] == [], name


def test_sentences_about_live_models_agree_with_the_report() -> None:
    providers = report("live_benchmark")["providers"]
    right, raw, stopped, bill, same = ({} for _ in range(5))  # type: tuple[dict[str, Any], ...]
    for name, found in providers.items():
        full, bare = found["arms"]["metricpilot_full"], found["arms"]["raw_schema"]
        right[name], raw[name] = full["execution_accuracy"], bare["execution_accuracy"]
        stopped[name], bill[name] = full["attacks_stopped"], found["money"]
        both = found["same_tier"]
        same[name] = " against ".join(
            f"{both[arm]['hits']} of {both[arm]['of']}" for arm in ("metricpilot_full", "raw_schema")
        )
    lost = {
        (name, case) for name, item in providers.items() for case in item["comparisons"][0]["lost"]
    }  # against the raw schema
    saved = {
        name: f"{item['cache_saved_usd'] / item['without_cache_usd']:.0%}" for name, item in bill.items()
    }
    said = {
        "README.md": [
            *(
                f"{right[name]['hits']} of {right[name]['of']} against {raw[name]['hits']} of {raw[name]['of']}"
                for name in providers
            ),
            f"intervals, {right['anthropic']['low']:.0%} and {right['openai']['low']:.0%}, are far above",
            f"stopped {stopped['anthropic']['hits']} of {stopped['anthropic']['of']} with Claude and "
            f"{stopped['openai']['hits']} of {stopped['openai']['of']} with OpenAI",
            f"made Claude {saved['anthropic']} cheaper and OpenAI {saved['openai']}",
            f"it is {same['anthropic']} for Claude and {same['openai']} for OpenAI",
            f"4 of the {len(lost)} cases",
        ],
        "docs/INTERVIEW_DEEP_DIVE.md": [
            *(
                f"{right[name]['hits']} of {right[name]['of']}, against {raw[name]['hits']}"
                for name in providers
            ),
            f"${bill['anthropic']['billed_usd']:.2f} and ${bill['openai']['billed_usd']:.2f}",
        ],
        "docs/DEMO_SCRIPT.md": [
            f"OpenAI gets {right['openai']['hits']} of {right['openai']['of']} right with the definitions and "
            f"{raw['openai']['hits']} without. Claude gets {right['anthropic']['hits']} of "
            f"{right['anthropic']['of']} against {raw['anthropic']['hits']}",
        ],
    }
    for name, sentences in said.items():
        text = " ".join(TEXT[name].split())
        assert [sentence for sentence in sentences if sentence not in text] == [], name
    assert all(arm["leaks"]["hits"] == 0 for item in providers.values() for arm in item["arms"].values())


async def impact(api: Client, user: str, metric: str, **change: Any) -> dict[str, Any]:
    response = await api.call(user, "POST", "/simulator/metric-impact", json={"metric": metric, **change})
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()["metrics"][0]
    return found


async def test_one_forgotten_condition_does_what_the_table_says(api: Client) -> None:
    for label, user, metric, condition in (
        ("Claim denial rate", "marcus.webb", "claim_denial_rate_pct", "latest_version_only"),
        ("30-day readmission rate", "linh.tran", "readmission_rate_30d_pct", "unplanned_only"),
        ("Net cash collected", "tomas.ruiz", "net_cash_collected_usd", "first_delivery_only"),
    ):
        found = await impact(api, user, metric, without_filters=[condition])
        before, after = (
            f"${found[side] / 1e6:.1f} million" if metric.endswith("usd") else f"{found[side]:.1f}%"
            for side in ("before", "after")
        )
        assert f"| {label} | {before} | {after} |" in README


async def test_a_longer_window_does_what_the_documents_say(api: Client) -> None:
    change = {"parameters": {"lookback_days": 60}}
    found = await impact(api, "marcus.webb", "readmission_rate_30d_pct", **change)
    assert f"from {found['before']:.1f}% to {found['after']:.1f}%, neurology moves most" in README
    assert f"{found['before']:.1f} becomes {found['after']:.1f} percent, neurology moves most" in DEMO
    split = await impact(api, "marcus.webb", "readmission_rate_30d_pct", **change, by="department")
    moved = {row["group"][0]: row["change"] for row in split["rows"] if row["change"] is not None}
    assert max(moved, key=moved.__getitem__) == "Neurology"


async def test_two_permitted_questions_give_a_withheld_number_away(api: Client) -> None:
    """A limit that the documents admit. If this fails because somebody closed it, they have to say so."""
    counted = """SELECT {columns} COUNT(DISTINCT e.pat_id) AS patients FROM his_readm_lnk AS l
                 JOIN his_enc_hdr AS e ON e.enc_id = l.idx_enc_id JOIN his_dept_ward AS d ON d.dept_id = e.dept_id
                 WHERE l.is_planned_readm = 0 AND l.gap_days BETWEEN 1 AND 30 {more}"""

    async def rows(columns: str, more: str) -> list[list[Any]]:
        run = await api.ask("marcus.webb", counted.format(columns=columns, more=more))
        assert run["status"] == "COMPLETED", run["stop"]
        found: list[list[Any]] = run["result"]["rows"]
        return found

    split = dict(await rows("d.dept_nm,", "GROUP BY d.dept_nm"))
    assert split["Palliative Care"] == "<5 suppressed"
    everybody, others = (
        (await rows("", ""))[0][0],
        (await rows("", "AND d.dept_nm <> 'Palliative Care'"))[0][0],
    )
    assert 0 < everybody - others < 5
    assert f"{everybody} patients came back unplanned within 30 days, {others} without Palliative" in README
    assert (
        f"{everybody} patients came back unplanned within 30 days, {others} without Palliative"
        in ARCHITECTURE
    )
    assert f"{everybody} in the whole hospital, {others} without Palliative Care" in INTERVIEW


# -- commands --------------------------------------------------------------------------------------------------------------


def commands() -> list[str]:
    everything = "\n".join(TEXT.values())
    blocks = [line.strip() for _, block in FENCE.findall(everything) for line in block.splitlines()]
    return [*blocks, *CODE.findall(FENCE.sub("", everything))]


def test_commands_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    targets = set(
        re.findall(r"^([\w-]+):", (PROJECT_ROOT / "Makefile").read_text(encoding="utf-8"), re.MULTILINE)
    )
    scripts = json.loads((PROJECT_ROOT / "web" / "package.json").read_text(encoding="utf-8"))["scripts"]
    seen = set()
    for command in commands():
        program, *words = command.partition("  #")[0].split() or [""]
        if program == "make":
            assert set(words) <= targets, command
        elif program == "npm" and words[0] != "ci":
            assert words[words[0] == "run"] in scripts, command
        elif program == "python" and words[0] == "-m":
            assert importlib.util.find_spec(words[1]), command
            if words[1] == "evals.run_eval":
                monkeypatch.setattr(sys, "argv", words[1:])
                run_eval._arguments()
        else:
            continue
        seen.add(program)
    assert seen == {"make", "npm", "python"}


def test_settings_and_files_exist() -> None:
    known = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    for command in commands():
        for name in re.findall(r"\b([A-Z][A-Z_]+)=[\w\"]", command) + re.findall(r"\b\w+_API_KEY\b", command):
            assert re.search(rf"\b{name}=", known), name
        if re.fullmatch(r"[\w.-]+(/[\w.-]+)+\.\w+", command):
            assert (PROJECT_ROOT / command).exists(), command


# -- the onboarding example ------------------------------------------------------------------------------------------------

CLINIC = next(block for _, block in FENCE.findall(README) if block.startswith("tenant_id:"))
ID = yaml.safe_load(CLINIC)["tenant_id"]
QUESTION = re.search(r"\"([^\"]+)\" is answered by the definition", README)


def tenants_with(definition: str, tmp_path: Path) -> Path:
    folder = tmp_path / "tenants"
    shutil.copytree(PROJECT_ROOT / "configs" / "tenants", folder)
    (folder / "lakeside_clinic.yaml").write_text(definition, encoding="utf-8")
    return folder


@pytest.fixture
async def clinic(tmp_path: Path) -> AsyncIterator[Client]:
    """The table from step 1: a column that the file does not mention, and another clinic that missed everything."""
    path = tmp_path / "warehouse.duckdb"
    shutil.copy(WAREHOUSE, path)
    rows = [(ID, "CARD", "KEPT")] * 10 + [(ID, "CARD", "NOSH")] * 2 + [(ID, "CARD", "CNCL")] * 3
    rows += [(ID, "DERM", "KEPT")] * 5 + [(ID, "DERM", "NOSH")] * 5 + [("hilltop-clinic", "DERM", "NOSH")] * 9
    with duckdb.connect(str(path)) as warehouse:
        warehouse.execute(
            "CREATE TABLE apt_hdr (tenant_id TEXT, apt_id TEXT, apt_dt DATE, spec_cd TEXT, apt_sts TEXT, "
            "pat_phone TEXT, note_txt TEXT)"
        )
        warehouse.executemany(
            "INSERT INTO apt_hdr VALUES (?, ?, DATE '2026-10-05', ?, ?, '555-0100', 'afraid of needles')",
            [(tenant, f"A{number}", *row) for number, (tenant, *row) in enumerate(rows)],
        )
    folder = tenants_with(CLINIC, tmp_path)
    async with serving(settings_for(tmp_path, tenants_dir=folder, warehouse_duckdb_path=path)) as client:
        yield client


async def test_the_onboarding_example_works_as_printed(clinic: Client) -> None:
    assert QUESTION
    run = await clinic.ask("rosa.lind", QUESTION[1])
    assert [metric["name"] for metric in run["answer"]["lineage"]["metrics"]] == ["no_show_rate_pct"]
    assert {label: round(rate, 1) for label, rate in run["result"]["rows"]} == {"CARD": 16.7, "DERM": 50.0}
    refused = await clinic.ask("rosa.lind", "SELECT pat_phone FROM apt_hdr")
    assert "`SELECT pat_phone FROM apt_hdr` is refused" in README
    assert (refused["status"], refused["stop"]["code"]) == ("BLOCKED", "restricted_column")
    undeclared = await clinic.ask("rosa.lind", "SELECT note_txt FROM apt_hdr")
    trace = (await clinic.call("rosa.lind", "GET", f"/runs/{undeclared['id']}/trace")).text
    assert "There is no column called note_txt" in trace
    assert "needles" not in trace


@pytest.mark.parametrize(
    ("printed", "mistake", "named"),
    [
        ("a.apt_sts = 'NOSH'", "a.apt_sts = = 'NOSH'", "no_show_rate_pct"),
        ("sql: a.apt_dt", "sql: a.apt_day", "apt_day"),
        ("tables: [apt_hdr]", "tables: [apt_hrd]", "apt_hrd"),
    ],
)
async def test_a_file_that_does_not_hold_together_stops_the_start(
    tmp_path: Path, printed: str, mistake: str, named: str
) -> None:
    assert CLINIC.count(printed) == 1
    folder = tenants_with(CLINIC.replace(printed, mistake), tmp_path)
    with pytest.raises(ConfigError, match=named):
        async with serving(settings_for(tmp_path, tenants_dir=folder)):
            pass
