"""Exercise real graph routing and citation checking with offline service boundaries."""

from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from LegalRag.rag_pipeline import RAGPipeline
from LLM.llm import LegalLLM
from legora.config import Settings
from retrieval.hybrid_retrieval import HybridRetriever
from retrieval.usage import LegalRetriever


@pytest.fixture
def graph_factory() -> Callable[..., RAGPipeline]:
    """Keep retrieval helpers and context assembly real; replace only service/model calls."""
    def create(answers: list[str], scores: list[int] | None = None, budget: int = 3) -> RAGPipeline:
        """Construct the public pipeline with its real startup-compiled graph enabled."""
        settings = Settings(
            _env_file=None, gemini_api_key="test", qdrant_url="http://qdrant.invalid",
            neo4j_uri="bolt://neo4j.invalid", neo4j_username="test", neo4j_password="test",
            kanoon_token="test", use_langgraph=True, top_k=10,
        )
        retriever = LegalRetriever.__new__(LegalRetriever)
        hybrid = HybridRetriever.__new__(HybridRetriever)
        retriever.hybrid = hybrid
        retriever.kanoon = Mock()
        retriever.kanoon.retrieve.return_value = []
        hybrid.use_bm25 = False
        hybrid.exact_id_lookup = False
        hybrid.analyser = Mock()
        hybrid.analyser.analyze_query.return_value = SimpleNamespace(
            offence="theft", acts=["BNS"], legal_concepts=[],
        )
        point = SimpleNamespace(payload={"chunk_id": "BNS-303", "document": "bns", "text": "Theft."}, score=0.9)
        hybrid.search_queries = Mock(return_value=[point, point])
        hybrid.reranker = Mock()
        hybrid.reranker.rerank.return_value = [point]
        hybrid.expand_graph = Mock(return_value={})
        with patch("LegalRag.rag_pipeline.get_settings", return_value=settings), patch(
            "LegalRag.rag_pipeline.setup_logging"
        ), patch("LegalRag.rag_pipeline.LegalRetriever", return_value=retriever), patch(
            "LegalRag.rag_pipeline.LegalLLM", autospec=True
        ), patch("LegalRag.rag_pipeline.LegalLLMEvaluator", autospec=True):
            pipeline = RAGPipeline(max_attempts=budget)
        pipeline.llm.generate.side_effect = answers
        pipeline.evaluator.evaluate.side_effect = [
            {"overall_score": score, "failure_stage": "GENERATION"} for score in (scores or [95] * len(answers))
        ]
        return pipeline

    return create


def test_graph_first_try_success(graph_factory: Callable[..., RAGPipeline]) -> None:
    """A grounded passing draft traverses each required node exactly once."""
    pipeline = graph_factory(["Section 303 BNS applies."])
    result = pipeline.search("theft", top_k=12)
    assert (result["status"], result["attempts"], result["unverified_citations"]) == ("PASS", 1, False)
    assert result["citation_check"]["citation_precision"] == 1
    assert set(result["node_timings_ms"]) == {"analyze_query", "retrieve", "rerank", "generate", "verify_citations"}
    assert all(value >= 0 for value in result["node_timings_ms"].values())
    assert result["latency_ms"]["generation"] > 0
    hybrid = pipeline.retriever.hybrid
    assert hybrid.search_queries.call_args.args[1:] == ("bns", 12)
    assert len(hybrid.reranker.rerank.call_args.kwargs["points"]) == 1
    assert hybrid.reranker.rerank.call_args.kwargs["analysis"].offence == "theft"
    hybrid.expand_graph.assert_called_once_with(["BNS-303"])
    assert "retry_feedback" not in pipeline.llm.generate.call_args.kwargs


def test_graph_retry_then_success(graph_factory: Callable[..., RAGPipeline]) -> None:
    """Unsupported citations route to generation with reasons and the same retained context."""
    pipeline = graph_factory(["Section 999 BNS applies.", "Section 303 BNS applies."])
    result = pipeline.search("theft")
    assert (result["status"], result["attempts"], result["unverified_citations"]) == ("PASS", 2, False)
    first, second = pipeline.llm.generate.call_args_list
    assert first.kwargs["query"] == second.kwargs["query"] == "theft"
    assert first.kwargs["context"] == second.kwargs["context"]
    assert "BNS-999" in second.kwargs["retry_feedback"][0]
    assert second.kwargs["temperature"] == pytest.approx(0.5)
    assert second.kwargs["max_tokens"] == 700
    pipeline.retriever.hybrid.analyser.analyze_query.assert_called_once_with("theft")
    assert pipeline.retriever.hybrid.search_queries.call_count == 1
    assert pipeline.retriever.hybrid.reranker.rerank.call_count == 1
    assert pipeline.retriever.hybrid.expand_graph.call_count == 1
    assert pipeline.retriever.kanoon.retrieve.call_count == 1
    assert pipeline.evaluator.evaluate.call_count == 2


