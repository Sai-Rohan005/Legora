"""Real metrics/cache wrappers with deterministic offline API response fixtures."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import tenacity

from legora.logging import log_stage
from legora.performance import QueryCache, call_external
from legora.usage import (
    call_embedding, collect_usage, current_usage, estimate_tokens, track_llm, tracked_lru_cache,
)


def response(prompt: int | None = 11, completion: int | None = 7, thoughts: int | None = 3) -> SimpleNamespace:
    """Represent SDK metadata including reported thinking and provider-cached tokens."""
    return SimpleNamespace(text="An answer.", usage_metadata=SimpleNamespace(
        prompt_token_count=prompt, candidates_token_count=completion,
        thoughts_token_count=thoughts, cached_content_token_count=2,
    ))


def test_provider_usage_and_local_encode_are_counted(tmp_path: Path) -> None:
    """SDK counts win over estimates, including thinking tokens, while no text is persisted."""
    llm = Mock(return_value=response())
    with collect_usage(tmp_path / "usage.jsonl") as usage:
        with log_stage("generation"):
            assert track_llm(llm)(model="test", contents="secret question") is llm.return_value
        assert call_embedding(lambda texts: [1], ["first", "second"]) == [1]
    saved = json.loads((tmp_path / "usage.jsonl").read_text())
    assert saved["prompt_tokens"] == {"actual": 11, "estimated": 0}
    assert saved["completion_tokens"] == {"actual": 10, "estimated": 0}
    assert saved["llm_calls"] == saved["embedding_calls"] == 1
    assert saved["thought_tokens"] == 3 and saved["provider_cached_tokens"] == 2
    assert saved["stage_latency_ms"]["generation"] > 0
    assert usage.snapshot().latency_ms >= saved["stage_latency_ms"]["generation"]
    assert "secret question" not in (tmp_path / "usage.jsonl").read_text()


def test_missing_usage_is_explicitly_tokenizer_estimated() -> None:
    """Fallback tokenization is deterministic and separated from actual provider counts."""
    with collect_usage() as usage:
        track_llm(lambda **kwargs: SimpleNamespace(text="A legal answer."))(contents="A question?", model="test")
    summary = usage.snapshot()
    assert summary.prompt_tokens.actual == summary.completion_tokens.actual == 0
    assert summary.prompt_tokens.estimated == estimate_tokens("A question?") == 3
    assert summary.completion_tokens.estimated == 4
    assert summary.estimated_tokenizer == "unicode-word-punctuation"


def test_partial_and_zero_metadata_remain_real() -> None:
    """A reported zero is real usage; only a missing field is estimated."""
    with collect_usage() as usage:
        track_llm(lambda **kwargs: response(prompt=0, completion=None, thoughts=0))(contents="hello")
    assert usage.snapshot().prompt_tokens.actual == 0
    assert usage.snapshot().prompt_tokens.estimated == 0
    assert usage.snapshot().completion_tokens.estimated == 3


def test_each_physical_retry_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Instrument inside existing backoff so retries are not hidden behind one logical call."""
    original = tenacity.Retrying
    monkeypatch.setattr("legora.performance.Retrying", lambda **kwargs: original(**kwargs, sleep=lambda _: None))
    sdk = Mock(side_effect=[TimeoutError(), response()])
    with collect_usage() as usage:
        call_external(track_llm(sdk), contents="hello", model="test")
    summary = usage.snapshot()
    assert summary.llm_calls == 2 and summary.llm_failures == 1
    assert summary.unknown_completion_calls == 1
    assert summary.prompt_tokens.actual == 11 and summary.prompt_tokens.estimated == 1


def test_wrapper_preserves_gemini_pacing_metadata() -> None:
    """The pacing helper still recognizes instrumented physical SDK methods."""
    def sdk(**kwargs: object) -> None:
        """Stand in for an SDK method with its provider module name."""
    sdk.__module__ = "google.genai.models"
    wrapped = track_llm(sdk)
    assert wrapped.__module__ == "google.genai.models"
    assert wrapped.__name__ == "sdk"


def test_failure_logs_one_line_and_restores_context(tmp_path: Path) -> None:
    """Errors remain errors, with no raw exception text in usage records."""
    target = tmp_path / "usage.jsonl"
    with pytest.raises(ValueError):
        with collect_usage(target):
            call_embedding(Mock(side_effect=ValueError("private source text")), "query")
    record = json.loads(target.read_text())
    assert record["status"] == "error" and record["embedding_failures"] == 1
    assert current_usage.get() is None
    assert "private source text" not in target.read_text()


