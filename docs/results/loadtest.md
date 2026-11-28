# Local load-test results

**Local benchmark only. These are not production numbers.**

```json
{
  "run_id": "20261128T121409Z_300fe753",
  "local_benchmark_only": true,
  "machine": {
    "os": "macOS-26.6.1-arm64-arm-64bit-Mach-O",
    "architecture": "arm64",
    "logical_cpus": 8,
    "cpu": "Apple M2",
    "ram_bytes": 8589934592,
    "python": "3.13.2"
  },
  "host": "http://127.0.0.1:8000",
  "active_seconds": 120,
  "stub_latency_ms_per_call": 100,
  "worker_count": 1,
  "server_query_lock": true,
  "seed": 42,
  "think_seconds": [
    1.0,
    3.0
  ],
  "request_timeout_seconds": 60.0,
  "commit": "bac6270b1c016997a1cfd28bbbff717ba2a177a5",
  "dirty": true,
  "locust_version": "2.37.10",
  "client_packages": {
    "locust": "2.37.10",
    "gevent": "25.9.1",
    "greenlet": "3.5.6",
    "requests": "2.34.2",
    "pydantic-settings": "2.16.3"
  },
  "query_source": "synthetic_fallback_not_gold",
  "query_count": 4,
  "workload_sha256": "58ea6c9db0cef4cf23418ee4cef15c7fcd6b0e1dde668ae0047b0826deaaf8ac",
  "request_schema": {
    "query": "<sampled query>",
    "top_k": 30,
    "include_graph": true,
    "include_judgments": false
  },
  "host_disk": {
    "free_bytes": 482869248,
    "minimum_free_bytes": 10737418240
  },
  "blocked_reason": "INSUFFICIENT_DISK_SPACE",
  "restoration": "Docker Desktop force-stopped after graceful shutdown timed out; engine was initially stopped. No API or load phase started.",
  "earlier_attempt": {
    "reason": "API image build canceled after host no-space-left-on-device error",
    "load_traffic_sent": false
  }
}
```

| LLM mode | Users | Cache start | Requests | Requests/s | p50 ms | p95 ms | p99 ms | Error rate | Timeouts | Flags |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---|
| stubbed-llm | 1 | initially-cold | NA | NA | NA | NA | NA | NA | NA | INSUFFICIENT_DISK_SPACE |
| stubbed-llm | 1 | prewarmed | NA | NA | NA | NA | NA | NA | NA | INSUFFICIENT_DISK_SPACE |
| stubbed-llm | 5 | initially-cold | NA | NA | NA | NA | NA | NA | NA | INSUFFICIENT_DISK_SPACE |
| stubbed-llm | 5 | prewarmed | NA | NA | NA | NA | NA | NA | NA | INSUFFICIENT_DISK_SPACE |
| stubbed-llm | 10 | initially-cold | NA | NA | NA | NA | NA | NA | NA | INSUFFICIENT_DISK_SPACE |
| stubbed-llm | 10 | prewarmed | NA | NA | NA | NA | NA | NA | NA | INSUFFICIENT_DISK_SPACE |
| stubbed-llm | 25 | initially-cold | NA | NA | NA | NA | NA | NA | NA | INSUFFICIENT_DISK_SPACE |
| stubbed-llm | 25 | prewarmed | NA | NA | NA | NA | NA | NA | NA | INSUFFICIENT_DISK_SPACE |
| real-llm | 1 | initially-cold | NA | NA | NA | NA | NA | NA | NA | INSUFFICIENT_DISK_SPACE |

Cold means initially empty application LRUs; they fill during the run. Warm means a restarted API preloaded by one sequential pass of the same query population, outside Locust measurement. LRU capacity/eviction can prevent every entry remaining hot. Model startup, prewarm and health checks are excluded; OS/database caches are not flushed. Each phase uses a fresh API process, so timed-out queued work cannot carry into the next phase.

The API currently serializes queries behind a per-worker lock. One worker is used; concurrent users therefore measure queueing as well as retrieval/rerank/graph work. Requests include graph expansion and exclude Indian Kanoon. Stub mode replaces all Gemini calls with fixed-delay local fixtures. Its query analysis keeps the original query without act filtering, and its fake judge accepts the draft on the first attempt; it measures no answer quality. Real mode uses real analysis/generation/judging and can retry, so this is not a pure subtraction of provider latency.

Locust percentiles are histogram estimates over completed requests, including failed samples; timeouts are censored at the client deadline. Timeout counts identify client/busy errors; generic HTTP 502 failures may also conceal upstream timeouts. UNFINISHED flags show requests killed at shutdown, which are not assigned invented latency. The active headless duration is 120–180 seconds as recorded above; bounded request draining may add time. RPS includes think time and the actual Locust accounting window, not just successful answers. Seeded query/think streams aid repeatability, but concurrent network scheduling is not deterministic. CSV prefixes, exit codes, elapsed times and warmup counts remain in the manifest. NA means unmeasured, not zero.
