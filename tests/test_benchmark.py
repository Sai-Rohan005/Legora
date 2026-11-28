"""Hand-computed retrieval metrics and human-review safeguards; no service calls."""

import csv
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from eval.benchmark_data import (
    BenchmarkQuestion, assign_splits, canonical_labels, load_final_gold, validate_dataset,
)
from eval.models import ACTS, Draft, Provision
from eval.run_benchmark import (
    CONFIGURATIONS, gate_test, grounding_pass, main, render_results, retrieval_metrics, summarize,
)
from eval.storage import read_jsonl, write_jsonl
from eval.benchmark_data import Candidate
from scripts.generate_candidates import make_candidate, rare_vocabulary, main as generate_main
from scripts.review_candidates import FIELDS, accepted_questions, export_review, finalize, read_review


def provision(act: str = "BNS", number: int = 1) -> Provision:
    """Provide a tiny synthetic source fixture; never write it into real benchmark data."""
    prefix = "CONST" if act == "Constitution" else act
    return Provision(chunk_id=f"{prefix}-{number}", act=act, text="Extraordinary misappropriation describes this fixture.")


def question(act: str, number: int) -> BenchmarkQuestion:
    """Assign a distinct fictional test scenario and supporting fixture ID."""
    source = provision(act, number)
    return BenchmarkQuestion(id=f"human-{act}-{number}", question=f"Scenario {act} number {number}?",
                             act=act, gold_provisions=[source.chunk_id], split="dev")


def review_row(identifier: str, act: str, label: str, text: str) -> dict[str, str]:
    """An explicit human acceptance fixture with JSON-encoded support labels."""
    return {**dict.fromkeys(FIELDS, ""), "id": identifier, "act": act, "question": text,
            "origin": "human", "decision": "accept", "human_authored": "yes", "gold_provisions": json.dumps([label])}


def test_multi_provision_metrics_and_duplicate_rank_cost() -> None:
    """A repeated subsection consumes rank three but earns no second provision credit."""
    scores = retrieval_metrics(["BNS-303", "BNS-304"], ["BNS-999", "BNS-303(2)", "BNS-303(3)", "BNS-304"])
    assert [scores[f"recall_at_{k}"] for k in (1, 3, 5, 10)] == [0, .5, 1, 1]
    assert scores["mrr"] == .5 and scores["hit_rate"] == 1


def test_graph_is_unranked_context_not_artificial_ranked_gain() -> None:
    """Finding another provision in graph context cannot improve the ranked Recall@5 metric."""
    base = retrieval_metrics(["BNS-303", "BNS-304"], ["BNS-303(2)"])
    graph = retrieval_metrics(["BNS-303", "BNS-304"], ["BNS-303(2)"], ["BNS-304"])
    assert base["recall_at_5"] == graph["recall_at_5"] == .5
    assert base["context_recall"] == .5 and graph["context_recall"] == 1
    assert base["hit_rate"] == 1  # Hit rate differs from multi-provision recall.


def test_rank_cutoffs_and_legacy_constitution_ids() -> None:
    """A relevant article at rank eleven is outside Hit@10 but still in truncated MRR."""
    ranked = [f"BNS-{i}" for i in range(10)] + ["article_21"]
    scores = retrieval_metrics(["CONST-21"], ranked)
    assert scores["recall_at_10"] == scores["hit_rate"] == 0
    assert scores["mrr"] == pytest.approx(1 / 11)


def test_empty_results_and_empty_gold() -> None:
    """Empty retrieval is an observed miss; an unlabeled question is never scored."""
    scores = retrieval_metrics(["BSA-115"], [])
    assert scores["mrr"] == scores["recall_at_1"] == scores["hit_rate"] == 0
    with pytest.raises(ValueError):
        retrieval_metrics([], [])