@pytest.mark.parametrize("disabled,query_hits,embedding_hits", [("", 1, 1), ("all", 0, 0), ("query", 0, 1), ("embedding", 1, 0)])
def test_cache_policy_is_per_request(disabled: str, query_hits: int, embedding_hits: int) -> None:
    """Selective bypass changes only the named data cache, without shared flag mutation."""
    caches = [QueryCache(name=name) for name in ("query", "embedding")]
    for cache in caches:
        cache.enabled = True
    with collect_usage(disable_cache=disabled) as usage:
        for cache in caches:
            cache.get(("q",), lambda: 42)
            cache.get(("q",), lambda: 42)
    counts = usage.snapshot().caches
    assert counts["query"].hits == query_hits
    assert counts["embedding"].hits == embedding_hits
    assert counts["query"].misses == 2 - query_hits
    assert counts["embedding"].misses == 2 - embedding_hits
    assert all(cache.enabled for cache in caches)


def test_failed_compute_is_miss_and_not_cached() -> None:
    """Failed cache fills are counted without retaining an invalid value."""
    cache = QueryCache()
    cache.enabled = True
    with collect_usage() as usage:
        with pytest.raises(ValueError):
            cache.get(("q",), Mock(side_effect=ValueError()))
        cache.get(("q",), lambda: 42)
        cache.get(("q",), lambda: 42)
    assert usage.snapshot().caches["query"].model_dump() == {"hits": 1, "misses": 2, "bypasses": 0}


def test_nested_reuse_emits_one_request(tmp_path: Path) -> None:
    """The experiment can observe pipeline work without writing duplicate request records."""
    target = tmp_path / "usage.jsonl"
    with collect_usage(target) as outer:
        with collect_usage(target, identifier="request-123", reuse=True) as inner:
            assert inner is outer
            call_embedding(lambda: 1)
    assert len(target.read_text().splitlines()) == 1
    assert json.loads(target.read_text())["request_id"] == "request-123"


def test_concurrent_requests_are_isolated(tmp_path: Path) -> None:
    """Each request keeps its own counters while append locks protect shared JSONL output."""
    target = tmp_path / "usage.jsonl"
    def request(count: int) -> dict:
        """Record distinct work totals in concurrent request threads."""
        with collect_usage(target) as usage:
            for _ in range(count):
                call_embedding(lambda: 1)
        return usage.snapshot().model_dump()
    with ThreadPoolExecutor(max_workers=4) as executor:
        summaries = list(executor.map(request, range(1, 9)))
    assert [summary["embedding_calls"] for summary in summaries] == list(range(1, 9))
    records = [json.loads(line) for line in target.read_text().splitlines()]
    assert len(records) == len({row["request_id"] for row in records}) == 8


def test_copied_worker_context_contributes_to_parent() -> None:
    """Copied contexts share one locked accumulator instead of losing worker measurements."""
    with collect_usage() as usage, ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(copy_context().run, call_embedding, lambda: 1) for _ in range(20)]
        assert [future.result() for future in futures] == [1] * 20
    assert usage.snapshot().embedding_calls == 20


def test_settings_lru_is_observable_without_disabling_configuration() -> None:
    """Settings singleton hits/misses are attributed separately from the data LRUs."""
    compute = Mock(return_value=42)
    cached = tracked_lru_cache("settings")(compute)
    with collect_usage(disable_cache="all") as usage:
        assert cached() == cached() == 42
    assert compute.call_count == 1
    assert usage.snapshot().caches["settings"].hits == 1
    assert usage.snapshot().caches["settings"].misses == 1


def test_wrappers_work_outside_request_context() -> None:
    """Ingestion and command-line helpers remain usable without starting an HTTP request."""
    assert track_llm(lambda: 42)() == 42
    assert call_embedding(lambda: 43) == 43


def test_production_generation_boundary_is_instrumented() -> None:
    """The real prompt/generation method reaches the metrics wrapper around its SDK call."""
    from LLM.llm import LegalLLM

    llm = LegalLLM.__new__(LegalLLM)
    llm.model, llm.client = "test-model", Mock()
    llm.client.models.generate_content.return_value = response()
    with collect_usage() as usage:
        assert llm.generate("question", "context") == "An answer."
    assert usage.snapshot().llm_calls == 1
    assert usage.snapshot().prompt_tokens.actual == 11
    assert usage.snapshot().models == ["test-model"]


def test_evaluation_disk_cache_respects_query_disable(tmp_path: Path) -> None:
    """The evaluation-only disk/memory cache cannot silently defeat a query-cache bypass."""
    from LegalRag.query_analyser import LegalQueryAnalysis
    from eval.run_retrieval_eval import AnalysisCache

    analysis = LegalQueryAnalysis(query_type="criminal", intent="punishment", offence="theft",
                                 legal_concepts=[], entities=[], acts=["BNS"], search_queries=[])
    compute = Mock(return_value=analysis)
    cache = AnalysisCache(tmp_path / "cache", "model", 42, compute)
    with collect_usage(disable_cache="query") as usage:
        cache.get("theft")
        cache.get("theft")
    assert compute.call_count == 2 and not cache.directory.exists()
    assert usage.snapshot().caches["query_analysis_disk"].bypasses == 2
    cache.offline = True
    with collect_usage(disable_cache="all"), pytest.raises(ValueError, match="disabled"):
        cache.get("theft")
