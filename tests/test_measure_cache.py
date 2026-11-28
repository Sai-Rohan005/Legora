"""Test cache experiment calculations with real wrappers, never fabricated report files."""

import csv
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from legora.performance import QueryCache
from legora.usage import call_embedding, collect_usage, track_llm
from scripts.measure_cache import estimated_cost, load_queries, main, run_experiment, save_report, summarize


def test_experiment_measures_real_cache_work_boundaries(tmp_path: Path) -> None:
    """Only analysis/embedding are cached: generation still runs on the warm pass."""
    query_cache, embedding_cache = QueryCache(name="query"), QueryCache(name="embedding")
    sdk = track_llm(Mock(return_value=SimpleNamespace(text="answer", usage_metadata=SimpleNamespace(
        prompt_token_count=10, candidates_token_count=4, thoughts_token_count=0,
    ))))

    def search(question: str) -> dict:
        """Simulate service responses while using the actual metrics and LRU logic."""
        with collect_usage(reuse=True):
            query_cache.get((question,), lambda: sdk(contents=question))
            embedding_cache.get((question,), lambda: call_embedding(lambda: [1]))
            sdk(contents=question)
        return {"attempts": 1, "status": "PASS"}

    pipeline = SimpleNamespace(search=search, retriever=SimpleNamespace(hybrid=SimpleNamespace(
        analyser=SimpleNamespace(query_cache=query_cache), embedder=SimpleNamespace(query_cache=embedding_cache))))
    rows = run_experiment(pipeline, [("a", "first"), ("b", "second")], tmp_path / "usage.jsonl")
    summaries = summarize(rows, {"prompt": Decimal("1"), "completion": Decimal("2")})
    assert [row["avg_llm_calls"] for row in summaries] == [2, 2, 1]
    assert [row["avg_embedding_calls"] for row in summaries] == [1, 1, 0]
    assert [row["avg_prompt_tokens"] for row in summaries] == [20, 20, 10]
    assert [row["avg_completion_tokens"] for row in summaries] == [8, 8, 4]
    assert summaries[0]["avg_estimated_cost_usd"] == Decimal("0.000036")
    assert summaries[2]["avg_estimated_cost_usd"] == Decimal("0.000018")
    assert all(row["avg_latency_ms"] > 0 for row in summaries)
    assert not query_cache.enabled and not embedding_cache.enabled
    assert len((tmp_path / "usage.jsonl").read_text().splitlines()) == 6
    assert rows[4]["usage"]["caches"]["query"]["hits"] == 1


def test_empty_measurements_are_na_not_zero(tmp_path: Path) -> None:
    """Unavailable infrastructure must produce no invented latency, tokens or savings."""
    report = save_report(tmp_path, [], None, {"selected_queries": 3}, "ConnectionError")
    assert "NA" in report and "Run incomplete" in report
    rows = list(csv.DictReader((tmp_path / "cache_measurements.csv").open()))
    assert len(rows) == 3 and all(row["avg_latency_ms"] == "" for row in rows)
    assert (tmp_path / "cache_requests.jsonl").read_text() == ""


def test_only_complete_pairs_are_summarized() -> None:
    """A successful baseline alone is insufficient to claim cache savings."""
    with collect_usage() as usage:
        call_embedding(lambda: [1])
    rows = [{"id": "a", "mode": "off", "usage": usage.snapshot().model_dump(), "error": None}]
    assert all(row["paired_queries"] == 0 for row in summarize(rows, None))
    assert all(row["avg_embedding_calls"] is None for row in summarize(rows, None))


def test_unknown_completion_cost_is_undefined() -> None:
    """Timeouts may have consumed unseen provider output; a zero-cost claim would be misleading."""
    with collect_usage() as usage:
        with pytest.raises(TimeoutError):
            track_llm(Mock(side_effect=TimeoutError()))(contents="hello")
    assert estimated_cost(usage.snapshot(), {"prompt": Decimal("1"), "completion": Decimal("2")}) is None


def test_queries_require_review_or_explicit_fallback(tmp_path: Path) -> None:
    """Existing unreviewed drafts are excluded, and no synthetic fallback is silently inserted."""
    gold = tmp_path / "gold.jsonl"
    gold.write_text('\n'.join(json.dumps(row) for row in [
        {"id": "a", "question": "reviewed", "reviewed": True},
        {"id": "b", "question": "draft", "reviewed": False},
    ]))
    assert load_queries(gold) == [("a", "reviewed")]
    with pytest.raises(ValueError):
        load_queries(tmp_path / "missing")
    fallback = tmp_path / "questions.txt"
    fallback.write_text("My supplied question?\n\n")
    assert load_queries(tmp_path / "missing", fallback) == [("0", "My supplied question?")]


def test_duplicate_ids_rejected(tmp_path: Path) -> None:
    """Unique IDs are necessary for matched query averaging."""
    path = tmp_path / "gold.jsonl"
    path.write_text((json.dumps({"id": "a", "question": "q", "reviewed": True}) + "\n") * 2)
    with pytest.raises(ValueError, match="unique"):
        load_queries(path)


def test_preflight_failure_avoids_models_and_publishes_unavailable_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The live CLI cannot report fake zero-cost successes if corpus stores are unavailable."""
    gold = tmp_path / "gold.jsonl"
    gold.write_text(json.dumps({"id": "a", "question": "q", "reviewed": True}) + "\n")
    monkeypatch.setattr("scripts.measure_cache.get_settings", lambda: SimpleNamespace(
        gemini_model="unknown", use_langgraph=False, top_k=10, rerank_k=5, max_attempts=3,
        use_bm25=False, vector_search_workers=1, batch_graph_expansion=False,
    ))
    monkeypatch.setattr("scripts.measure_cache.preflight", Mock(side_effect=ConnectionError("private URI")))
    monkeypatch.setattr("sys.argv", ["measure", "--gold", str(gold), "--output-dir", str(tmp_path)])
    with pytest.raises(SystemExit) as failure:
        main()
    assert failure.value.code == 1
    assert "private URI" not in (tmp_path / "cache_measurements.md").read_text()
    assert "ConnectionError" in (tmp_path / "cache_measurements.md").read_text()
