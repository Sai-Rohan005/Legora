"""Run via python -m locust -f loadtests/locustfile.py --headless --host ... ."""

# Locust patches sockets before importing the workload/client libraries.
from locust import HttpUser, events, task

import itertools
import json
import random
from typing import Any

from loadtests.workload import LoadSettings, failure_label, load_queries, query_payload

settings = LoadSettings()
queries, _ = load_queries(settings)
user_numbers = itertools.count()


@events.init.add_listener
def initialize(environment: Any, **kwargs: Any) -> None:
    """Track unfinished requests so a forced stop cannot hide censored latency samples."""
    environment.loadtest_counts = {"started": 0, "completed": 0, "cache_hits": 0, "cache_misses": 0}


class LegalQueryUser(HttpUser):
    """A sequential user with seeded random query selection and random think time."""

    def on_start(self) -> None:
        """Give each user an independent deterministic pseudo-random stream."""
        self.rng = random.Random(settings.seed + next(user_numbers))

    def wait_time(self) -> float:
        """Think between completed requests; throughput is a closed-loop user workload."""
        return self.rng.uniform(settings.think_min_seconds, settings.think_max_seconds)

    @task
    def query(self) -> None:
        """Record every request, including HTTP failures, invalid modes and client timeouts."""
        counts = self.environment.loadtest_counts
        counts["started"] += 1
        with self.client.post(
            "/query", json=query_payload(self.rng.choice(queries), settings.top_k),
            name="/query", timeout=settings.request_timeout_seconds, catch_response=True,
        ) as response:
            try:
                body = response.json()
            except ValueError:
                body = None
            failure = failure_label(response.status_code, getattr(response, "error", None), body)
            if failure is None and response.headers.get("X-Legora-LLM-Mode") != settings.expected_mode:
                failure = "llm_mode_mismatch"
            if failure is not None:
                response.failure(failure)
            elif isinstance(body, dict):
                for name, cache in (body.get("usage") or {}).get("caches", {}).items():
                    if name not in {"query", "embedding"}:
                        continue
                    counts["cache_hits"] += cache.get("hits", 0)
                    counts["cache_misses"] += cache.get("misses", 0)
            counts["completed"] += 1


@events.quitting.add_listener
def finish(environment: Any, **kwargs: Any) -> None:
    """Persist measured client-side counters; never infer tail latency for unfinished work."""
    counts = dict(environment.loadtest_counts)
    counts["unfinished"] = counts["started"] - counts["completed"]
    if settings.runtime_path is not None:
        settings.runtime_path.parent.mkdir(parents=True, exist_ok=True)
        settings.runtime_path.write_text(json.dumps(counts, indent=2) + "\n")
