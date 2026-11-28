"""Evaluate a human-finalized, held-out retrieval benchmark without oracle act filtering."""

from __future__ import annotations

import argparse
import csv
import io
import json
import subprocess
from collections import Counter
from contextlib import ExitStack
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from typing import Any

from filelock import FileLock

from eval.benchmark_data import file_hash, load_final_gold
from eval.checkpoint import RunCheckpoint, code_signature, digest, record_incomplete
from eval.models import ACTS
from eval.run_retrieval_eval import (
    AnalysisCache, Configuration, bootstrap_mean, live_retriever, run_configuration, seed_everything,
)
from eval.sample import provision_root
from eval.storage import atomic_text
from legora.config import EvaluationSettings
from legora.performance import pace_gemini, safe_error
from legora.usage import collect_usage

CONFIGURATIONS = [
    Configuration("dense"),
    Configuration("filtered_multi", act_filter=True, multi_query=True),
    Configuration("rerank", act_filter=True, multi_query=True, rerank=True),
    Configuration("graph", act_filter=True, multi_query=True, rerank=True, graph=True),
]
METRICS = ("recall_at_1", "recall_at_3", "recall_at_5", "recall_at_10", "mrr", "hit_rate",
           "context_recall", "citation_grounding_pass")


def retrieval_metrics(gold: list[str], ranked: list[str], graph_ids: list[str] | None = None) -> dict[str, float | None]:
    """Root-provision recall; duplicate result chunks consume ranks but cannot earn extra credit."""
    expected = {provision_root(value) or value for value in gold}
    if not expected:
        raise ValueError("Recall needs at least one verified gold provision")
    results = [provision_root(value) or value for value in ranked]
    metrics: dict[str, float | None] = {
        f"recall_at_{k}": len(expected & set(results[:k])) / len(expected) for k in (1, 3, 5, 10)
    }
    metrics["mrr"] = next((1 / rank for rank, value in enumerate(results, 1) if value in expected), 0.0)
    metrics["hit_rate"] = float(bool(expected & set(results[:10])))
    context = set(results[:10]) | {provision_root(value) or value for value in (graph_ids or [])}
    metrics["context_recall"] = len(expected & context) / len(expected)
    metrics["citation_grounding_pass"] = None
    return metrics


def grounding_pass(answer: str, context: dict[str, Any]) -> float | None:
    """Check cited-source presence; uncited answers are excluded and explicitly counted separately."""
    from LegalRag.citation_check import check_citations

    report = check_citations(answer, context)
    return float(not report.unsupported_citations) if report.total_citations else None


def answer_check(question: str, outcome: dict, configuration: Configuration, retriever: Any, llm: Any) -> float | None:
    """Optionally generate once from actual top-ten sources, with no extra LLM judge/retry loop."""
    from retrieval.usage import LegalRetriever

    identifiers = outcome["ranked_ids"][:10]
    found = {point.payload["chunk_id"]: point for point in retriever.vector_db.lookup_chunk_ids(identifiers)}
    if set(identifiers) - found.keys():
        raise ValueError("Retrieved source disappeared during the run")
    points = [found[identifier] for identifier in identifiers]
    graph = retriever.expand_graph(sorted(retriever.extract_ids(points))) if configuration.graph else {}
    assembler = LegalRetriever.__new__(LegalRetriever)
    context = {"statutory_results": points, "graph_context": graph, "judgments": []}
    text = assembler.build_context({"reranked_results": points, "graph_context": graph}, [])
    answer = llm.generate(query=question, context=text, temperature=0)
    return grounding_pass(answer, context)


def summarize(rows: list[dict], seed: int, samples: int) -> list[dict]:
    """Bootstrap question observations per configuration and primary act, retaining missing metrics."""
    summaries = []
    for config in CONFIGURATIONS:
        for act in ("overall", *ACTS):
            selected = sorted((row for row in rows if row["configuration"] == config.name
                               and (act == "overall" or row["act"] == act)), key=lambda row: row["id"])
            summary: dict[str, Any] = {"configuration": config.name, "act": act, "n": len(selected)}
            for metric in METRICS:
                values = [row[metric] for row in selected if row[metric] is not None]
                summary[metric + "_n"] = len(values)
                mean, low, high = bootstrap_mean(values, seed, samples) if values else (None, None, None)
                summary.update({metric: mean, metric + "_ci_low": low, metric + "_ci_high": high})
            summaries.append(summary)
    return summaries


