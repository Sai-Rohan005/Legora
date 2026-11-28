"""Opt-in citation-repair graph using the existing model and retrieval clients."""

from __future__ import annotations

from time import perf_counter
from typing import TYPE_CHECKING, Any, Literal, Protocol

from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from LegalRag.citation_check import check_citations
from LegalRag.query_analyser import LegalQueryAnalysis
from legora.logging import attempt_number, log_stage
from retrieval.lexical import prepend_exact

if TYPE_CHECKING:
    from LegalRag.rag_pipeline import RAGPipeline


class PipelineState(TypedDict, total=False):
    """Per-invocation data; retries replace drafts and accumulate node durations."""

    query: str
    query_analysis: LegalQueryAnalysis
    retrieved_chunks: list[Any]
    dense_chunks: list[Any]
    exact_chunks: list[Any]
    reranked_chunks: list[Any]
    draft_answer: str
    citation_check: dict[str, Any]
    attempt_count: int
    max_attempts: int
    node_timings_ms: dict[str, float]
    top_k: int
    include_graph: bool
    include_judgments: bool
    retrieval: dict[str, Any]
    evaluation: dict[str, Any]
    retry_feedback: list[str]
    best_result: dict[str, Any]
    best_score: float


class StateNode(Protocol):
    """Retain the state argument name required by LangGraph's node protocol."""

    def __call__(self, state: PipelineState) -> PipelineState:
        """Return a partial state update."""
        ...


