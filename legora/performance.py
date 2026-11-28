"""Bounded query caches and retries for transient external read/generation failures."""

from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from threading import RLock
from time import monotonic, sleep
from collections.abc import Iterator
from typing import ParamSpec, TypeVar, cast

import httpx
from legora.usage import cache_disabled, record_cache
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential

P = ParamSpec("P")
T = TypeVar("T")


class GeminiPacer:
    """Space evaluation requests across analysis, generation and judging in one process."""

    def __init__(self, seconds: float) -> None:
        """Use request-start spacing; this does not increase provider quota."""
        self.seconds = seconds
        self.last: float | None = None
        self.lock = RLock()

    def wait(self) -> None:
        """Wait only the remaining interval since the preceding call started."""
        with self.lock:
            if self.last is not None:
                sleep(max(0, self.seconds - (monotonic() - self.last)))
            self.last = monotonic()


_gemini_pacer: ContextVar[GeminiPacer | None] = ContextVar("gemini_pacer", default=None)


@contextmanager
def pace_gemini(seconds: float) -> Iterator[None]:
    """Pace evaluation calls and fail fast on quota errors; restore caller policy afterwards."""
    if not 0 <= seconds <= 60:
        raise ValueError("Request interval must be between 0 and 60 seconds")
    token = _gemini_pacer.set(GeminiPacer(seconds))
    try:
        yield
    finally:
        _gemini_pacer.reset(token)


def safe_error(error: BaseException) -> str:
    """Describe upstream errors without reflecting provider text, prompts or secrets."""
    from google.genai.errors import APIError

    if isinstance(error, APIError):
        guidance = {400: "check model/schema/request size", 401: "check Gemini credentials",
                    403: "check Gemini permissions", 404: "check model availability",
                    429: "rate/quota limit; wait for availability or check project quota/billing"}
        return f"Gemini HTTP {error.code}: {guidance.get(error.code, 'upstream failure')}"
    return type(error).__name__


def normalize_query(query: str) -> str:
    """Collapse whitespace while retaining legally meaningful letter case and punctuation."""
    return " ".join(query.split())


class QueryCache:
    """An instance-local, thread-safe LRU; values cannot be mutated by callers."""

    def __init__(self, capacity: int = 512, name: str = "query", disabled: bool = False) -> None:
        """Bound retention of potentially sensitive query data to process memory."""
        self.capacity = capacity
        self.name = name
        self.disabled = disabled
        self.enabled = False
        self.values: OrderedDict[tuple, object] = OrderedDict()
        self.lock = RLock()

    def get(self, key: tuple, compute: Callable[[], T]) -> T:
        """Cache successful computations only; disabled mode preserves original behavior."""
        if not self.enabled or cache_disabled(self.name, self.disabled):
            record_cache(self.name, hit=False, bypass=True)
            return compute()
        with self.lock:
            record_cache(self.name, hit=key in self.values)
            if key not in self.values:
                value = compute()
                self.values[key] = deepcopy(value)
                if len(self.values) > self.capacity:
                    self.values.popitem(last=False)
            self.values.move_to_end(key)
            return cast(T, deepcopy(self.values[key]))

    def clear(self) -> None:
        """Remove values before a cold benchmark or a model/prompt change."""
        with self.lock:
            self.values.clear()


def transient_failure(error: BaseException) -> bool:
    """Retry connectivity, throttling and transient server failures, never auth/validation."""
    from google.genai.errors import APIError
    from neo4j.exceptions import ServiceUnavailable, SessionExpired, TransientError
    from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

    if isinstance(error, (TimeoutError, ConnectionError, httpx.TransportError, ServiceUnavailable, SessionExpired, TransientError)):
        return True
    if isinstance(error, APIError):
        if error.code == 429 and _gemini_pacer.get() is not None:
            return False
        return error.code in {408, 429, 500, 502, 503, 504}
    if isinstance(error, UnexpectedResponse):
        return error.status_code in {408, 429, 500, 502, 503, 504}
    if isinstance(error, ResponseHandlingException):
        return transient_failure(error.source)
    return False


def call_external(function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Use three bounded attempts with 0.25/0.5-second backoff; SDKs bound each call."""
    def invoke() -> T:
        """Apply the evaluation request budget before every Gemini attempt."""
        pacer = _gemini_pacer.get()
        if pacer is not None and getattr(function, "__module__", "").startswith("google.genai"):
            pacer.wait()
        return function(*args, **kwargs)

    return Retrying(
        stop=stop_after_attempt(3), wait=wait_exponential(multiplier=0.25, max=2),
        retry=retry_if_exception(transient_failure), reraise=True,
    )(invoke)