def commit_metadata() -> dict[str, Any]:
    """Record the actual working tree state without staging or committing files."""
    root = Path(__file__).resolve().parents[1]
    def git(*args: str) -> str:
        """Read git metadata without a shell or interpolated command text."""
        return subprocess.check_output(["git", *args], cwd=root, text=True, stderr=subprocess.DEVNULL).strip()
    try:
        return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def gate_test(gold: Path, split: str, final: bool, frozen: Path | None, protocol: dict) -> None:
    """Lock the held-out split to a pre-frozen protocol before any model sees its questions."""
    if split != "test":
        return
    if not final or frozen is None or not frozen.exists():
        raise ValueError("Test requires --final-evaluation and --frozen-plan from a completed dev run")
    plan = json.loads(frozen.read_text())
    if plan.get("protocol") != protocol or plan.get("dev_completed") is not True:
        raise ValueError("Frozen dev protocol differs; do not tune on test data")
    marker = gold.with_suffix(".test_lock.json")
    with FileLock(str(marker) + ".lock", timeout=10):
        payload = {"protocol_sha256": digest(protocol)}
        if marker.exists() and json.loads(marker.read_text()) != payload:
            raise ValueError("Test questions were already exposed to another protocol")
        if not marker.exists():
            atomic_text(marker, json.dumps(payload) + "\n")


def render_results(directory: Path, rows: list[dict], metadata: dict, seed: int, samples: int) -> str:
    """Save actual values with confidence bounds; unavailable values remain NA/empty."""
    summaries = summarize(rows, seed, samples)
    config_header = json.dumps(metadata, sort_keys=True)
    buffer = io.StringIO(newline="")
    buffer.write(f"# commit: {metadata.get('commit')}\n# config: {config_header}\n")
    fields = ["configuration", "act", "n"] + [key for metric in METRICS
             for key in (metric, metric + "_n", metric + "_ci_low", metric + "_ci_high")]
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    writer.writerows(summaries)
    report = "# Retrieval benchmark\n\n```json\n" + json.dumps(metadata, indent=2) + "\n```\n\n"
    report += ("| Configuration | Act | n | Recall@1 | Recall@3 | Recall@5 | Recall@10 | MRR | Hit@10 | Context recall | Citation pass (cited n) |\n"
               "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|\n")
    for row in summaries:
        cells = [str(row[key]) for key in ("configuration", "act", "n")]
        for metric in METRICS:
            value = row[metric]
            cell = "NA" if value is None else f"{value:.6f} [{row[metric + '_ci_low']:.6f}, {row[metric + '_ci_high']:.6f}]"
            if metric == "citation_grounding_pass":
                cell += f" (n={row[metric + '_n']})"
            cells.append(cell)
        report += "| " + " | ".join(cells) + " |\n"
    report += (
        "\nValues are fractions with question-level percentile bootstrap 95% CIs. Overall is a question-weighted macro mean. "
        "Hit rate means at least one relevant provision in the first 10 chunks; recall is the fraction of all labeled provisions. "
        "Matching uses canonical section/article roots. Duplicate chunks consume ranks. MRR is truncated at the candidate budget. "
        "Graph expansion is unranked: graph and rerank have identical ranked metrics by construction; context recall uses "
        "the top 10 seeds plus actual graph node IDs. It is not Recall@5. Gold act labels never enter query analysis/filtering. "
        "CIs from small groups can be wide or degenerate and do not establish significance of an ablation delta. "
        "Citation checks measure cited-source presence, not claim entailment or legal correctness. No-citation answers are excluded "
        "from citation pass rates (their count remains visible through cited n versus n); no answer score is invented when --answers is off. "
        "Optional answer checks generate once, without judgments, a judge or pipeline retries. Partial runs are not aggregated.\n"
    )
    overall = {row["configuration"]: row for row in summaries if row["act"] == "overall" and row["n"]}
    report += "\nObserved overall changes from the preceding ablation (point estimates, not significance tests):\n"
    for previous, current in zip(CONFIGURATIONS, CONFIGURATIONS[1:]):
        if previous.name in overall and current.name in overall:
            changes = {metric: overall[current.name][metric] - overall[previous.name][metric]
                       for metric in ("recall_at_5", "mrr", "context_recall")}
            label = "no observed gain" if all(value <= 0 for value in changes.values()) else "mixed" if any(value < 0 for value in changes.values()) else "observed gain"
            report += f"\n- {previous.name} → {current.name}: {json.dumps(changes, sort_keys=True)}; {label}.\n"
    for suffix in ("", "_" + metadata["split"]):
        atomic_text(directory / f"benchmark{suffix}.md", report)
        atomic_text(directory / f"benchmark{suffix}.csv", buffer.getvalue())
    atomic_text(directory / f"benchmark_{metadata['split']}_details.jsonl", "".join(json.dumps(row) + "\n" for row in rows))
    return report


