"""Offline regression checks for quota handling, frozen analyses and interrupted evaluations."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from google.genai.errors import ClientError

from eval.checkpoint import RunCheckpoint, record_incomplete
from eval.run_answer_eval import evaluate_answers
from eval.run_retrieval_eval import CONFIGURATIONS, evaluate
from legora.performance import call_external, pace_gemini, safe_error, transient_failure
from tests.test_answer_eval import gold, result


def test_checkpoints_resume_completed_pairs_and_reject_corruption(tmp_path: Path) -> None:
    """A failed batch retains real observations without producing a summary or inventing results."""
    signature = {"gold": "hash", "corpus_revision": "one", "model": "test"}
    run = RunCheckpoint(tmp_path, signature)
    run.put("a:A", {"ranked_ids": ["BNS-303"]})
    resumed = RunCheckpoint(tmp_path, signature, resume=True)
    assert resumed.get("a:A") == {"ranked_ids": ["BNS-303"]}
    assert resumed.get("b:B") is None and resumed.hits == 1
    with pytest.raises(ValueError, match="No matching checkpoint"):
        RunCheckpoint(tmp_path, {**signature, "corpus_revision": "changed"}, resume=True)
    path = next(path for path in run.directory.glob("*.json") if path.name != "manifest.json")
    entry = json.loads(path.read_text())
    entry["result"]["ranked_ids"] = ["BNS-999"]
    path.write_text(json.dumps(entry))
    with pytest.raises(ValueError, match="Corrupt"):
        resumed.get("a:A")


def test_new_runs_do_not_mix_observations_with_an_older_attempt(tmp_path: Path) -> None:
    """Fresh execution has its own directory; explicit resume selects the latest matching run."""
    one = RunCheckpoint(tmp_path, {"corpus": "frozen"})
    one.put("answer", {"score": 1})
    two = RunCheckpoint(tmp_path, {"corpus": "frozen"})
    assert one.directory != two.directory
    assert RunCheckpoint(tmp_path, {"corpus": "frozen"}, resume=True).get("answer") is None
    assert one.directory.exists()


def test_incomplete_status_updates_stale_reason_but_preserves_completed_reports(tmp_path: Path) -> None:
    """Quota failures must not keep claiming that reviewed labels are absent."""
    path = tmp_path / "report.md"
    path.write_text("# Retrieval ablation — not run\n\nNo reviewed items.\n\n| Configuration | MRR |\n| A | Not evaluated |\n")
    record_incomplete(path, "Retrieval ablation", "Gemini HTTP 429; no complete batch scored.")
    assert "No reviewed items" not in path.read_text() and "HTTP 429" in path.read_text()
    assert "| A | Not evaluated |" in path.read_text()
    completed = "# Retrieval ablation\n\nMeasured complete results.\n"
    path.write_text(completed)
    record_incomplete(path, "Retrieval ablation", "Gemini HTTP 429")
    assert path.read_text() == completed


def test_retrieval_resume_reuses_outcomes_and_recomputes_complete_metrics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only successful question/configuration pairs are reused, including their actual ranked IDs."""
    outcome = {"ranked_ids": ["BNS-303"], "graph_ids": None, "candidate_count": 1,
               "query_count": 1, "exact_lookup_ids": []}
    runner = Mock(side_effect=[outcome, ClientError(429, {})])
    monkeypatch.setattr("eval.run_retrieval_eval.run_configuration", runner)
    items = [gold("a"), gold("b")]
    configurations = [CONFIGURATIONS["A"], CONFIGURATIONS["B"]]
    checkpoint = RunCheckpoint(tmp_path, {"same": "run"})
    with pytest.raises(ClientError):
        evaluate(items, configurations, Mock(), Mock(), 10, checkpoint)
    resumed = RunCheckpoint(tmp_path, {"same": "run"}, resume=True)
    runner = Mock(return_value=outcome)
    monkeypatch.setattr("eval.run_retrieval_eval.run_configuration", runner)
    rows, details = evaluate(items, configurations, Mock(), Mock(), 10, resumed)
    assert runner.call_count == 3 and resumed.hits == 1
    assert len(rows) == 8 and len(details) == 4
    assert all(row["recall_at_5"] == 1 for row in rows)


