"""Measure identical queries with data caches bypassed, initially empty, then retained."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import random
import math
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from eval.storage import atomic_text
from legora.config import Settings, get_settings
from legora.performance import pace_gemini, safe_error
from legora.usage import UsageSummary, collect_usage

# EDIT THESE PRICES: USD per 1,000,000 tokens, Standard paid text API list prices.
# Source: https://ai.google.dev/gemini-api/docs/pricing#gemini-2.5-flash-lite
# Checked 2026-11-28. No price is assumed for other models. CLI overrides are available.
PRICE_PER_1M_TOKENS_USD = {
    "gemini-2.5-flash-lite": {"prompt": Decimal("0.10"), "completion": Decimal("0.40")},
}
MODES = ("off", "cold", "warm")


class CorpusUnavailable(RuntimeError):
    """Expose a fixed dependency name and exception class, never a connection URL."""

    def __init__(self, dependency: str, failure: Exception) -> None:
        """Retain only safe diagnosis for the local benchmark report."""
        self.reason = f"{dependency} preflight failed ({safe_error(failure)})"
        super().__init__(self.reason)


def load_queries(path: Path, query_file: Path | None = None) -> list[tuple[str, str]]:
    """Use reviewed gold questions; an explicit text file supplies fallback queries, one per line."""
    if path.exists():
        records = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        if records and "gold_provisions" in records[0]:
            from eval.benchmark_data import load_final_gold

            queries = [(item.id, item.question) for item in load_final_gold(path) if item.split == "dev"]
        else:
            queries = [(str(row.get("id", index)), row.get("question", row.get("query", "")))
                       for index, row in enumerate(records) if row.get("reviewed") is True]
    elif query_file is not None:
        queries = [(str(index), text.strip()) for index, text in enumerate(query_file.read_text().splitlines())
                   if text.strip()]
    else:
        raise ValueError("Gold file missing; pass --gold eval/gold.jsonl or --queries-file with your own questions")
    if not queries or any(not isinstance(question, str) or not question.strip() for _, question in queries):
        raise ValueError("No valid reviewed questions available")
    if len({identifier for identifier, _ in queries}) != len(queries):
        raise ValueError("Question IDs must be unique")
    return queries


def preflight(settings: Settings) -> None:
    """Check nonempty corpus stores before loading heavy models or spending Gemini tokens."""
    from neo4j import GraphDatabase
    from qdrant_client import QdrantClient

    vector = QdrantClient(
        url=settings.qdrant_url,
        api_key=settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None,
        timeout=max(1, math.ceil(settings.external_timeout_seconds)), check_compatibility=False,
    )
    try:
        if vector.count("legal_rag", exact=True).count == 0:
            raise ValueError("Qdrant corpus is empty")
    except Exception as failure:
        raise CorpusUnavailable("Qdrant", failure) from None
    finally:
        vector.close()
    with GraphDatabase.driver(
        settings.neo4j_uri, auth=(settings.neo4j_username, settings.neo4j_password.get_secret_value()),
        connection_timeout=settings.external_timeout_seconds,
        connection_acquisition_timeout=settings.external_timeout_seconds,
    ) as graph:
        from neo4j import Query

        with graph.session() as session:
            row = session.run(Query("MATCH (n) RETURN count(n) AS count", timeout=settings.external_timeout_seconds)).single()
            if row is None or row["count"] == 0:
                raise ValueError("Neo4j corpus is empty")


def run_experiment(
    pipeline: Any, queries: list[tuple[str, str]], log_path: Path, seed: int = 42,
) -> list[dict[str, Any]]:
    """Keep every non-cache option fixed, stop on error, and restore cache enablement afterwards."""
    caches = [pipeline.retriever.hybrid.analyser.query_cache, pipeline.retriever.hybrid.embedder.query_cache]
    previous = [cache.enabled for cache in caches]
    rows: list[dict[str, Any]] = []
    try:
        for cache in caches:
            cache.enabled = True
        for mode in MODES:
            if mode != "warm":
                for cache in caches:
                    cache.clear()
            random.seed(seed)
            for identifier, question in queries:
                error = None
                with collect_usage(log_path, "all" if mode == "off" else "") as usage:
                    try:
                        result = pipeline.search(question)
                    except Exception as failure:
                        usage.status = "error"
                        error = safe_error(failure)
                        result = {}
                rows.append({
                    "id": identifier, "mode": mode, "usage": usage.snapshot().model_dump(),
                    "attempts": result.get("attempts"), "pipeline_status": result.get("status"),
                    "citation_precision": result.get("citation_check", {}).get("citation_precision"),
                    "error": error,
                })
                if error:
                    return rows
        return rows
    finally:
        for cache, enabled in zip(caches, previous):
            cache.enabled = enabled
            cache.clear()


def estimated_cost(usage: UsageSummary, prices: dict[str, Decimal] | None) -> Decimal | None:
    """Estimate token list-price cost only; unknown completions cannot be charged as zero."""
    if prices is None or usage.unknown_completion_calls:
        return None
    prompt = usage.prompt_tokens.actual + usage.prompt_tokens.estimated
    completion = usage.completion_tokens.actual + usage.completion_tokens.estimated
    return (Decimal(prompt) * prices["prompt"] + Decimal(completion) * prices["completion"]) / Decimal(1_000_000)


def summarize(rows: list[dict[str, Any]], prices: dict[str, Decimal] | None) -> list[dict[str, Any]]:
    """Compare only successful question IDs present in all three configurations."""
    ids = [{row["id"] for row in rows if row["mode"] == mode and row["usage"]["status"] == "ok"}
           for mode in MODES]
    matched = set.intersection(*ids)
    summaries = []
    for mode in MODES:
        group = [UsageSummary.model_validate(row["usage"]) for row in rows
                 if row["mode"] == mode and row["id"] in matched]
        result: dict[str, Any] = {"mode": mode, "paired_queries": len(group)}
        values: dict[str, list[Any]] = {
            "avg_llm_calls": [usage.llm_calls for usage in group],
            "avg_prompt_tokens": [usage.prompt_tokens.actual + usage.prompt_tokens.estimated for usage in group],
            "avg_completion_tokens": [usage.completion_tokens.actual + usage.completion_tokens.estimated for usage in group],
            "avg_estimated_tokens": [usage.prompt_tokens.estimated + usage.completion_tokens.estimated for usage in group],
            "avg_embedding_calls": [usage.embedding_calls for usage in group],
            "avg_latency_ms": [usage.latency_ms for usage in group],
            "avg_estimated_cost_usd": [estimated_cost(usage, prices) for usage in group],
        }
        for key, numbers in values.items():
            result[key] = sum(numbers) / len(numbers) if numbers and all(value is not None for value in numbers) else None
        summaries.append(result)
    return summaries


def save_report(
    directory: Path, rows: list[dict[str, Any]], prices: dict[str, Decimal] | None,
    metadata: dict[str, Any], error: str | None = None,
) -> str:
    """Write raw measured summaries, CSV and Markdown; missing measurements remain blank/NA."""
    summaries = summarize(rows, prices)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(summaries[0]))
    writer.writeheader()
    writer.writerows(summaries)
    atomic_text(directory / "cache_measurements.csv", buffer.getvalue())
    atomic_text(directory / "cache_requests.jsonl", "".join(json.dumps(row) + "\n" for row in rows))
    atomic_text(directory / "cache_manifest.json", json.dumps({**metadata, "prices_usd_per_1m": prices,
                                                             "error": error}, indent=2, default=str) + "\n")
    table = ("| Mode | Paired queries | Avg LLM calls | Avg prompt tokens | Avg completion tokens | "
             "Avg estimated tokens | Avg embedding calls | Avg latency ms | Avg estimated cost USD |\n"
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|\n")
    for summary in summaries:
        table += "| " + " | ".join("NA" if value is None else str(value) for value in summary.values()) + " |\n"
    failures = [row["error"] for row in rows if row["error"]]
    report = "# Cache measurements\n\n" + table
    report += f"\nSelected queries: {metadata.get('selected_queries', 0)}. Completed paired queries: {summaries[0]['paired_queries']}.\n"
    if error or failures:
        report += "\nRun incomplete: " + (error or failures[0]) + ". NA means unmeasured, never zero savings.\n"
    report += (
        "\nOff bypasses both LRUs. Cold clears both once before the batch; entries can be reused within that batch. "
        "Warm repeats the batch without clearing. Model startup and corpus preflight are excluded. "
        "Only complete paired query IDs enter averages. Failed attempts are retained in cache_requests.jsonl. "
        "Stage times overlap and must not be summed. Fixed mode order, external/server caches, stochastic generation "
        "and different retry counts can affect latency/tokens; this is not proof of a quality-neutral speedup. "
        "No analysis/embedding results are mocked. Prices are editable paid text list-price assumptions, not an invoice; "
        "free tiers, provider cache discounts, tools, infrastructure and local embedding compute are excluded. "
        "Completion tokens include reported thinking tokens. Fallback tokens are explicitly estimated using an offline "
        "Unicode word/punctuation tokenizer, not Gemini's tokenizer; unknown failed completions leave cost undefined. "
        "Counts and means are written without display rounding. See cache_manifest.json for source, flags and prices.\n"
    )
    atomic_text(directory / "cache_measurements.md", report)
    return report


def main() -> None:
    """Run real queries only; preserve an explicit unavailable report if prerequisites fail."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", type=Path, default=Path("data/gold_questions.jsonl"))
    parser.add_argument("--queries-file", type=Path)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--request-interval", type=float, default=0)
    parser.add_argument("--prompt-price", type=Decimal, help="USD per 1M input tokens; requires --completion-price")
    parser.add_argument("--completion-price", type=Decimal, help="USD per 1M output tokens")
    parser.add_argument("--output-dir", type=Path, default=Path("docs/results"))
    args = parser.parse_args()
    if (args.limit is not None and args.limit < 1) or not 0 <= args.request_interval <= 60:
        parser.error("--limit must be positive and --request-interval between 0 and 60")
    if (args.prompt_price is None) != (args.completion_price is None):
        parser.error("Provide both token prices")
    if any(value is not None and (not value.is_finite() or value < 0)
           for value in (args.prompt_price, args.completion_price)):
        parser.error("Prices must be finite and nonnegative")
    pipeline = None
    rows: list[dict[str, Any]] = []
    metadata: dict[str, Any] = {"gold": str(args.gold), "seed": args.seed, "request_interval": args.request_interval,
                                "attempted_at": datetime.now(timezone.utc).isoformat()}
    prices = None
    error = None
    try:
        queries = load_queries(args.gold, args.queries_file)[:args.limit]
        source = args.gold if args.gold.exists() else args.queries_file
        metadata.update(selected_queries=len(queries), source_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
        settings = get_settings()
        prices = ({"prompt": args.prompt_price, "completion": args.completion_price} if args.prompt_price is not None
                  else PRICE_PER_1M_TOKENS_USD.get(settings.gemini_model))
        metadata.update(model=settings.gemini_model, use_langgraph=settings.use_langgraph,
                        top_k=settings.top_k, rerank_k=settings.rerank_k, max_attempts=settings.max_attempts,
                        use_bm25=settings.use_bm25, vector_search_workers=settings.vector_search_workers,
                        batch_graph_expansion=settings.batch_graph_expansion)
        preflight(settings)
        from LegalRag.rag_pipeline import RAGPipeline

        pipeline = RAGPipeline()
        with pace_gemini(args.request_interval):
            rows = run_experiment(pipeline, queries, settings.usage_log_path, args.seed)
    except Exception as failure:
        error = failure.reason if isinstance(failure, CorpusUnavailable) else safe_error(failure)
    finally:
        if pipeline is not None:
            try:
                pipeline.close()
            except Exception as failure:
                error = error or safe_error(failure)
    print(save_report(args.output_dir, rows, prices, metadata, error))
    if error or any(row["error"] for row in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