def test_gold_duplicates_collapse_to_roots() -> None:
    """Alternative subsections of one labeled provision do not inflate the recall denominator."""
    assert retrieval_metrics(["BNS-303", "BNS-303(2)"], ["BNS-303(1)"])["recall_at_1"] == 1


def test_bootstrap_per_act_and_overall_are_reproducible(tmp_path: Path) -> None:
    """Three outcomes have overall mean 2/3; missing groups remain unavailable, not zero."""
    rows = []
    for config in CONFIGURATIONS:
        for i, (act, hit) in enumerate((("BNS", True), ("BNSS", False), ("BNS", True))):
            rows.append({"id": str(i), "act": act, "configuration": config.name,
                         **retrieval_metrics(["BNS-1"], ["BNS-1"] if hit else [])})
    summaries = summarize(rows, 42, 500)
    assert summaries == summarize(rows, 42, 500)
    overall = next(row for row in summaries if row["configuration"] == "dense" and row["act"] == "overall")
    assert overall["n"] == 3 and overall["recall_at_5"] == pytest.approx(2 / 3)
    assert overall["recall_at_5_ci_low"] <= overall["recall_at_5"] <= overall["recall_at_5_ci_high"]
    bns = next(row for row in summaries if row["configuration"] == "dense" and row["act"] == "BNS")
    assert bns["n"] == 2 and bns["recall_at_5_ci_low"] == bns["recall_at_5_ci_high"] == 1
    metadata = {"commit": "fixture-only", "split": "dev", "questions_used": 3}
    report = render_results(tmp_path, rows, metadata, 42, 500)
    assert "fixture-only" in report and "Citation pass" in report
    csv_text = (tmp_path / "benchmark.csv").read_text()
    assert csv_text.startswith("# commit: fixture-only\n# config:")
    assert "recall_at_3_ci_low" in csv_text


def test_grounding_pass_does_not_reward_absent_citations() -> None:
    """Use the real checker; this metric deliberately does not assert legal correctness."""
    context = {"statutory_results": [{"chunk_id": "BNS-303"}]}
    assert grounding_pass("Section 303 BNS applies.", context) == 1
    assert grounding_pass("Section 999 BNS applies.", context) == 0
    assert grounding_pass("I cannot answer.", context) is None


def test_rare_words_count_provisions_not_overlapping_chunks() -> None:
    """Repeated chunks in the same provision cannot disguise a copied rare legal term."""
    sources = [provision(), provision().model_copy(update={"chunk_id": "BNS-1(2)"}), provision().model_copy(update={"chunk_id": "BNS-1(3)"})]
    rare = rare_vocabulary(sources, 1)
    assert "misappropriation" in rare
    with pytest.raises(ValueError, match="rare"):
        make_candidate("draft", sources[0], "What is misappropriation?", rare)
    accepted = make_candidate("draft", sources[0], "Someone took my bike. What can I do?", rare)
    assert accepted.source_chunk_id == "BNS-1" and accepted.rare_overlap == []


@pytest.mark.parametrize("text", ["What does section 1 say?", "What are my BNS rights?", "Explain Article 21."])
def test_questions_cannot_reveal_labels(text: str) -> None:
    """Explicit references in generated questions would unfairly simplify retrieval."""
    with pytest.raises(ValueError, match="reference"):
        make_candidate("draft", provision(), text, set())


def test_canonical_extra_labels_must_exist() -> None:
    """Reviewers may add support, but IDs must resolve to real snapshot chunks or roots."""
    sources = [provision(), provision().model_copy(update={"chunk_id": "BNS-1(2)"}), provision("BSA", 2)]
    catalog = {source.chunk_id: source for source in sources}
    assert canonical_labels(["BNS-1(2)", "BNS-1", "BSA-2"], catalog) == ["BNS-1", "BSA-2"]
    with pytest.raises(ValueError):
        canonical_labels(["BNS-999"], catalog)