def main() -> None:
    """Default to dev; require an unchanged frozen experiment for a final test evaluation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", type=Path, default=Path("data/gold_questions.jsonl"))
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    parser.add_argument("--final-evaluation", action="store_true")
    parser.add_argument("--freeze-plan", type=Path)
    parser.add_argument("--frozen-plan", type=Path)
    parser.add_argument("--candidates", type=int, default=50)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--bootstrap-samples", type=int, default=2000)
    parser.add_argument("--collection", default="legal_rag")
    parser.add_argument("--corpus-revision", default="current", help="Change after any corpus/graph modification; freeze stores during evaluation")
    parser.add_argument("--embedder-model", default="BAAI/bge-large-en-v1.5")
    parser.add_argument("--reranker-model", default="BAAI/bge-reranker-large")
    parser.add_argument("--analysis-cache", type=Path, default=Path("results/benchmark_analysis_cache"))
    parser.add_argument("--offline-analysis", action="store_true")
    parser.add_argument("--request-interval", type=float, default=5)
    parser.add_argument("--answers", action="store_true", help="Extra Gemini generation per question/config; off by default")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--output-dir", type=Path, default=Path("docs/results"))
    args = parser.parse_args()
    if args.candidates < 10 or args.bootstrap_samples < 1 or not 0 <= args.seed < 2**32 or not 0 <= args.request_interval <= 60:
        parser.error("Require candidates >=10, positive bootstrap samples, a 32-bit seed and interval in [0,60]")
    if args.split == "test" and args.freeze_plan is not None:
        parser.error("Only dev can freeze a plan")
    git = commit_metadata()
    phase = "labels"
    requested = {name: getattr(args, name) for name in (
        "split", "candidates", "seed", "bootstrap_samples", "collection", "corpus_revision",
        "embedder_model", "reranker_model", "answers",
    )}
    requested["configurations"] = [asdict(config) for config in CONFIGURATIONS]
    try:
        questions = load_final_gold(args.gold)
        selected = [item for item in questions if item.split == args.split]
        settings = EvaluationSettings()
        phase = "protocol"
        protocol = {
            "gold_sha256": file_hash(args.gold), "configurations": [asdict(config) for config in CONFIGURATIONS],
            "candidates": args.candidates, "seed": args.seed, "bootstrap_samples": args.bootstrap_samples,
            "collection": args.collection, "corpus_revision": args.corpus_revision, "exact_search": True,
            "embedder": args.embedder_model, "reranker": args.reranker_model,
            "analysis_model": settings.gemini_model, "answers": args.answers,
            "packages": {name: version(name) for name in ("torch", "sentence-transformers", "qdrant-client", "google-genai", "numpy")},
            "code_sha256": code_signature(["eval/run_benchmark.py", "eval/run_retrieval_eval.py", "LegalRag/query_analyser.py",
                                            "retrieval/hybrid_retrieval.py", "retrieval/cross_encoder.py", "db/embedder.py",
                                            "db/vector_store.py", "db/neo4j_store.py", "LLM/llm.py", "LegalRag/citation_check.py"]),
        }
        gate_test(args.gold, args.split, args.final_evaluation, args.frozen_plan, protocol)
        if args.freeze_plan is not None and args.freeze_plan.exists():
            if json.loads(args.freeze_plan.read_text()).get("protocol") != protocol:
                raise ValueError("Frozen plan exists with different settings; choose a new plan version")
        seed_everything(args.seed)
        phase = "execution"
        with ExitStack() as resources:
            resources.enter_context(pace_gemini(args.request_interval))
            analyser = None

            def analyse(question: str) -> Any:
                """Lazily construct the query-only analyser, keeping gold labels out of its prompt."""
                nonlocal analyser
                if analyser is None:
                    from LegalRag.query_analyser import Analyser

                    analyser = Analyser(settings=settings)
                    resources.callback(analyser.client.close)
                return analyser.analyze_query(question, seed=args.seed)

            cache = AnalysisCache(args.analysis_cache / args.split, settings.gemini_model, args.seed, analyse, args.offline_analysis)
            retriever = resources.enter_context(live_retriever(
                CONFIGURATIONS, settings, args.collection, args.embedder_model, args.reranker_model,
            ))
            analysis_outputs = {item.id: cache.get(item.question).model_dump() for item in selected}
            checkpoint = RunCheckpoint(args.output_dir / "benchmark_checkpoints",
                                       {**protocol, "split": args.split, "analysis_outputs": analysis_outputs}, args.resume)
            llm = None
            if args.answers:
                from LLM.llm import LegalLLM

                llm = LegalLLM()
                resources.callback(llm.client.close)
            rows = []
            for item in selected:
                for config in CONFIGURATIONS:
                    key = item.id + ":" + config.name
                    row = checkpoint.get(key)
                    if row is None:
                        with collect_usage(settings.usage_log_path):
                            outcome = run_configuration(item.question, config, retriever, cache, args.candidates)
                            metrics = retrieval_metrics(item.gold_provisions, outcome["ranked_ids"], outcome["graph_ids"])
                            if llm is not None:
                                metrics["citation_grounding_pass"] = answer_check(item.question, outcome, config, retriever, llm)
                        row = {"id": item.id, "act": item.act, "configuration": config.name,
                               **metrics, "retrieved_ids": outcome["ranked_ids"], "graph_ids": outcome["graph_ids"],
                               "expected_ids": item.gold_provisions}
                        checkpoint.put(key, row)
                    rows.append(row)
                    print(f"Completed {item.id}: {config.name}", flush=True)
        metadata = {**git, "protocol": protocol, "split": args.split, "questions_used": len(selected),
                    "per_act": dict(Counter(item.act for item in selected)), "bootstrap_unit": "question", "confidence": 0.95}
        report = render_results(args.output_dir, rows, metadata, args.seed, args.bootstrap_samples)
        if args.freeze_plan is not None:
            atomic_text(args.freeze_plan, json.dumps({"protocol": protocol, "dev_completed": True, "dev_commit": git}, indent=2) + "\n")
        print(report)
    except Exception as error:
        reason = str(error) if type(error) is ValueError and phase in {"labels", "protocol"} else safe_error(error)
        record_incomplete(args.output_dir / "benchmark.md", "Retrieval benchmark",
                          f"Commit: {git['commit']}; dirty: {git['dirty']}. Split: {args.split}. "
                          f"Requested configuration: {json.dumps(requested, sort_keys=True)}. "
                          f"No complete comparison scored: {reason}. No numbers or confidence intervals invented.")
        csv_path = args.output_dir / "benchmark.csv"
        if not csv_path.exists():
            fields = ["configuration", "act", "n"] + [key for metric in METRICS
                      for key in (metric, metric + "_n", metric + "_ci_low", metric + "_ci_high")]
            atomic_text(csv_path, f"# commit: {git['commit']}\n# config: {json.dumps(requested, sort_keys=True)}\n"
                        + ",".join(fields) + "\n")
        print(f"Benchmark not completed: {reason}. No partial batch was scored.")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
