"""Explicit local-load-test Gemini substitute; never provides a real legal answer."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from time import sleep
from types import SimpleNamespace
from typing import Any


class StubModels:
    """Replace every runtime Gemini operation while keeping the real retrieval path active."""

    _legora_stub = True

    def __init__(self, latency_ms: float) -> None:
        """Use a fixed sleep per generation attempt; no network or synthetic token accounting."""
        self.latency_ms = latency_ms

    def generate_content(self, *, model: str, contents: str, config: Any = None) -> SimpleNamespace:
        """Return deterministic benchmark fixtures, not inferred legal analysis or quality scores."""
        sleep(self.latency_ms / 1000)
        def setting(name: str) -> Any:
            """Read dictionary or SDK generation config."""
            return config.get(name) if isinstance(config, Mapping) else getattr(config, name, None)

        schema = setting("response_schema")
        if schema is not None:
            if getattr(schema, "__name__", None) != "LegalQueryAnalysis":
                raise ValueError("STUB_LLM supports runtime query analysis only")
            query = contents.rpartition("User Query:")[2].strip()
            parsed = schema(query_type="loadtest", intent="definition", offence=None,
                            legal_concepts=[query], entities=[], acts=[], search_queries=[query])
            return SimpleNamespace(parsed=parsed, text=parsed.model_dump_json())
        if setting("response_mime_type") == "application/json":
            return SimpleNamespace(text=json.dumps({
                "overall_score": 100, "failure_stage": None,
                "recommended_action": "RETURN_ANSWER", "benchmark_stub": True,
            }))
        if "Convert the user question into a concise legal search query" in contents:
            return SimpleNamespace(text=contents.rpartition("Question:")[2].strip())
        return SimpleNamespace(text="[STUB_LLM: LOCAL LOAD TEST ONLY] No legal answer was generated.")

    def get(self, *, model: str) -> dict[str, str]:
        """Health-check the local substitute without claiming Gemini reachability."""
        return {"mode": "stubbed-llm"}


class StubClient:
    """Minimal synchronous client interface used by the application's runtime calls."""

    def __init__(self, latency_ms: float) -> None:
        """Keep fixed-delay models per client, with no sockets to close."""
        self.models = StubModels(latency_ms)

    def close(self) -> None:
        """Match the real client's lifecycle without external resources."""


def create_client(settings: Any, factory: Callable[..., Any], **kwargs: Any) -> Any:
    """Keep real clients the default; evaluation-only settings do not enable the service stub."""
    if getattr(settings, "stub_llm", False):
        return StubClient(settings.stub_llm_latency_ms)
    return factory(**kwargs)