def test_review_export_preserves_user_edits(tmp_path: Path) -> None:
    """Re-exporting new drafts cannot overwrite an existing acceptance, rejection or question."""
    source = provision()
    draft = make_candidate("draft", source, "Someone took my bike?", set())
    path = tmp_path / "review.csv"
    export_review(path, [draft], {source.chunk_id: source}, human_slots=2)
    rows = read_review(path)
    rows[0]["question"], rows[0]["decision"] = "Edited by reviewer?", "reject"
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    export_review(path, [draft], {source.chunk_id: source}, human_slots=2)
    assert read_review(path)[0]["question"] == "Edited by reviewer?"
    assert read_review(path)[0]["decision"] == "reject"
    assert sum(row["origin"] == "human" for row in read_review(path)) == 2


def test_review_requires_hand_authorship_and_protects_llm_origin() -> None:
    """Accepting an edited LLM draft does not convert it into a hand-written question."""
    source = provision()
    draft = make_candidate("draft", source, "Someone took my bike?", set())
    catalog = {source.chunk_id: source}
    generated = review_row("draft", "BNS", source.chunk_id, draft.question)
    generated["source_chunk_id"] = source.chunk_id
    with pytest.raises(ValueError, match="provenance"):
        accepted_questions([generated], [draft], catalog, target=1, minimum_human=1)
    human = review_row("human-1", "BNS", source.chunk_id, "My own scenario?")
    human["human_authored"] = ""
    with pytest.raises(ValueError, match="human_authored"):
        accepted_questions([human], [], catalog, target=1, minimum_human=1)
    human["human_authored"] = "yes"
    assert accepted_questions([human], [], catalog, target=1, minimum_human=1)[1] == {"human-1": "human"}


def test_pending_drafts_cannot_satisfy_final_target() -> None:
    """Nothing is approved merely because the generation process wrote a question."""
    source = provision()
    row = review_row("human-1", "BNS", source.chunk_id, "A scenario?")
    row["decision"] = "pending"
    with pytest.raises(ValueError, match="exactly"):
        accepted_questions([row], [], {source.chunk_id: source}, target=1, minimum_human=1)


def test_split_is_seeded_and_provision_disjoint() -> None:
    """Shared support connects questions into one split even if they have additional labels."""
    items = [question(act, number) for act in ACTS for number in range(1, 5)]
    shared = question("BNS", 5).model_copy(update={"gold_provisions": ["BNS-1", "BNS-5"]})
    items.append(shared)
    split = assign_splits(items)
    assert split == assign_splits(items)
    validate_dataset(split)
    by_id = {item.id: item.split for item in split}
    assert by_id[shared.id] == by_id[question("BNS", 1).id]
    leaked = [item.model_copy(update={"split": "test" if item.id == shared.id and by_id[item.id] == "dev" else item.split}) for item in split]
    if by_id[shared.id] == "dev":
        with pytest.raises(ValueError, match="both"):
            validate_dataset(leaked)


def test_unseparable_labels_cannot_create_false_holdout() -> None:
    """One supporting provision per act cannot be divided into independent dev/test groups."""
    with pytest.raises(ValueError, match="hold out"):
        assign_splits([question(act, 1) for act in ACTS])


def test_finalization_receipt_and_gold_schema(tmp_path: Path) -> None:
    """Synthetic test-only approvals exercise the full 100-item guard and immutable output."""
    sources = [provision(act, n) for act in ACTS for n in range(1, 26)]
    catalog = tmp_path / "sources.jsonl"
    write_jsonl(catalog, sources)
    candidates = tmp_path / "candidates.jsonl"
    write_jsonl(candidates, [])
    review = tmp_path / "review.csv"
    rows = [review_row(f"human-{i}", source.act, source.chunk_id, f"Hand-made unit-test scenario {i}?")
            for i, source in enumerate(sources)]
    with review.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    output = tmp_path / "gold_questions.jsonl"
    finalize(output, review, candidates, catalog)
    items = load_final_gold(output)
    assert len(items) == 100
    assert set(json.loads(output.read_text().splitlines()[0])) == {"id", "question", "act", "gold_provisions", "split"}
    assert sum(item.split == "test" for item in items) == 20
    with pytest.raises(ValueError, match="already finalized"):
        finalize(output, review, candidates, catalog)
    output.write_text(output.read_text().replace("scenario 0?", "changed scenario?"))
    with pytest.raises(ValueError, match="changed"):
        load_final_gold(output)


