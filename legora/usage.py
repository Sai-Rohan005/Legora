"""Request-local work counters; prompts, answers and credentials are never persisted."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache, wraps
from pathlib import Path
from threading import RLock
from time import perf_counter
from typing import Any, Literal, ParamSpec, TypeVar, cast
from uuid import uuid4

from filelock import FileLock, Timeout as FileLockTimeout
from pydantic import BaseModel, Field

P = ParamSpec("P")
T = TypeVar("T")
CachePolicy = Literal["", "all", "embedding", "query"]
logger = logging.getLogger(__name__)


class CacheCounts(BaseModel):
    """A bypass computes without consulting storage and is also counted as a miss."""

    hits: int = Field(default=0, ge=0)
    misses: int = Field(default=0, ge=0)
    bypasses: int = Field(default=0, ge=0)


class TokenCounts(BaseModel):
    """Keep provider-reported and tokenizer-estimated token counts separate."""

    actual: int = Field(default=0, ge=0)
    estimated: int = Field(default=0, ge=0)


class UsageSummary(BaseModel):
    """Safe API/log summary of work attempted during one pipeline request."""

    request_id: str
    status: Literal["ok", "error"]
    llm_calls: int
    stub_llm_calls: int = 0
    llm_failures: int
    prompt_tokens: TokenCounts
    completion_tokens: TokenCounts
    thought_tokens: int
    provider_cached_tokens: int
    unknown_completion_calls: int
    embedding_calls: int
    embedding_failures: int
    caches: dict[str, CacheCounts]
    stage_latency_ms: dict[str, float]
    latency_ms: float
    models: list[str]
    estimated_tokenizer: str | None


@dataclass
class RequestUsage:
    """Mutable accumulator shared only with workers in the same copied context."""

    request_id: str
    disable_cache: CachePolicy = ""
    started: float = field(default_factory=perf_counter)
    status: Literal["ok", "error"] = "ok"
    llm_calls: int = 0
    stub_llm_calls: int = 0
    llm_failures: int = 0
    embedding_calls: int = 0
    embedding_failures: int = 0
    unknown_completion_calls: int = 0
    thought_tokens: int = 0
    provider_cached_tokens: int = 0
    uses_estimates: bool = False
    prompt_tokens: TokenCounts = field(default_factory=TokenCounts)
    completion_tokens: TokenCounts = field(default_factory=TokenCounts)
    caches: dict[str, CacheCounts] = field(default_factory=dict)
    stages: dict[str, float] = field(default_factory=dict)
    models: set[str] = field(default_factory=set)
    lock: RLock = field(default_factory=RLock)
    elapsed_ms: float | None = None

    def snapshot(self) -> UsageSummary:
        """Copy counters atomically; durations remain unrounded measurements."""
        with self.lock:
            return UsageSummary(
                request_id=self.request_id, status=self.status,
                llm_calls=self.llm_calls, llm_failures=self.llm_failures,
                stub_llm_calls=self.stub_llm_calls,
                prompt_tokens=self.prompt_tokens.model_copy(),
                completion_tokens=self.completion_tokens.model_copy(),
                thought_tokens=self.thought_tokens, provider_cached_tokens=self.provider_cached_tokens,
                unknown_completion_calls=self.unknown_completion_calls,
                embedding_calls=self.embedding_calls, embedding_failures=self.embedding_failures,
                caches={name: value.model_copy() for name, value in self.caches.items()},
                stage_latency_ms=dict(self.stages),
                latency_ms=self.elapsed_ms if self.elapsed_ms is not None else (perf_counter() - self.started) * 1000,
                models=sorted(self.models),
                estimated_tokenizer="unicode-word-punctuation" if self.uses_estimates else None,
            )


current_usage: ContextVar[RequestUsage | None] = ContextVar("request_usage", default=None)


@contextmanager
def collect_usage(
    log_path: Path | None = None, disable_cache: CachePolicy = "",
    identifier: str | None = None, reuse: bool = False,
) -> Iterator[RequestUsage]:
    """Restore context on exit and append exactly one summary, including failed requests."""
    active = current_usage.get()
    if reuse and active is not None:
        if identifier is not None:
            active.request_id = identifier
        yield active
        return
    metrics = RequestUsage(identifier or uuid4().hex, disable_cache)
    token = current_usage.set(metrics)
    try:
        yield metrics
    except BaseException:
        metrics.status = "error"
        raise
    finally:
        metrics.elapsed_ms = (perf_counter() - metrics.started) * 1000
        current_usage.reset(token)
        if log_path is not None:
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                # Cooperating API processes must not interleave JSON lines.
                with FileLock(str(log_path) + ".lock", timeout=10):
                    with log_path.open("a", encoding="utf-8") as stream:
                        stream.write(metrics.snapshot().model_dump_json() + "\n")
            except (OSError, TimeoutError, FileLockTimeout):
                logger.error("Unable to persist request usage")


def cache_disabled(name: str, default: bool = False) -> bool:
    """Apply a request override without mutating a shared cache's enablement."""
    metrics = current_usage.get()
    return default if metrics is None else metrics.disable_cache in {"all", name}


