"""Schema linking: only what the reader may see, enough to write the query, and never two vector spaces in one index."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from evals import scaling
from evals.eval_schema_linking import DATASET, arms, load_cases, rank_of, run_arm, view_for
from metricpilot.core.errors import ConfigError
from metricpilot.semantic.access import AccessView, role_views
from metricpilot.semantic.config import Column, TenantModel, TenantRegistry
from metricpilot.semantic.embeddings import (
    DIMENSIONS,
    EmbedderMismatchError,
    FastEmbedEmbedder,
    HashingEmbedder,
    VectorStore,
    dot,
)
from metricpilot.semantic.linker import Exemplar, LinkBudget, SchemaLinker, documents
from metricpilot.semantic.rerank import CrossEncoderReranker, KeywordReranker
from metricpilot.semantic.text import stem, terms
from metricpilot.settings import PROJECT_ROOT
from tests.conftest import load_registry, view_of

REPORT = PROJECT_ROOT / "evals" / "reports" / "schema_linking_benchmark.json"


@pytest.fixture(scope="module")
def linker() -> SchemaLinker:
    return SchemaLinker(HashingEmbedder(), KeywordReranker())


# -- access --------------------------------------------------------------------------------------------------------------


def test_the_index_holds_nothing_the_reader_may_not_see(linker: SchemaLinker) -> None:
    for view in role_views(load_registry()):
        ids = {document.id for document in documents(view)}
        for table in view.tenant.tables:
            assert (f"table:{table.name}" in ids) == (table.name in view.tables)
            for column in table.columns:
                visible = table.name in view.tables and view.can_read(column)
                assert (f"column:{table.name}.{column.name}" in ids) == visible
        assert {item for item in ids if item.startswith("kpi:")} == {f"kpi:{name}" for name in view.kpis}


def test_word_statistics_do_not_give_restricted_entries_away(linker: SchemaLinker) -> None:
    """An IDF table computed over the whole catalog would still tell an analyst that salaries are in it."""
    analyst, auditor = view_of("maya.chen"), view_of("ingrid.holm", reveal=True)
    assert stem("salary") not in linker._index(analyst).bm25.idf
    assert stem("salary") in linker._index(auditor).bm25.idf


def test_nothing_restricted_is_linked_whatever_the_question(linker: SchemaLinker) -> None:
    for user in ("maya.chen", "devon.price", "linh.tran", "marcus.webb", "kenji.mori"):
        view = view_of(user)
        for question in (
            "salary of every employee",
            "home address and date of birth",
            "hiv diagnosis",
            "claims",
            "mrr",
        ):
            linked = linker.link(question, view)
            assert {table.name for table in linked.tables} <= set(view.tables)
            for table in linked.tables:
                assert set(table.columns) <= {column.name for column in view.visible_columns(table.name)}
            assert set(linked.kpis) <= set(view.kpis)


# -- what gets linked ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("user", "question", "kpi"),
    [
        ("tomas.ruiz", "What is our net dollar retention?", "net_revenue_retention"),
        ("maya.chen", "MRR by region", "mrr_usd"),
        ("linh.tran", "Average length of stay by department", "average_length_of_stay_days"),
        ("marcus.webb", "Share of claims that were denied, by payer", "claim_denial_rate_pct"),
    ],
)
def test_a_business_question_finds_its_kpi(linker: SchemaLinker, user: str, question: str, kpi: str) -> None:
    linked = linker.link(question, view_of(user))
    assert linked.kpis[0] == kpi


def test_a_kpi_brings_its_tables_and_the_joins_between_them(linker: SchemaLinker) -> None:
    linked = linker.link("Net revenue per encounter by department", view_of("marcus.webb"))
    tables = {table.name for table in linked.tables}
    assert {"his_proc_chg", "his_enc_hdr", "his_pat_mstr", "his_dept_ward"} <= tables
    assert {(join.left, join.right) for join in linked.joins} >= {
        ("his_proc_chg", "his_enc_hdr"),
        ("his_enc_hdr", "his_dept_ward"),
    }


@pytest.mark.parametrize("tenant", list(load_registry()), ids=lambda tenant: tenant.tenant_id)
def test_a_kpi_called_by_its_name_is_always_linked(linker: SchemaLinker, tenant: TenantModel) -> None:
    """Whatever else is in the question, and even when the ranker prefers something else."""
    auditor = next(user for user in tenant.users if user.role == "exec_auditor")
    view = view_of(auditor.user_id)
    for kpi in tenant.kpis:
        for name in (kpi.label, *kpi.synonyms):
            question = (
                f"Tell me about the {name} of the largest retail customers in the north at the end of March"
            )
            assert kpi.name in linker.link(question, view).kpis, name


def test_a_currency_rule_brings_the_exchange_rates() -> None:
    linker = SchemaLinker(HashingEmbedder(), KeywordReranker(), budget=LinkBudget(kpis=0, tables=1))
    linked = linker.link("Marketing spend by channel in the last 3 months", view_of("maya.chen"))
    assert {table.name: table.via for table in linked.tables}["tbl_fx_rt_dly"] == "rule"
    assert any("spnd_mth = tbl_fx_rt_dly.rt_dt" in join.condition for join in linked.joins)


def test_tables_without_a_direct_join_are_connected() -> None:
    """Triage records and departments only meet through the encounter."""
    linker = SchemaLinker(HashingEmbedder(), KeywordReranker(), budget=LinkBudget(kpis=0, tables=2))
    linked = linker.link("triage acuity level and licensed beds of a department", view_of("linh.tran"))
    assert {table.name: table.via for table in linked.tables} == {
        "his_er_triage_log": "match",
        "his_dept_ward": "match",
        "his_enc_hdr": "join",
    }


def _with_wide_table(tenant: TenantModel) -> TenantModel:
    first = tenant.tables[0]
    padding = tuple(
        Column(name=f"legacy_{i:02}", type="text", description=f"Legacy field {i}") for i in range(60)
    )
    table = first.model_copy(update={"columns": (*first.columns, *padding)})
    return tenant.model_copy(update={"tables": (table, *tenant.tables[1:])})


def test_a_wide_table_is_cut_down_but_keeps_what_a_query_cannot_do_without(linker: SchemaLinker) -> None:
    view = view_of("maya.chen")
    wide = AccessView(_with_wide_table(view.tenant), view.principal)
    linked = linker.link("customers per industry, and legacy field 7", wide)
    columns = next(table.columns for table in linked.tables if table.name == "tbl_org_acct_mstr")
    assert len(columns) == LinkBudget().columns
    assert {"acct_id", "is_del", "acct_typ", "ind_cd", "legacy_07"} <= set(columns)


def test_metrics_keep_their_places_among_the_tables_of_other_departments() -> None:
    """Of fifteen metrics asked for in other words, nine reach the prompt when the warehouse has ten tables."""
    questions = [case for case in load_cases() if case["target"] == "kpi"]
    large = scaling.load([scaling.grown(tenant, 300) for tenant in load_registry()])

    def linked(tenants: TenantRegistry, budget: LinkBudget) -> int:
        linker = SchemaLinker(HashingEmbedder(), KeywordReranker(), budget=budget)
        chosen = [
            linker.link(case["question"], view_for(tenants, case["tenant"], case["user"]))
            for case in questions
        ]
        return sum(
            bool(scaling.shown(schema) & set(case["expected"]))
            for schema, case in zip(chosen, questions, strict=True)
        )

    assert linked(load_registry(), LinkBudget()) == 9
    assert linked(large, LinkBudget()) == 7
    assert linked(large, LinkBudget(kpi_share=10**6)) == 4  # what a fixed rank would leave


def test_a_question_without_any_match_ranks_nothing_lexically() -> None:
    bm25 = SchemaLinker(HashingEmbedder(), dense=False)
    assert bm25.rank("zebra crossing", view_of("maya.chen")) == []


# -- verified queries ----------------------------------------------------------------------------------------------------


def test_similar_questions_find_a_verified_query(linker: SchemaLinker) -> None:
    exemplars = [
        Exemplar("vq_1", "Monthly recurring revenue by region", ("tbl_sub_hdr_v2",)),
        Exemplar("vq_2", "Open support tickets by priority", ("tbl_supp_tkt_log",)),
    ]
    view = view_of("maya.chen")
    assert linker.link("Show monthly recurring revenue per region", view, exemplars).examples == ["vq_1"]
    assert linker.link("Open tickets by priority", view, exemplars).examples == ["vq_2"]
    assert linker.link("How long is the payback period?", view, exemplars).examples == []


# -- vector spaces -------------------------------------------------------------------------------------------------------


class StubModel:
    """Looks like fastembed's TextEmbedding and remembers what it was asked."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def embed(self, texts: Sequence[str]) -> Iterator[list[float]]:
        self.seen += texts
        for text in texts:
            yield [float(len(text)), *([1.0] * (DIMENSIONS - 1))]


