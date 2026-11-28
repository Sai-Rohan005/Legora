"""Validated, frozen load-test inputs without importing Locust's gevent runtime."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

FALLBACK_QUERIES = [
    "My bicycle was stolen. What punishment could the offender face?",
    "A relative was arrested. What is the procedure for seeking bail?",
    "Can electronic records be used as evidence in court?",
    "What constitutional rights protect a person's life and liberty?",
]


class LoadSettings(BaseSettings):
    """Read only prefixed load-client variables, never API credentials or the backend .env."""

    model_config = SettingsConfigDict(env_prefix="LEGORA_LOAD_", frozen=True, extra="ignore")
    gold_path: Path = Path("data/gold_questions.jsonl")
    queries_file: Path | None = None
    seed: int = Field(default=42, ge=0, lt=2**32)
    request_timeout_seconds: float = Field(default=60, gt=0, le=60, allow_inf_nan=False)
    think_min_seconds: float = Field(default=1, ge=0, allow_inf_nan=False)
    think_max_seconds: float = Field(default=3, ge=0, allow_inf_nan=False)
    top_k: int = Field(default=30, ge=1, le=100)
    expected_mode: Literal["stubbed-llm", "real-llm"] = "stubbed-llm"
    runtime_path: Path | None = None

    @model_validator(mode="after")
    def valid_think_time(self) -> LoadSettings:
        """Require an actual interval instead of silently swapping endpoints."""
        if self.think_max_seconds < self.think_min_seconds:
            raise ValueError("think_max_seconds must be at least think_min_seconds")
        return self


def load_queries(settings: LoadSettings) -> tuple[list[str], str]:
    """Use dev questions only, or a clearly identified synthetic fallback workload."""
    if settings.queries_file is not None:
        queries = json.loads(settings.queries_file.read_text())
        source = "frozen_workload"
    elif settings.gold_path.exists():
        rows = [json.loads(line) for line in settings.gold_path.read_text().splitlines() if line.strip()]
        # Never consume the held-out test questions for performance tuning.
        queries = [row["question"] for row in rows if row.get("split") == "dev"]
        source = "gold_dev"
    else:
        queries = list(FALLBACK_QUERIES)
        source = "synthetic_fallback_not_gold"
    if not isinstance(queries, list) or not queries or any(not isinstance(q, str) or not q.strip() or len(q) > 20000 for q in queries):
        raise ValueError("No valid dev workload; gold exists but is not usable, so no silent fallback")
    return queries, source


def workload_hash(queries: list[str]) -> str:
    """Fingerprint the exact request population and ordering, without publishing query text."""
    return hashlib.sha256(json.dumps(queries, ensure_ascii=False).encode()).hexdigest()


def query_payload(query: str, top_k: int) -> dict:
    """Exercise local vector/reranker/graph work and exclude the Indian Kanoon provider."""
    return {"query": query, "top_k": top_k, "include_graph": True, "include_judgments": False}


def failure_label(status: int, error: object, body: object) -> str | None:
    """Use bounded labels in Locust CSVs, not URLs, raw error text, prompts or responses."""
    if status == 0:
        import requests

        return "client_timeout" if isinstance(error, requests.exceptions.Timeout) else "connection_error"
    if status != 200:
        if status == 502 and isinstance(body, dict) and "busy" in str(body.get("detail", "")).lower():
            return "api_busy_timeout"
        return f"http_{status}"
    if not isinstance(body, dict) or not isinstance(body.get("answer"), str) or not body["answer"]:
        return "invalid_response"
    return None
