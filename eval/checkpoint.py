"""Integrity-checked per-item checkpoints; incomplete runs are never summary reports."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from uuid import uuid4

from eval.storage import atomic_text


def digest(value: object) -> str:
    """Hash canonical JSON inputs without serializing secrets or arbitrary objects."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def code_signature(paths: list[str]) -> str:
    """Invalidate resumed results when the selected engine/evaluation implementation changes."""
    root = Path(__file__).resolve().parents[1]
    return digest({path: hashlib.sha256((root / path).read_bytes()).hexdigest() for path in paths})


def record_incomplete(path: Path, title: str, reason: str) -> None:
    """Update a pending status report, preserving an earlier completed benchmark."""
    existing = path.read_text() if path.exists() else ""
    if existing and not existing.startswith(f"# {title} — not run"):
        return
    table = existing[existing.index("\n| Configuration"): ] if "\n| Configuration" in existing else ""
    atomic_text(path, f"# {title} — not run\n\n{reason}\n" + table)


class RunCheckpoint:
    """Keep separate run directories and explicitly resume only a matching fingerprint."""

    def __init__(self, directory: Path, signature: dict, resume: bool = False) -> None:
        """Bind gold, models, flags, code and caller-supplied corpus revision before work starts."""
        base = directory / digest(signature)
        pointer = base / "latest.json"
        if resume:
            if not pointer.exists():
                raise ValueError("No matching checkpoint; use the original flags/corpus revision or start a fresh run")
            identifier = json.loads(pointer.read_text())["run_id"]
            if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{32}", identifier):
                raise ValueError("Invalid checkpoint run ID")
            self.directory = base / identifier
            if json.loads((self.directory / "manifest.json").read_text()) != signature:
                raise ValueError("Checkpoint signature mismatch")
        else:
            identifier = uuid4().hex
            self.directory = base / identifier
            atomic_text(self.directory / "manifest.json", json.dumps(signature, sort_keys=True) + "\n")
            atomic_text(pointer, json.dumps({"run_id": identifier}) + "\n")
        self.resume = resume
        self.hits = 0

    def get(self, key: str) -> dict | None:
        """Return a completed observation only when its key and content hash are intact."""
        path = self.directory / (digest(key) + ".json")
        if not self.resume or not path.exists():
            return None
        record = json.loads(path.read_text())
        if record.get("key") != key or not isinstance(record.get("result"), dict) or record.get("sha256") != digest(record["result"]):
            raise ValueError("Corrupt evaluation checkpoint")
        self.hits += 1
        return record["result"]

    def put(self, key: str, result: dict) -> None:
        """Atomically save an actual successful observation before attempting the next item."""
        record = {"key": key, "result": result, "sha256": digest(result)}
        atomic_text(self.directory / (digest(key) + ".json"), json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
