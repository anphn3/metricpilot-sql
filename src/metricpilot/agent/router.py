"""Which model tier writes the SQL. The cheap one, unless a rule of the tenant says the question is hard."""

from __future__ import annotations

import re
from dataclasses import dataclass

from metricpilot.llm.base import Tier
from metricpilot.semantic.config import RouterRules
from metricpilot.semantic.linker import LinkedSchema

_COMPARISON = re.compile(
    r"\b(?:compar\w+|versus|vs|differ\w*|chang(?:e|es|ed)|year[- ]over[- ]year|month[- ]over[- ]month|"
    r"quarter[- ]over[- ]quarter|than (?:last|the previous|in|a)|earlier|previous (?:month|quarter|year))\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Route:
    tier: Tier
    reasons: list[str]


def choose(rules: RouterRules, question: str, linked: LinkedSchema | None, attempt: int) -> Route:
    """Without a linked schema, which the benchmark's raw arms do not have, the question and the attempt decide."""
    reasons: list[str] = []
    if attempt >= rules.frontier_from_attempt:
        reasons.append(f"attempt {attempt}")
    if rules.frontier_if_comparison and _COMPARISON.search(question):
        reasons.append("compares periods or groups")
    if rules.frontier_if_no_metric and linked is not None and not linked.kpis:
        reasons.append("no governed metric fits")
    hits = linked.hits if linked is not None else []
    touched = {hit.id.partition(":")[2].partition(".")[0] for hit in hits if hit.kind != "kpi"}
    if len(touched) > rules.frontier_if_tables_over:
        reasons.append(f"the best matches are spread over {len(touched)} tables")
    return Route("frontier", reasons) if reasons else Route("fast", ["no rule asks for more"])
