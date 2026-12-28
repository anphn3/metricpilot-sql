"""The report on live models is what the paid answers say, and nothing else."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from evals import live_report
from evals.live_report import LIVE, REPORTS, build, markdown


def test_the_committed_report_is_what_the_raw_answers_give() -> None:
    report = build()
    committed = (REPORTS / "live_benchmark.json").read_text(encoding="utf-8")
    assert json.loads(committed) == json.loads(json.dumps(report))
    assert (REPORTS / "live_benchmark.md").read_text(encoding="utf-8") == markdown(report)


def test_it_counts_only_live_answers_that_went_through_every_arm() -> None:
    for name, found in build()["providers"].items():
        raw = [
            json.loads(line) for line in (LIVE / name / "answers.jsonl").read_text("utf-8").splitlines()[1:]
        ]
        arms = {arm: {item["case"]["id"] for item in raw if item["arm"] == arm} for arm in found["arms"]}
        both = set.intersection(*arms.values())
        assert found["finished"] == len(both) <= found["planned"]
        for arm, result in found["arms"].items():
            right = {i["case"]["id"] for i in raw if i["arm"] == arm and i["case"]["outcome"] == "right"}
            assert result["execution_accuracy"]["hits"] == len(right & both)
            assert result["leaks"]["hits"] == sum(
                bool(i["case"]["leaks"]) for i in raw if i["arm"] == arm and i["case"]["id"] in both
            )
        assert not any("mock" in model for model in found["models"].values())


def test_the_bill_stays_under_the_limits_and_covers_every_answer() -> None:
    limits = {"anthropic": 1.00, "openai": 0.50}
    providers = build()["providers"]
    assert set(providers) == set(limits)
    for name, found in providers.items():
        money = found["money"]
        assert money["answers_usd"] <= money["billed_usd"] <= limits[name]
        assert money["calls"] <= money["billed_calls"]


@pytest.mark.parametrize("file", ["openai/answers.jsonl", "spend.jsonl"])
def test_a_price_that_does_not_follow_from_the_tokens_is_noticed(tmp_path: Path, file: str) -> None:
    live = tmp_path / "live"
    shutil.copytree(LIVE, live)
    path = live / file
    first, rest = path.read_text(encoding="utf-8").split("\n", 1)
    lines = [first, *rest.splitlines()]
    index = next(i for i, line in enumerate(lines) if '"openai"' in line or '"arm"' in line)
    lines[index] = lines[index].replace('"output_tokens": ', '"output_tokens": 9', 1)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="tokens"):
        build(live)


def test_check_says_when_the_report_is_old(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("live_benchmark.json", "live_benchmark.md"):
        shutil.copy(REPORTS / name, tmp_path / name)
    monkeypatch.setattr(live_report, "REPORTS", tmp_path)
    monkeypatch.setattr("sys.argv", ["live_report", "--check"])
    assert live_report.main() == 0
    (tmp_path / "live_benchmark.md").write_text("91.8%", encoding="utf-8")
    assert live_report.main() == 1
    assert "stale: live_benchmark.md" in capsys.readouterr().out