def test_test_split_requires_frozen_dev_plan(tmp_path: Path) -> None:
    """A held-out run is gated and cannot switch protocols after exposure."""
    gold, plan = tmp_path / "gold.jsonl", tmp_path / "plan.json"
    protocol = {"candidates": 50}
    with pytest.raises(ValueError, match="requires"):
        gate_test(gold, "test", False, None, protocol)
    plan.write_text(json.dumps({"protocol": protocol, "dev_completed": True}))
    gate_test(gold, "test", True, plan, protocol)
    altered = {"candidates": 100}
    with pytest.raises(ValueError, match="differs"):
        gate_test(gold, "test", True, plan, altered)
    plan.write_text(json.dumps({"protocol": altered, "dev_completed": True}))
    with pytest.raises(ValueError, match="exposed"):
        gate_test(gold, "test", True, plan, altered)


def test_missing_reviews_never_initialize_live_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unavailable gold set writes a header-only not-run artifact, not fake zero scores."""
    loader = Mock(side_effect=AssertionError("must not load"))
    monkeypatch.setattr("eval.run_benchmark.live_retriever", loader)
    monkeypatch.setattr("sys.argv", ["benchmark", "--gold", str(tmp_path / "missing"), "--output-dir", str(tmp_path)])
    with pytest.raises(SystemExit):
        main()
    loader.assert_not_called()
    assert "not run" in (tmp_path / "benchmark.md").read_text()
    data = [line for line in (tmp_path / "benchmark.csv").read_text().splitlines() if not line.startswith("#")]
    assert len(data) == 1


@pytest.mark.parametrize("skip_source", [False, True])
def test_draft_generation_retries_or_records_rejections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, skip_source: bool,
) -> None:
    """Run real sampling, prompt checks and persistence with only the Gemini boundary mocked."""
    sources = [provision(act) for act in ACTS]
    catalog, output = tmp_path / "sources.jsonl", tmp_path / "candidates.jsonl"
    write_jsonl(catalog, sources)
    failures = 0
    prompts = []

    def draft(prompt: str) -> Draft:
        """Reject a fixture source initially so feedback and skip paths actually execute."""
        nonlocal failures
        prompts.append(prompt)
        source, _ = json.JSONDecoder().raw_decode(prompt.split("SOURCE: ", 1)[1])
        supported = True
        if source["act"] == "BNS" and failures < (3 if skip_source else 1):
            failures += 1
            supported = False
        return Draft(question=f"Someone took my bike in situation {len(prompts)}; what can I do?",
                     intent="punishment", expected_chunk_ids=[source["chunk_id"]], supported=supported, notes="Fixture")

    fake = Mock(side_effect=draft)
    monkeypatch.setattr("scripts.generate_candidates.GeminiDrafter", Mock(return_value=fake))
    monkeypatch.setattr("sys.argv", ["generate", "--catalog", str(catalog), "--output", str(output), "--per-act", "1"])
    generate_main()
    items = read_jsonl(output, Candidate)
    assert len(items) == (3 if skip_source else 4)
    assert "previous draft failed" in prompts[1]
    rejected = output.with_suffix(".rejections.jsonl")
    assert rejected.exists() is skip_source
    if skip_source:
        assert json.loads(rejected.read_text())["attempts"] == 3
    # A resume preserves existing drafts and appends only missing valid sources.
    previous = output.read_text()
    if not skip_source:
        generate_main()
        assert output.read_text() == previous


def test_cost_benchmark_keeps_new_test_split_held_out(tmp_path: Path) -> None:
    """A different experiment cannot silently consume held-out rows from the new gold schema."""
    from scripts.measure_cache import load_queries
    from eval.benchmark_data import file_hash

    items = assign_splits([question(act, n) for act in ACTS for n in range(1, 26)])
    path = tmp_path / "gold_questions.jsonl"
    write_jsonl(path, items)
    path.with_suffix(".manifest.json").write_text(json.dumps({
        "gold_sha256": file_hash(path), "origins": {item.id: "human" for item in items},
    }))
    queries = load_queries(path)
    assert len(queries) == 80
    assert {identifier for identifier, _ in queries}.isdisjoint({item.id for item in items if item.split == "test"})


def test_runner_dev_freeze_and_final_test_use_separate_questions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the real orchestration/metrics/cache path, mocking only services and model inference."""
    from LegalRag.query_analyser import LegalQueryAnalysis
    from eval.benchmark_data import file_hash
    from retrieval.cross_encoder import LegalReranker
    from retrieval.hybrid_retrieval import HybridRetriever

    items = assign_splits([question(act, n) for act in ACTS for n in range(1, 26)])
    gold = tmp_path / "gold_questions.jsonl"
    write_jsonl(gold, items)
    gold.with_suffix(".manifest.json").write_text(json.dumps({
        "gold_sha256": file_hash(gold), "origins": {item.id: "human" for item in items},
    }))
    analyser = Mock()
    analyser.analyze_query.return_value = LegalQueryAnalysis(
        query_type="criminal", intent="punishment", offence="theft", acts=["BNS"],
        legal_concepts=[], entities=[], search_queries=[],
    )
    monkeypatch.setattr("LegalRag.query_analyser.Analyser", Mock(return_value=analyser))
    monkeypatch.setattr("eval.run_benchmark.seed_everything", lambda seed: None)
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever.vector_search_filtered = Mock(return_value=[
        SimpleNamespace(payload={"chunk_id": "BNS-1", "text": "Unit-test source."}, score=.9),
    ])
    retriever.reranker = LegalReranker.__new__(LegalReranker)
    retriever.reranker.model = Mock()
    retriever.reranker.model.predict.side_effect = lambda pairs, **kwargs: [.9] * len(pairs)
    retriever.expand_graph = Mock(return_value={"BNS-1": {"references": [{"id": "BNSS-1"}]}})

    @contextmanager
    def live(*args: object, **kwargs: object) -> Iterator[HybridRetriever]:
        """Replace network/model construction while retaining every ranking helper."""
        yield retriever

    monkeypatch.setattr("eval.run_benchmark.live_retriever", live)
    plan, reports = tmp_path / "plan.json", tmp_path / "reports"
    command = ["benchmark", "--gold", str(gold), "--output-dir", str(reports),
               "--analysis-cache", str(tmp_path / "analysis"), "--request-interval", "0", "--bootstrap-samples", "20"]
    monkeypatch.setattr("sys.argv", [*command, "--freeze-plan", str(plan)])
    main()
    assert plan.exists()
    assert {call.args[0] for call in analyser.analyze_query.call_args_list} == {item.question for item in items if item.split == "dev"}
    analyser.analyze_query.reset_mock()
    monkeypatch.setattr("sys.argv", [*command, "--split", "test", "--frozen-plan", str(plan), "--final-evaluation"])
    main()
    assert {call.args[0] for call in analyser.analyze_query.call_args_list} == {item.question for item in items if item.split == "test"}
    assert (reports / "benchmark_dev.csv").exists() and (reports / "benchmark_test.csv").exists()
    assert "\"questions_used\": 20" in (reports / "benchmark.md").read_text()
    assert len((reports / "benchmark_test_details.jsonl").read_text().splitlines()) == 80