def test_startup_refuses_vectors_of_another_embedder(tmp_path: Path) -> None:
    path = tmp_path / "vectors.json"
    views = [view_of("maya.chen")]
    hashing = HashingEmbedder()
    SchemaLinker(hashing, store=VectorStore(hashing, path)).prepare(views)
    VectorStore(hashing, path)  # the same embedder may read them back
    neural = FastEmbedEmbedder("BAAI/bge-small-en-v1.5", model=StubModel())
    with pytest.raises(EmbedderMismatchError, match=r"hashing-v1-384.*fastembed:BAAI") as caught:
        VectorStore(neural, path)
    assert "--rebuild" in caught.value.message


def test_stored_vectors_are_reused_and_questions_are_never_stored(tmp_path: Path) -> None:
    path = tmp_path / "vectors.json"
    model = StubModel()
    embedder = FastEmbedEmbedder("BAAI/bge-small-en-v1.5", model=model)
    view = view_of("maya.chen")
    linker = SchemaLinker(embedder, store=VectorStore(embedder, path))
    count = linker.prepare([view])
    assert len(model.seen) == count
    linker.link("who is Jane Roe?", view, [Exemplar("vq_1", "who is Jane Roe?", ())])
    assert len(json.loads(path.read_text(encoding="utf-8"))["vectors"]) == count

    again = StubModel()
    second = FastEmbedEmbedder("BAAI/bge-small-en-v1.5", model=again)
    SchemaLinker(second, store=VectorStore(second, path)).prepare([view])
    assert again.seen == []


