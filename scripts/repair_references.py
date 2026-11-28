"""Add missing parsed reference edges without re-embedding, deleting nodes or guessing targets."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from db.graph_builders.references import articles, reference_target, sections
from eval.storage import atomic_text
from legora.config import EvaluationSettings
from legora.performance import safe_error
from scripts.ingest import ParsedStatute, prepare_corpus


def reference_groups(corpus: list[ParsedStatute]) -> list[dict]:
    """Use actual parser references, preserving source text for a storage-consistency guard."""
    groups = []
    for statute in corpus:
        kind = "article" if statute.name == "constitution" else "section"
        prefix = "CONST" if kind == "article" else statute.name.upper()
        for provision in articles(statute.document) if kind == "article" else sections(statute.document):
            targets = {reference_target(ref, kind) for ref in getattr(provision, "references", [])}
            identifiers = sorted(f"{prefix}-{target}" for target in targets if target is not None)
            if identifiers:
                number = getattr(provision, kind + "_no")
                groups.append({"source_id": f"{prefix}-{number}", "source_text": provision.text,
                               "targets": identifiers})
    return groups


def repair_references(graph: Any, groups: list[dict], batch_size: int = 32) -> dict:
    """Merge existing-node edges only when the stored source text matches this corpus."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    before = graph.run_query("MATCH ()-[r]->() WHERE type(r) = 'REFERENCES' RETURN count(r) AS count")[0]["count"]
    matched_sources = matched_targets = 0
    for start in range(0, len(groups), batch_size):
        batch = groups[start:start + batch_size]
        counts = graph.run_query("""
        UNWIND $groups AS entry
        MATCH (source {id: entry.source_id})
        WHERE source.text = entry.source_text
        RETURN count(DISTINCT source) AS count
        """, {"groups": batch})
        matched_sources += counts[0]["count"]
        rows = graph.run_query("""
        UNWIND $groups AS entry
        MATCH (source {id: entry.source_id})
        WHERE source.text = entry.source_text
        UNWIND entry.targets AS target_id
        MATCH (target {id: target_id})
        MERGE (source)-[:REFERENCES]->(target)
        RETURN count(*) AS count
        """, {"groups": batch})
        matched_targets += rows[0]["count"]
    after = graph.run_query("MATCH ()-[r]->() WHERE type(r) = 'REFERENCES' RETURN count(r) AS count")[0]["count"]
    return {"source_groups": len(groups), "matched_sources": matched_sources,
            "requested_targets": sum(len(group["targets"]) for group in groups),
            "matched_targets": matched_targets, "references_before": before,
            "references_after": after, "references_added": after - before}


def main() -> None:
    """Repair only the graph after full source validation, with an auditable count report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/statutes"))
    parser.add_argument("--output", type=Path, default=Path("results/reference_repair.json"))
    args = parser.parse_args()
    graph = None
    try:
        groups = reference_groups(prepare_corpus(args.data_dir))
        from db.neo4j_store import Neo4jStore

        graph = Neo4jStore(settings=EvaluationSettings())
        result = repair_references(graph, groups)
        atomic_text(args.output, json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
    except Exception as error:
        parser.exit(1, f"Reference repair failed ({safe_error(error)}); no completed repair report was written.\n")
    finally:
        if graph is not None:
            graph.close()


if __name__ == "__main__":
    main()
