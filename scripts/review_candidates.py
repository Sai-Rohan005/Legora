"""Export an editable review CSV and finalize only explicit human approvals."""

from __future__ import annotations

import argparse
import csv
import io
import json
from collections import Counter
from pathlib import Path

from filelock import FileLock

from eval.benchmark_data import (
    BenchmarkQuestion, Candidate, assign_splits, canonical_labels, file_hash, validate_dataset,
)
from eval.models import Provision
from eval.storage import atomic_text, load_catalog, read_jsonl, write_jsonl

FIELDS = ("id", "origin", "decision", "human_authored", "question", "act", "gold_provisions",
          "source_chunk_id", "provision_reference", "source_text", "notes")


def read_review(path: Path) -> list[dict[str, str]]:
    """Load the editable CSV; malformed rows cannot quietly become accepted labels."""
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != list(FIELDS):
            raise ValueError("Review CSV columns changed")
        rows = list(reader)
    if any(None in row or any(value is None for value in row.values()) for row in rows):
        raise ValueError("Malformed CSV row")
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate review IDs")
    return rows


def export_review(path: Path, candidates: list[Candidate], catalog: dict[str, Provision], human_slots: int = 30) -> None:
    """Append new drafts/blank human rows while preserving every existing review edit."""
    rows = read_review(path) if path.exists() else []
    ids = {row["id"] for row in rows}
    for item in candidates:
        if item.id in ids:
            continue
        source = catalog[item.source_chunk_id]
        rows.append({**dict.fromkeys(FIELDS, ""), "id": item.id, "origin": "llm", "decision": "pending",
                     "question": item.question, "act": item.act, "gold_provisions": json.dumps([item.source_chunk_id]),
                     "source_chunk_id": item.source_chunk_id, "provision_reference": item.provision_reference,
                     "source_text": source.text})
        ids.add(item.id)
    for index in range(1, human_slots + 1):
        identifier = f"human-{index:03d}"
        if identifier not in ids:
            rows.append({**dict.fromkeys(FIELDS, ""), "id": identifier, "origin": "human", "decision": "pending"})
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=FIELDS)
    writer.writeheader()
    writer.writerows(rows)
    atomic_text(path, buffer.getvalue())


def accepted_questions(
    rows: list[dict[str, str]], candidates: list[Candidate], catalog: dict[str, Provision],
    target: int = 100, minimum_human: int = 30,
) -> tuple[list[BenchmarkQuestion], dict[str, str]]:
    """Treat acceptance and hand authorship as reviewer attestations, not model decisions."""
    drafts = {item.id: item for item in candidates}
    generated_questions = {" ".join(item.question.casefold().split()) for item in candidates}
    items = []
    origins = {}
    for row in rows:
        decision = row["decision"].strip().lower()
        if decision not in {"pending", "accept", "reject"}:
            raise ValueError("Decision must be pending, accept or reject")
        if decision != "accept":
            continue
        identifier, origin = row["id"], row["origin"]
        question = row["question"].strip()
        if identifier in drafts:
            if origin != "llm" or row["source_chunk_id"] != drafts[identifier].source_chunk_id:
                raise ValueError("Generated-question provenance cannot be changed to human")
        elif origin != "human" or not identifier.startswith("human-"):
            raise ValueError("Unknown generated question or invalid human ID")
        if origin == "human":
            if row["human_authored"].strip().lower() != "yes":
                raise ValueError("Hand-authored questions require explicit human_authored=yes")
            if " ".join(question.casefold().split()) in generated_questions:
                raise ValueError("An unchanged generated question cannot count as hand-authored")
        raw = json.loads(row["gold_provisions"])
        if not isinstance(raw, list) or any(not isinstance(value, str) for value in raw):
            raise ValueError("gold_provisions must be a JSON list of stored IDs")
        labels = canonical_labels(raw, catalog)
        item = BenchmarkQuestion(id=identifier, question=question, act=row["act"], gold_provisions=labels, split="dev")
        prefix = "CONST" if item.act == "Constitution" else item.act
        if not any(value.startswith(prefix + "-") for value in labels):
            raise ValueError("Primary act must have at least one supporting provision")
        items.append(item)
        origins[identifier] = origin
    if len(items) != target:
        raise ValueError(f"Need exactly {target} accepted questions; found {len(items)}")
    if sum(origin == "human" for origin in origins.values()) < minimum_human:
        raise ValueError(f"Need at least {minimum_human} explicitly hand-authored accepted questions")
    return items, origins


def finalize(
    output: Path, review: Path, candidates_path: Path, catalog_path: Path, seed: int = 42,
) -> None:
    """Freeze gold and its provenance receipt; never silently replace an existing test split."""
    catalog = load_catalog(catalog_path)
    candidates = read_jsonl(candidates_path, Candidate)
    items, origins = accepted_questions(read_review(review), candidates, catalog)
    items = assign_splits(sorted(items, key=lambda item: item.id), seed)
    validate_dataset(items)
    output.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(output) + ".lock", timeout=10):
        if output.exists() or output.with_suffix(".manifest.json").exists():
            raise ValueError("Gold already finalized; choose a new output/version instead of changing held-out data")
        write_jsonl(output, items)
        manifest = {"version": 1, "gold_sha256": file_hash(output), "review_sha256": file_hash(review),
                    "sources_sha256": file_hash(catalog_path), "candidates_sha256": file_hash(candidates_path),
                    "seed": seed, "test_fraction_target": 0.2, "origins": origins,
                    "act_counts": dict(Counter(item.act for item in items)),
                    "split_counts": dict(Counter(item.split for item in items)),
                    "human_authorship": "Explicit reviewer attestation, not independently verified"}
        atomic_text(output.with_suffix(".manifest.json"), json.dumps(manifest, indent=2) + "\n")


def main() -> None:
    """Offer CSV export, source lookup and a fail-closed finalization command."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("export", "show", "finalize"))
    parser.add_argument("--candidates", type=Path, default=Path("data/candidates.jsonl"))
    parser.add_argument("--catalog", type=Path, default=Path("data/candidates.sources.jsonl"))
    parser.add_argument("--review", type=Path, default=Path("data/candidate_review.csv"))
    parser.add_argument("--output", type=Path, default=Path("data/gold_questions.jsonl"))
    parser.add_argument("--id", help="Stored chunk ID to inspect with show")
    parser.add_argument("--human-slots", type=int, default=30)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if args.human_slots < 30:
        parser.error("At least 30 blank human slots are required")
    try:
        if args.command == "finalize":
            finalize(args.output, args.review, args.candidates, args.catalog, args.seed)
            print("Finalized 100 reviewed questions; at least 30 explicitly hand-authored. Test labels are held out.")
        elif args.command == "show":
            record = load_catalog(args.catalog).get(args.id or "")
            if record is None:
                raise ValueError("Unknown stored ID; use an exact source chunk ID")
            print(record.text)
        else:
            args.review.parent.mkdir(parents=True, exist_ok=True)
            with FileLock(str(args.review) + ".lock", timeout=10):
                export_review(args.review, read_jsonl(args.candidates, Candidate), load_catalog(args.catalog), args.human_slots)
            print(f"Review CSV: {args.review}. Set decision=accept/reject, edit question/labels, and write human rows yourself.")
    except (ValueError, OSError, KeyError) as error:
        message = str(error) if type(error) is ValueError else type(error).__name__
        parser.exit(1, f"Review incomplete: {message}\n")


if __name__ == "__main__":
    main()