class LangGraphPipeline:
    """Compile once, share startup clients, and keep each query's state isolated."""

    def __init__(self, pipeline: RAGPipeline) -> None:
        """Build the five-node graph without loading additional heavy models."""
        self.pipeline = pipeline
        builder: StateGraph[PipelineState, None, PipelineState, PipelineState] = StateGraph(PipelineState)
        nodes = {
            "analyze_query": self.analyze_query,
            "retrieve": self.retrieve,
            "rerank": self.rerank,
            "generate": self.generate,
            "verify_citations": self.verify_citations,
        }
        for name, node in nodes.items():
            builder.add_node(name, self._timed(name, node))
        builder.add_edge(START, "analyze_query")
        builder.add_edge("analyze_query", "retrieve")
        builder.add_edge("retrieve", "rerank")
        builder.add_edge("rerank", "generate")
        builder.add_edge("generate", "verify_citations")
        builder.add_conditional_edges(
            "verify_citations", self.route, {"retry": "generate", "finish": END},
        )
        self.graph = builder.compile()

    @staticmethod
    def _timed(
        name: str, node: StateNode,
    ) -> StateNode:
        """Accumulate wall time per node, including all generation/verification retries."""
        def invoke(state: PipelineState) -> PipelineState:
            """Measure a successful node and return a fresh timing map."""
            started = perf_counter()
            attempt_number.set(state["attempt_count"] + (1 if name == "generate" else 0))
            with log_stage(f"langgraph.{name}") as metrics:
                update = node(state)
                metrics.candidate_count = len(update.get("reranked_chunks", state.get("reranked_chunks", [])))
            timings = dict(state["node_timings_ms"])
            timings[name] = timings.get(name, 0.0) + (perf_counter() - started) * 1000
            update["node_timings_ms"] = timings
            return update

        return invoke

    def analyze_query(self, state: PipelineState) -> PipelineState:
        """Analyze the original question once, retaining the existing analysis cache."""
        with log_stage("query_analysis"):
            analysis = self.pipeline.retriever.hybrid.analyser.analyze_query(state["query"])
        return {"query_analysis": analysis}

    def retrieve(self, state: PipelineState) -> PipelineState:
        """Run the same filtered multi-query search and optional lexical fusion."""
        hybrid = self.pipeline.retriever.hybrid
        queries = hybrid.build_retrieval_queries(state["query_analysis"])
        document = hybrid.get_document_filter(state["query_analysis"])
        with log_stage("vector_search") as metrics:
            dense = hybrid.dedupe_points(hybrid.search_queries(queries, document, state["top_k"]))
            metrics.candidate_count = len(dense)
        points = dense
        exact: list[Any] = []
        if hybrid.use_bm25 or hybrid.exact_id_lookup:
            with log_stage("lexical_fusion") as metrics:
                points, exact = hybrid.fuse_candidates(
                    state["query"], dense, document, state["top_k"],
                    hybrid.use_bm25, hybrid.exact_id_lookup,
                )
                metrics.candidate_count = len(points)
        return {"retrieved_chunks": points, "dense_chunks": dense, "exact_chunks": exact}

    def rerank(self, state: PipelineState) -> PipelineState:
        """Rerank once and assemble the existing graph/judgment context representation."""
        retriever = self.pipeline.retriever
        hybrid = retriever.hybrid
        settings = self.pipeline.settings
        with log_stage("reranking") as metrics:
            points = hybrid.reranker.rerank(
                query=state["query"], points=state["retrieved_chunks"],
                top_k=settings.rerank_k, analysis=state["query_analysis"],
            )
            if state["exact_chunks"]:
                points = prepend_exact(points, state["exact_chunks"], settings.rerank_k)
            metrics.candidate_count = len(points)
        node_ids = hybrid.extract_ids(points)
        graph_context = {}
        if state["include_graph"]:
            with log_stage("graph_expansion") as metrics:
                graph_context = hybrid.expand_graph(node_ids)
                metrics.candidate_count = len(graph_context)
        judgments = []
        if state["include_judgments"]:
            with log_stage("judgments") as metrics:
                judgments = retriever.kanoon.retrieve(query=state["query"], top_k=settings.judgment_k)
                metrics.candidate_count = len(judgments)
        hybrid_result = {"reranked_results": points, "graph_context": graph_context}
        retrieval = {
            "query": state["query"], "statutory_results": points,
            "vector_results": state["dense_chunks"], "node_ids": node_ids,
            "graph_context": graph_context, "judgments": judgments,
            "final_context": retriever.build_context(hybrid_result, judgments),
        }
        return {"reranked_chunks": points, "retrieval": retrieval}

    def generate(self, state: PipelineState) -> PipelineState:
        """Own the attempt counter and pass citation failures as correction instructions."""
        attempt = state["attempt_count"] + 1
        kwargs: dict[str, Any] = {}
        if state["retry_feedback"]:
            kwargs["retry_feedback"] = state["retry_feedback"]
            # Preserve the legacy citation-retry temperature/output-budget adjustments.
            kwargs["temperature"] = max(0.0, 0.7 - 0.2 * (attempt - 1))
            kwargs["max_tokens"] = 500 + 200 * (attempt - 1)
        with log_stage("generation", len(state["reranked_chunks"])):
            answer = self.pipeline.llm.generate(
                query=state["query"], context=state["retrieval"]["final_context"], **kwargs,
            )
        return {"draft_answer": answer, "attempt_count": attempt}

    def verify_citations(self, state: PipelineState) -> PipelineState:
        """Apply the real grounding check and the legacy judge score/penalty rules."""
        retrieval = state["retrieval"]
        count = len(state["reranked_chunks"])
        with log_stage("citation_check", count):
            report = check_citations(state["draft_answer"], retrieval)
        with log_stage("evaluation", count):
            evaluation = dict(self.pipeline.evaluator.evaluate(
                question=state["query"], answer=state["draft_answer"],
                qdrant_context=retrieval["statutory_results"],
                neo4j_context=list(retrieval["graph_context"].values()),
                kanoon_context=retrieval["judgments"],
            ))
            evaluation["citation_precision"] = report.citation_precision
            evaluation["unsupported_citations"] = report.unsupported_citations
            if report.unsupported_citations:
                raw_score = evaluation.get("overall_score", 0)
                evaluation.update(
                    llm_overall_score=raw_score,
                    overall_score=min(raw_score * (report.citation_precision or 0.0),
                                      max(0, self.pipeline.settings.pass_threshold - 1)),
                    failure_stage="CITATION", recommended_action="RETRY",
                )
        update: PipelineState = {
            "citation_check": report.model_dump(), "evaluation": evaluation,
            "retry_feedback": [f"Unsupported citation: {identifier}. It is absent from the retrieved context."
                               for identifier in report.unsupported_citations],
        }
        score = evaluation.get("overall_score", 0)
        if score > state["best_score"]:
            update["best_score"] = score
            update["best_result"] = {
                "query": state["query"], "answer": state["draft_answer"],
                "retrieval": retrieval, "evaluation": evaluation,
                "citation_check": report.model_dump(),
            }
        return update

    @staticmethod
    def route(state: PipelineState) -> Literal["retry", "finish"]:
        """Only unsupported citations consume the remaining generation retry budget."""
        if state["citation_check"]["unsupported_citations"] and state["attempt_count"] < state["max_attempts"]:
            return "retry"
        return "finish"

    def run(self, query: str, top_k: int | None, include_graph: bool, include_judgments: bool) -> dict[str, Any]:
        """Return the first highest-scoring answer, including its own citation flags."""
        initial: PipelineState = {
            "query": query, "attempt_count": 0, "max_attempts": self.pipeline.max_attempts,
            "top_k": top_k if top_k is not None else self.pipeline.settings.top_k,
            "include_graph": include_graph, "include_judgments": include_judgments,
            "node_timings_ms": {}, "retry_feedback": [],
            "best_score": float("-inf"), "best_result": {},
        }
        state = self.graph.invoke(initial, {"recursion_limit": 2 * self.pipeline.max_attempts + 5})
        best = state["best_result"]
        self.pipeline.attempt = state["attempt_count"]
        return {
            **best, "status": self.pipeline.decide(best["evaluation"])["status"],
            "attempts": state["attempt_count"],
            "unverified_citations": bool(best["citation_check"]["unsupported_citations"]),
            "node_timings_ms": state["node_timings_ms"],
        }