def record_cache(name: str, hit: bool, bypass: bool = False) -> None:
    """Count cache outcomes in the requesting context, including failed computations."""
    metrics = current_usage.get()
    if metrics is not None:
        with metrics.lock:
            counts = metrics.caches.setdefault(name, CacheCounts())
            counts.hits += int(hit)
            counts.misses += int(not hit)
            counts.bypasses += int(bypass)


def record_stage(name: str, elapsed_ms: float) -> None:
    """Accumulate stage wall time; nested stages deliberately overlap."""
    metrics = current_usage.get()
    if metrics is not None:
        with metrics.lock:
            metrics.stages[name] = metrics.stages.get(name, 0.0) + elapsed_ms


def tracked_lru_cache(name: str) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Observe configuration singletons without disabling configuration consistency."""
    def decorate(function: Callable[P, T]) -> Callable[P, T]:
        """Preserve cache inspection/clearing used by tests and process initialization."""
        cached = lru_cache(maxsize=1)(function)
        lock = RLock()

        @wraps(function)
        def invoke(*args: P.args, **kwargs: P.kwargs) -> T:
            """Serialize the cache-info comparison so concurrent outcomes are attributable."""
            with lock:
                hits = cached.cache_info().hits
                result = cast(Callable[P, T], cached)(*args, **kwargs)
                record_cache(name, hit=cached.cache_info().hits > hits)
                return result

        setattr(invoke, "cache_clear", cached.cache_clear)
        setattr(invoke, "cache_info", cached.cache_info)
        return invoke

    return decorate


def estimate_tokens(text: str) -> int:
    """Use an offline Unicode word/punctuation tokenizer, not Gemini's exact tokenizer."""
    return len(re.findall(r"\w+|[^\w\s]", text, flags=re.UNICODE))


def _field(value: Any, name: str) -> Any:
    """Read SDK models or dictionary fixtures without serializing unrelated data."""
    try:
        return value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)
    except (AttributeError, ValueError):
        return None


def _count(value: Any) -> int | None:
    """Reject mocks, missing metadata and booleans while retaining real zero usage."""
    return value if type(value) is int and value >= 0 else None


def _text(value: Any) -> str:
    """Extract text from supported string/list/SDK content without logging it."""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return "\n".join(_text(part) for part in value)
    text = _field(value, "text")
    if isinstance(text, str):
        return text
    parts = _field(value, "parts")
    return _text(parts) if isinstance(parts, (list, tuple)) else ""


def track_llm(function: Callable[P, T]) -> Callable[P, T]:
    """Count each physical SDK attempt inside existing retries and preserve pacing metadata."""
    @wraps(function)
    def invoke(*args: P.args, **kwargs: P.kwargs) -> T:
        """Prefer API usage; mark fallback counts estimated and failures unobservable."""
        metrics = current_usage.get()
        if metrics is None:
            return function(*args, **kwargs)
        if getattr(getattr(function, "__self__", None), "_legora_stub", False) is True:
            with metrics.lock:
                metrics.stub_llm_calls += 1
            started = perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                record_stage("stub_llm_calls", (perf_counter() - started) * 1000)
        started = perf_counter()
        with metrics.lock:
            metrics.llm_calls += 1
            model = kwargs.get("model")
            if isinstance(model, str):
                metrics.models.add(model)
        response: Any = None
        failed = False
        try:
            response = function(*args, **kwargs)
            return response
        except BaseException:
            failed = True
            raise
        finally:
            metadata = _field(response, "usage_metadata")
            prompt = _count(_field(metadata, "prompt_token_count"))
            completion = _count(_field(metadata, "candidates_token_count"))
            thoughts = _count(_field(metadata, "thoughts_token_count")) or 0
            config = kwargs.get("config")
            prompt_text = _text(kwargs.get("contents")) + "\n" + _text(_field(config, "system_instruction"))
            output_text = _text(_field(response, "candidates")) or _text(response)
            # SDK candidate text is nested under content, unlike response.text.
            candidates = _field(response, "candidates")
            if isinstance(candidates, list):
                output_text = "\n".join(_text(_field(candidate, "content")) for candidate in candidates)
            with metrics.lock:
                metrics.llm_failures += int(failed)
                metrics.uses_estimates |= prompt is None or completion is None
                if prompt is None:
                    metrics.prompt_tokens.estimated += estimate_tokens(prompt_text)
                else:
                    metrics.prompt_tokens.actual += prompt
                if completion is None:
                    metrics.completion_tokens.estimated += estimate_tokens(output_text)
                    metrics.completion_tokens.actual += thoughts
                    metrics.unknown_completion_calls += int(failed or not output_text)
                else:
                    metrics.completion_tokens.actual += completion + thoughts
                metrics.thought_tokens += thoughts
                metrics.provider_cached_tokens += _count(_field(metadata, "cached_content_token_count")) or 0
            record_stage("llm_calls", (perf_counter() - started) * 1000)

    return invoke


def call_embedding(function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Count actual local model encode invocations, not cache lookups or input texts."""
    metrics = current_usage.get()
    if metrics is None:
        return function(*args, **kwargs)
    with metrics.lock:
        metrics.embedding_calls += 1
    started = perf_counter()
    try:
        return function(*args, **kwargs)
    except BaseException:
        with metrics.lock:
            metrics.embedding_failures += 1
        raise
    finally:
        record_stage("embedding_calls", (perf_counter() - started) * 1000)