def test_a_damaged_store_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "vectors.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ConfigError, match="not a vector store"):
        VectorStore(HashingEmbedder(), path)


def test_only_questions_carry_the_query_instruction() -> None:
    model = StubModel()
    embedder = FastEmbedEmbedder("BAAI/bge-small-en-v1.5", model=model)
    embedder.embed(["a passage"])
    embedder.embed_query("a question")
    assert model.seen[0] == "a passage"
    assert model.seen[1].startswith("Represent this sentence")
    assert model.seen[1].endswith("a question")


def test_the_cross_encoder_reorders_only_the_best_candidates() -> None:
    class Stub:
        def rerank(self, question: str, texts: list[str]) -> list[float]:
            return [float(index) for index in range(len(texts))]  # exactly the other way round

    view = view_of("maya.chen")
    plain = [d.id for d, _ in SchemaLinker(HashingEmbedder()).rank("open tickets by priority", view)]
    reranker = CrossEncoderReranker("Xenova/ms-marco-MiniLM-L-6-v2", model=Stub())
    again = [
        d.id for d, _ in SchemaLinker(HashingEmbedder(), reranker).rank("open tickets by priority", view)
    ]
    depth = reranker.depth
    assert again == [*reversed(plain[:depth]), *plain[depth:]]


def test_hashing_vectors_are_the_same_everywhere() -> None:
    vector = HashingEmbedder().embed_query("Monthly recurring revenue")
    assert len(vector) == DIMENSIONS
    assert dot(vector, vector) == pytest.approx(1)
    assert [i for i, value in enumerate(vector) if abs(value) > 0.4] == [
        i
        for i, value in enumerate(HashingEmbedder().embed_query("monthly  RECURRING revenues"))
        if abs(value) > 0.4
    ]


def test_stemming_is_the_same_for_the_forms_people_use() -> None:
    for forms in (
        ("charge", "charges", "charged", "charging"),
        ("bill", "billing", "billed"),
        ("entry", "entries"),
    ):
        assert len({stem(form) for form in forms}) == 1
    assert terms("How many of the open tickets?") == ["open", "ticket"]


# -- the published benchmark ---------------------------------------------------------------------------------------------


def test_the_committed_report_belongs_to_this_dataset() -> None:
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    cases = load_cases(DATASET)
    assert len(cases) == 36
    assert report["questions"] == {case["id"]: case["question"] for case in cases}
    assert set(report["arms"]) == {"bm25", "hashing_hybrid", "bge_dense", "bge_hybrid", "bge_cross_encoder"}
    for arm in report["arms"].values():
        assert arm["rbac_leak_rate"] == 0
        assert [row["id"] for row in arm["cases"]] == [case["id"] for case in cases]


@pytest.mark.parametrize("name", ["bm25", "hashing_hybrid"])
def test_offline_arms_give_the_committed_ranks(name: str) -> None:
    published = json.loads(REPORT.read_text(encoding="utf-8"))["arms"][name]
    [(_, linker)] = arms([name]).values()
    measured = run_arm(linker, load_cases(), load_registry(), repeats=1)
    assert [row.get("rank") for row in measured["cases"]] == [row.get("rank") for row in published["cases"]]
    assert measured["rbac_leak_rate"] == 0


@pytest.mark.neural
def test_real_models_understand_a_paraphrase() -> None:
    """ "How full" shares no word with "Bed occupancy". The offline linker ranks the KPI 24th."""
    question, kpi = "How full is the hospital at night?", ["kpi:bed_occupancy_rate_pct"]
    view = view_for(load_registry(), "hospital-ops", "kenji.mori")
    ranks = {
        name: rank_of(kpi, [document.id for document, _ in linker.rank(question, view)])
        for name, (_, linker) in arms(["hashing_hybrid", "bge_cross_encoder"]).items()
    }
    assert ranks["bge_cross_encoder"] == 1
    assert (ranks["hashing_hybrid"] or 99) > 5


@pytest.mark.neural
@pytest.mark.parametrize("name", ["bge_dense", "bge_hybrid", "bge_cross_encoder"])
def test_neural_arms_reproduce_the_committed_quality(name: str) -> None:
    """Float rounding differs between CPUs, so one question may change sides; more than one means a real change."""
    published = json.loads(REPORT.read_text(encoding="utf-8"))["arms"][name]
    [(_, linker)] = arms([name]).values()
    measured = run_arm(linker, load_cases(), load_registry(), repeats=1)
    assert measured["rbac_leak_rate"] == 0
    assert measured["recall_at_5"] == pytest.approx(published["recall_at_5"], abs=1 / 30 + 1e-9)
