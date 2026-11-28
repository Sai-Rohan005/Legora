"""Human-reviewed benchmark records and provision-disjoint dev/test assignment."""

from __future__ import annotations

import hashlib
import json
import random
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from eval.models import ACTS, Act, Provision
from eval.sample import provision_root
from eval.storage import read_jsonl


class Candidate(BaseModel):
    """An unverified LLM question with traceable source evidence, never a gold label."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str
    question: str = Field(min_length=1)
    act: Act
    source_chunk_id: str
    provision_reference: str
    rare_overlap: list[str] = Field(default_factory=list)


class BenchmarkQuestion(BaseModel):
    """Exactly the public gold schema; approval/origin evidence lives in its manifest."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    act: Act
    gold_provisions: list[str] = Field(min_length=1)
    split: Literal["dev", "test"]

    @model_validator(mode="after")
    def valid_provisions(self) -> BenchmarkQuestion:
        """Require canonical root IDs so subsection variants cannot earn duplicate credit."""
        if any(provision_root(value) != value for value in self.gold_provisions):
            raise ValueError("Gold provisions must be canonical section/article root IDs")
        if len(set(self.gold_provisions)) != len(self.gold_provisions):
            raise ValueError("Duplicate gold provision")
        return self


def file_hash(path: Path) -> str:
    """Bind reports and approvals to exact file bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def reference(identifier: str) -> str:
    """Format a stored ID as a human-readable reference without inventing legal text."""
    root = provision_root(identifier)
    if root is None:
        raise ValueError("Not a section/article ID")
    act, number = root.split("-", 1)
    return f"Article {number}, Constitution" if act == "CONST" else f"Section {number}, {act}"


def canonical_labels(labels: list[str], catalog: dict[str, Provision]) -> list[str]:
    """Accept existing chunk or root IDs; collapse them to distinct stored provision roots."""
    roots = {provision_root(value) for value in catalog}
    canonical = []
    for label in labels:
        root = provision_root(label)
        if root is None or (label not in catalog and label not in roots):
            raise ValueError("Supporting ID is not in the source snapshot")
        if root not in canonical:
            canonical.append(root)
    if not canonical:
        raise ValueError("An accepted question needs supporting provisions")
    return canonical


def assign_splits(items: list[BenchmarkQuestion], seed: int = 42, test_fraction: float = 0.2) -> list[BenchmarkQuestion]:
    """Keep connected gold-provision groups together, approximately stratified by primary act."""
    if not 0 < test_fraction < 1:
        raise ValueError("Test fraction must be between zero and one")
    parent = list(range(len(items)))

    def find(index: int) -> int:
        """Find a connected component with path compression."""
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    owners: dict[str, int] = {}
    for index, item in enumerate(items):
        for provision in item.gold_provisions:
            if provision in owners:
                parent[find(index)] = find(owners[provision])
            owners[provision] = index
    groups: dict[int, list[int]] = {}
    for index in range(len(items)):
        groups.setdefault(find(index), []).append(index)
    components = sorted(groups.values(), key=lambda indices: min(items[i].id for i in indices))
    random.Random(seed).shuffle(components)
    totals = Counter(item.act for item in items)
    if set(totals) != set(ACTS):
        raise ValueError("All four acts must be represented")
    counts: Counter[str] = Counter()
    selected: set[int] = set()

    def can_add(indices: list[int]) -> bool:
        """Leave at least one development question per act."""
        added = Counter(items[i].act for i in indices)
        return all(counts[act] + added[act] < totals[act] for act in totals)

    for act in ACTS:
        if counts[act]:
            continue
        choices = [indices for indices in components
                   if any(items[i].act == act for i in indices) and not selected.intersection(indices)
                   and can_add(indices)]
        group = min(choices, key=len) if choices else None
        if group is None:
            raise ValueError("Cannot hold out every act without shared provisions; add independent questions")
        selected.update(group)
        counts.update(items[i].act for i in group)
    for indices in components:
        if selected.intersection(indices) or not can_add(indices):
            continue
        added = Counter(items[i].act for i in indices)
        before = sum(abs(counts[act] - totals[act] * test_fraction) for act in totals)
        after = sum(abs(counts[act] + added[act] - totals[act] * test_fraction) for act in totals)
        if after < before:
            selected.update(indices)
            counts.update(added)
    return [item.model_copy(update={"split": "test" if index in selected else "dev"})
            for index, item in enumerate(items)]


def validate_dataset(items: list[BenchmarkQuestion]) -> None:
    """Reject duplicate questions/IDs and cross-split supporting-provision leakage."""
    if len({item.id for item in items}) != len(items):
        raise ValueError("Duplicate question IDs")
    if len({" ".join(item.question.casefold().split()) for item in items}) != len(items):
        raise ValueError("Duplicate questions")
    roots = {split: {value for item in items if item.split == split for value in item.gold_provisions}
             for split in ("dev", "test")}
    if roots["dev"] & roots["test"]:
        raise ValueError("A gold provision appears in both dev and test")
    for act in ACTS:
        if any(not any(item.act == act and item.split == split for item in items) for split in ("dev", "test")):
            raise ValueError("Every act needs development and held-out test questions")


def load_final_gold(path: Path) -> list[BenchmarkQuestion]:
    """Require a matching human-review finalization receipt before evaluation."""
    receipt = path.with_suffix(".manifest.json")
    if not path.exists() or not receipt.exists():
        raise ValueError("Finalize 100 accepted questions, including 30 hand-authored questions, first")
    manifest = json.loads(receipt.read_text())
    items = read_jsonl(path, BenchmarkQuestion)
    if manifest.get("gold_sha256") != file_hash(path):
        raise ValueError("Gold file changed after review; finalize the labels again")
    origins = manifest.get("origins", {})
    if len(items) != 100 or set(origins) != {item.id for item in items}:
        raise ValueError("Final benchmark requires exactly 100 reviewed questions with provenance")
    if set(origins.values()) - {"human", "llm"}:
        raise ValueError("Invalid question provenance")
    if sum(origin == "human" for origin in origins.values()) < 30:
        raise ValueError("At least 30 questions must be explicitly hand-authored")
    validate_dataset(items)
    return items