@pytest.mark.parametrize("budget", [1, 3, 15])
def test_graph_exhaustion_respects_budget(graph_factory: Callable[..., RAGPipeline], budget: int) -> None:
    """Exhaustion, including beyond the default graph recursion limit, returns a flagged draft."""
    pipeline = graph_factory(["Section 999 BNS applies."] * budget, budget=budget)
    result = pipeline.search("theft")
    assert result["status"] == "FAIL"
    assert result["unverified_citations"] is True
    assert result["attempts"] == pipeline.attempt == pipeline.llm.generate.call_count == budget
    assert result["citation_check"]["unsupported_citations"] == ["BNS-999"]
    assert result["evaluation"]["overall_score"] == 0
    assert result["evaluation"]["llm_overall_score"] == 95
    assert all(call.kwargs.get("temperature", 0.7) >= 0 for call in pipeline.llm.generate.call_args_list)


def test_graph_exhaustion_returns_matching_best_answer(graph_factory: Callable[..., RAGPipeline]) -> None:
    """Best-score selection retains that draft's own citation report rather than the last one."""
    pipeline = graph_factory(["Section 303 BNS and Section 999 BNS.", "Section 888 BNS."], [100, 90], budget=2)
    result = pipeline.search("theft")
    assert result["answer"] == "Section 303 BNS and Section 999 BNS."
    assert result["evaluation"]["overall_score"] == 50
    assert result["citation_check"]["unsupported_citations"] == ["BNS-999"]
    assert result["unverified_citations"] is True


def test_graph_honors_context_options(graph_factory: Callable[..., RAGPipeline]) -> None:
    """Disabled graph and judgments never call those external services."""
    pipeline = graph_factory(["Section 303 BNS."])
    result = pipeline.search("theft", include_graph=False, include_judgments=False)
    pipeline.retriever.hybrid.expand_graph.assert_not_called()
    pipeline.retriever.kanoon.retrieve.assert_not_called()
    assert result["retrieval"]["graph_context"] == {}
    assert result["latency_ms"]["graph"] == 0


def test_graph_preserves_lexical_fusion_and_exact_priority(graph_factory: Callable[..., RAGPipeline]) -> None:
    """Enabled hybrid fusion feeds reranking and protects exact hits from reranker truncation."""
    pipeline = graph_factory(["Section 303 BNS."])
    hybrid = pipeline.retriever.hybrid
    exact = SimpleNamespace(payload={"chunk_id": "BNS-303", "document": "bns", "text": "Theft."}, score=1)
    other = SimpleNamespace(payload={"chunk_id": "BNS-304", "document": "bns", "text": "Other."}, score=0.9)
    hybrid.use_bm25 = hybrid.exact_id_lookup = True
    hybrid.fuse_candidates = Mock(return_value=([other, exact], [exact]))
    hybrid.reranker.rerank.return_value = [other]
    result = pipeline.search("section 303 BNS")
    assert result["retrieval"]["statutory_results"][0] is exact
    assert hybrid.fuse_candidates.call_args.args[-2:] == (True, True)
    assert hybrid.reranker.rerank.call_args.kwargs["points"] == [other, exact]


def test_graph_does_not_invent_missing_citation_policy(graph_factory: Callable[..., RAGPipeline]) -> None:
    """As in the legacy path, no citations is not itself an unsupported citation failure."""
    pipeline = graph_factory(["The provided corpus is insufficient."])
    result = pipeline.search("theft")
    assert result["attempts"] == 1 and result["unverified_citations"] is False
    assert result["citation_check"]["citation_precision"] is None


def test_graph_judge_only_failure_does_not_loop(graph_factory: Callable[..., RAGPipeline]) -> None:
    """The requested graph retries only citation failures, while preserving judge FAIL status."""
    result = graph_factory(["Section 303 BNS."], [20]).search("theft")
    assert (result["status"], result["attempts"], result["unverified_citations"]) == ("FAIL", 1, False)


def test_graph_state_is_fresh_per_query(graph_factory: Callable[..., RAGPipeline]) -> None:
    """Compiled graph reuse does not leak feedback, drafts or counters between questions."""
    pipeline = graph_factory(["Section 999 BNS.", "Section 303 BNS."], budget=1)
    pipeline.search("theft")
    result = pipeline.search("another theft")
    assert result["attempts"] == 1 and result["unverified_citations"] is False
    assert "retry_feedback" not in pipeline.llm.generate.call_args.kwargs
    assert result["query"] == "another theft"


def test_llm_receives_correction_instructions() -> None:
    """The real prompt builder includes reasons without altering supplied legal evidence."""
    llm = LegalLLM.__new__(LegalLLM)
    llm.model = "test"
    llm.client = Mock()
    llm.client.models.generate_content.return_value.text = "corrected"
    with patch("LLM.llm.call_external", side_effect=lambda fn, **kwargs: fn(**kwargs)):
        assert llm.generate("theft", "BNS-303", retry_feedback=["Unsupported citation: BNS-999"]) == "corrected"
    prompt = llm.client.models.generate_content.call_args.kwargs["contents"]
    assert "Legal Context:\nBNS-303" in prompt
    assert "Unsupported citation: BNS-999" in prompt
    assert "not legal evidence" in prompt


def test_use_langgraph_env_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The graph is opt-in and the environment setting parses booleans."""
    values = dict(gemini_api_key="test", qdrant_url="http://test", neo4j_uri="bolt://test",
                  neo4j_username="test", neo4j_password="test", kanoon_token="test")
    monkeypatch.delenv("USE_LANGGRAPH", raising=False)
    assert Settings(_env_file=None, **values).use_langgraph is False
    monkeypatch.setenv("USE_LANGGRAPH", "true")
    assert Settings(_env_file=None, **values).use_langgraph is True