def test_answer_resume_does_not_regenerate_completed_answers(tmp_path: Path) -> None:
    """Citation precision is recomputed across saved/fresh complete details without losing an answer."""
    items = [gold("a"), gold("b")]
    checkpoint = RunCheckpoint(tmp_path, {"same": "answers"})
    pipeline = Mock()
    pipeline.search.side_effect = [result("Section 303 BNS."), ClientError(429, {})]
    with pytest.raises(ClientError):
        evaluate_answers(items, pipeline, checkpoint)
    pipeline = Mock()
    pipeline.search.return_value = result("Section 303 BNS and section 999 BNS.")
    resumed = RunCheckpoint(tmp_path, {"same": "answers"}, resume=True)
    summary, details = evaluate_answers(items, pipeline, resumed)
    pipeline.search.assert_called_once_with(items[1].question)
    assert len(details) == 2 and resumed.hits == 1
    assert summary["citation_precision"] == pytest.approx(2 / 3)


def test_evaluation_quota_errors_stop_without_repeated_attempts_or_secret_text() -> None:
    """Evaluation policy differs only for quota errors, and is restored after the context."""
    error = ClientError(429, {"error": {"message": "secret provider text"}})
    assert transient_failure(error)
    function = Mock(side_effect=error)
    with pace_gemini(0), pytest.raises(ClientError):
        call_external(function)
    assert function.call_count == 1
    assert transient_failure(error)
    assert "HTTP 429" in safe_error(error) and "secret" not in safe_error(error)


def test_pacing_is_shared_across_model_calls_and_context_is_restored(monkeypatch: pytest.MonkeyPatch) -> None:
    """Analysis/generation/judging share request-start spacing in an evaluation process."""
    import legora.performance as performance

    sleep = Mock()
    monkeypatch.setattr(performance, "sleep", sleep)
    monkeypatch.setattr(performance, "monotonic", Mock(side_effect=[100, 102, 105]))

    def function() -> str:
        """Represent the SDK call boundary without a network transport."""
        return "ok"

    function.__module__ = "google.genai.models"
    with pace_gemini(5):
        assert call_external(function) == "ok"
        assert call_external(function) == "ok"
    assert call_external(function) == "ok"
    sleep.assert_called_once_with(3)


def test_answer_runner_reuses_shared_disk_analysis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A previously cached retrieval analysis prevents another answer-run analysis request."""
    from types import SimpleNamespace
    from eval.run_retrieval_eval import AnalysisCache
    from eval.run_answer_eval import main
    from eval.storage import write_jsonl
    from tests.test_retrieval_eval import analysis

    path = tmp_path / "gold.jsonl"
    item = gold("a")
    write_jsonl(path, [item])
    directory = tmp_path / "analyses"
    AnalysisCache(directory, "model", 42, Mock(return_value=analysis())).get(item.question)
    pipeline = Mock()
    original = Mock(side_effect=AssertionError("Analysis must come from disk"))
    pipeline.retriever.hybrid.analyser.analyze_query = original

    def search(question: str) -> dict:
        """Exercise the actual adapter installed by the CLI while mocking generation."""
        assert pipeline.retriever.hybrid.analyser.analyze_query(question) == analysis()
        return result("Section 303 BNS.")

    pipeline.search.side_effect = search
    monkeypatch.setattr("eval.run_answer_eval.EvaluationSettings", lambda: SimpleNamespace(gemini_model="model"))
    monkeypatch.setattr("sys.argv", ["answer", "--gold", str(path), "--analysis-cache", str(directory),
                                     "--output-dir", str(tmp_path / "reports"), "--offline-analysis"])
    main(Mock(return_value=pipeline))
    original.assert_not_called()
    assert pipeline.retriever.hybrid.analyser.analyze_query is original
    pipeline.close.assert_called_once_with()
