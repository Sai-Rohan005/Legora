"""Read-only corpus preflight executed inside the API container."""

import json
from legora.config import get_settings


def main() -> None:
    """Reject empty stores without exposing service credentials or loading extra models."""
    from math import ceil
    from qdrant_client import QdrantClient
    from db.neo4j_store import Neo4jStore

    settings = get_settings()
    vector = QdrantClient(url=settings.qdrant_url,
                         api_key=settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None,
                         timeout=ceil(settings.external_timeout_seconds), check_compatibility=False)
    try:
        points = vector.count("legal_rag", exact=True).count
        if points < 1:
            raise RuntimeError("Qdrant corpus is empty")
    finally:
        vector.close()
    graph = Neo4jStore()
    try:
        rows = graph.run_query("MATCH (n) RETURN count(n) AS count")
        if not rows or rows[0]["count"] < 1:
            raise RuntimeError("Neo4j corpus is empty")
    finally:
        graph.close()
    print(json.dumps({"qdrant_points": points, "neo4j_nodes": rows[0]["count"],
                      "configuration": {name: getattr(settings, name) for name in (
                          "stub_llm", "stub_llm_latency_ms", "gemini_model", "enable_query_cache", "disable_cache",
                          "top_k", "rerank_k", "max_attempts", "use_langgraph", "use_bm25",
                          "batch_graph_expansion", "vector_search_workers", "external_timeout_seconds",
                          "query_lock_timeout_seconds",
                      )}}))


if __name__ == "__main__":
    main()
