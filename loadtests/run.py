"""Orchestrate nine local Compose/Locust phases with machine-readable run provenance."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from uuid import uuid4

from loadtests.report import render, scenario_metrics
from loadtests.workload import LoadSettings, load_queries, query_payload, workload_hash

ROOT = Path(__file__).resolve().parents[1]


def command(args: list[str], purpose: str, env: dict[str, str] | None = None, timeout: float = 120) -> str:
    """Run without shell interpolation; do not copy potentially credential-bearing stderr into reports."""
    try:
        result = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError(purpose) from None
    if result.returncode:
        raise RuntimeError(purpose)
    return result.stdout.strip()


def machine_specs() -> dict:
    """Record actual host facts; unavailable hardware fields remain null."""
    def sysctl(name: str) -> str | None:
        """Read a fixed hardware field on macOS without requiring optional libraries."""
        try:
            return command(["sysctl", "-n", name], "Hardware field unavailable", timeout=5)
        except RuntimeError:
            return None
    ram = None
    if platform.system() == "Darwin":
        raw = sysctl("hw.memsize")
        ram = int(raw) if raw and raw.isdigit() else None
    elif "SC_PHYS_PAGES" in os.sysconf_names:
        ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return {"os": platform.platform(), "architecture": platform.machine(), "logical_cpus": os.cpu_count(),
            "cpu": sysctl("machdep.cpu.brand_string") if platform.system() == "Darwin" else platform.processor(),
            "ram_bytes": ram, "python": platform.python_version()}


def scenarios(directory: Path) -> list[dict]:
    """Plan initially-cold/warm phases at each requested concurrency, plus one real phase."""
    rows = [{"mode": "stubbed-llm", "users": users, "cache": cache}
            for users in (1, 5, 10, 25) for cache in ("initially-cold", "prewarmed")]
    rows.append({"mode": "real-llm", "users": 1, "cache": "initially-cold"})
    for index, row in enumerate(rows):
        row.update(status="not_run", reason=None, exit_code=None,
                   csv_prefix=str(directory / f"{index + 1:02d}_{row['mode']}_{row['users']}_{row['cache']}"))
    return rows


def health(host: str, mode: str, deadline_seconds: float = 600) -> None:
    """Wait for model startup and verify both the actual mode and cache configuration."""
    deadline = time.monotonic() + deadline_seconds
    while time.monotonic() < deadline:
        try:
            with urlopen(host + "/health", timeout=5) as response:
                if response.headers.get("X-Legora-LLM-Mode") != mode:
                    raise RuntimeError("LLM_MODE_MISMATCH")
                if response.headers.get("X-Legora-Data-Caches") != "enabled":
                    raise RuntimeError("DATA_CACHES_NOT_ENABLED")
                return
        except (URLError, TimeoutError, OSError):
            time.sleep(1)
    raise RuntimeError("API_HEALTH_TIMEOUT")


def prewarm(host: str, queries: list[str], settings: LoadSettings) -> int:
    """Complete one serial query pass and verify the response mode before warm measurement."""
    completed = 0
    for query in queries:
        request = Request(host + "/query", data=json.dumps(query_payload(query, settings.top_k)).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=settings.request_timeout_seconds) as response:
            if response.headers.get("X-Legora-LLM-Mode") != "stubbed-llm":
                raise RuntimeError("PREWARM_MODE_MISMATCH")
            body = json.load(response)
            if not isinstance(body.get("answer"), str):
                raise RuntimeError("PREWARM_INVALID_RESPONSE")
        completed += 1
    return completed


def client_command(scenario: dict, host: str, duration: int, request_timeout: float) -> list[str]:
    """Use integer Locust timespans even when the HTTP deadline is a fractional float."""
    return [sys.executable, "-m", "locust", "-f", "loadtests/locustfile.py", "--headless",
            "--host", host, "--users", str(scenario["users"]), "--spawn-rate", str(scenario["users"]),
            "--run-time", str(duration), "--stop-timeout", str(math.ceil(request_timeout)),
            "--csv", scenario["csv_prefix"], "--csv-full-history", "--only-summary"]


def main() -> None:
    """Always publish all planned rows; unavailable infrastructure yields no fake measurements."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="http://127.0.0.1:8000")
    parser.add_argument("--duration", type=int, default=120, choices=range(120, 181))
    parser.add_argument("--stub-latency-ms", type=float, default=100)
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--min-free-gib", type=float, default=10,
                        help="Host free-space preflight before any Compose mutation (default 10 GiB)")
    parser.add_argument("--output-root", type=Path, default=Path("results/loadtests"))
    parser.add_argument("--report", type=Path, default=Path("docs/results/loadtest.md"))
    args = parser.parse_args()
    parsed = urlparse(args.host)
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or parsed.query or parsed.fragment:
        parser.error("Compose local benchmark host must be a loopback URL without credentials/query/fragment")
    if not 0 <= args.stub_latency_ms <= 30000:
        parser.error("Stub latency must be between zero and 30000 ms")
    if not math.isfinite(args.min_free_gib) or args.min_free_gib < 0:
        parser.error("--min-free-gib must be finite and nonnegative")
    args.host = args.host.rstrip("/")
    settings = LoadSettings()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    directory = (args.output_root / run_id).resolve()
    directory.mkdir(parents=True)
    manifest: dict = {"run_id": run_id, "local_benchmark_only": True, "machine": machine_specs(),
                      "host": args.host, "active_seconds": args.duration, "stub_latency_ms_per_call": args.stub_latency_ms,
                      "worker_count": 1, "server_query_lock": True, "seed": settings.seed,
                      "think_seconds": [settings.think_min_seconds, settings.think_max_seconds],
                      "request_timeout_seconds": settings.request_timeout_seconds,
                      "scenarios": scenarios(directory)}
    base = ["docker", "compose", "-f", str(ROOT / "docker-compose.yml")]
    compose = [*base, "-f", str(ROOT / "loadtests/docker-compose.loadtest.yml")]
    state_path = directory / "manifest.json"

    def save() -> None:
        """Persist progress after each phase, not only at the end of a long test matrix."""
        state_path.write_text(json.dumps(manifest, indent=2) + "\n")

    mutated = False
    try:
        manifest["commit"] = command(["git", "rev-parse", "HEAD"], "GIT_METADATA_UNAVAILABLE")
        manifest["dirty"] = bool(command(["git", "status", "--porcelain"], "GIT_METADATA_UNAVAILABLE"))
        try:
            manifest["locust_version"] = version("locust")
            manifest["client_packages"] = {name: version(name) for name in (
                "locust", "gevent", "greenlet", "requests", "pydantic-settings",
            )}
        except PackageNotFoundError:
            raise RuntimeError("LOCUST_NOT_INSTALLED") from None
        queries, source = load_queries(settings)
        query_path = directory / "queries.json"
        query_path.write_text(json.dumps(queries, ensure_ascii=False))
        manifest.update(query_source=source, query_count=len(queries), workload_sha256=workload_hash(queries),
                        request_schema=query_payload("<sampled query>", settings.top_k))
        disk = shutil.disk_usage(ROOT)
        manifest["host_disk"] = {"free_bytes": disk.free, "minimum_free_bytes": int(args.min_free_gib * 1024**3)}
        if disk.free < args.min_free_gib * 1024**3:
            raise RuntimeError("INSUFFICIENT_DISK_SPACE")
        info = json.loads(command(["docker", "info", "--format", "{{json .}}"], "DOCKER_UNAVAILABLE", timeout=15))
        manifest["docker"] = {key: info.get(key) for key in ("ServerVersion", "NCPU", "MemTotal", "Architecture")}
        save()
        env = dict(os.environ, LEGORA_BENCH_STUB_LLM="true", LEGORA_BENCH_STUB_LATENCY_MS=str(args.stub_latency_ms))
        command([*compose, "up", "-d", "qdrant", "neo4j"], "DATABASE_START_FAILED", env)
        if not args.no_build:
            command([*compose, "build", "api"], "API_BUILD_FAILED", env, timeout=1800)
        for index, scenario in enumerate(manifest["scenarios"]):
            env["LEGORA_BENCH_STUB_LLM"] = "true" if scenario["mode"] == "stubbed-llm" else "false"
            try:
                mutated = True
                command([*compose, "up", "-d", "--no-deps", "--force-recreate", "api"], "API_START_FAILED", env)
                health(args.host, scenario["mode"])
                if index == 0:
                    manifest["server"] = json.loads(command(
                        [*compose, "exec", "-T", "api", "python", "-m", "loadtests.probe"], "CORPUS_PREFLIGHT_FAILED", env,
                    ))
                    command([*compose, "up", "-d", "--no-deps", "ui"], "UI_START_FAILED", env)
                    container = command([*compose, "ps", "-q", "api"], "API_INSPECT_FAILED", env)
                    manifest["api_image"] = command(["docker", "inspect", "--format", "{{.Image}}", container], "API_INSPECT_FAILED")
                scenario["prewarm_requests"] = prewarm(args.host, queries, settings) if scenario["cache"] == "prewarmed" else 0
                prefix = scenario["csv_prefix"]
                client_env = dict(env, LEGORA_LOAD_QUERIES_FILE=str(query_path),
                                  LEGORA_LOAD_EXPECTED_MODE=scenario["mode"], LEGORA_LOAD_RUNTIME_PATH=prefix + "_runtime.json")
                started = time.monotonic()
                with Path(prefix + ".log").open("w") as log:
                    process = subprocess.run(client_command(scenario, args.host, args.duration, settings.request_timeout_seconds),
                        cwd=ROOT, env=client_env, stdout=log, stderr=subprocess.STDOUT,
                        timeout=args.duration + settings.request_timeout_seconds + 30)
                scenario.update(exit_code=process.returncode, elapsed_seconds=time.monotonic() - started,
                                status="completed" if process.returncode == 0 else "completed_with_errors")
                print(f"Finished {scenario['mode']}: users={scenario['users']}, {scenario['cache']}, exit={process.returncode}", flush=True)
            except Exception as error:
                scenario.update(status="not_run", reason=str(error) if type(error) is RuntimeError else type(error).__name__)
                if index == 0:
                    raise
            save()
    except Exception as error:
        manifest["blocked_reason"] = str(error) if type(error) is RuntimeError else type(error).__name__
        for scenario in manifest["scenarios"]:
            if scenario["status"] == "not_run":
                scenario["reason"] = manifest["blocked_reason"]
    finally:
        if mutated:
            try:
                command([*base, "up", "-d", "--no-deps", "--force-recreate", "api"], "RESTORE_BASE_CONFIG_FAILED")
                manifest["restoration"] = "Base .env configuration reapplied; API may still be starting"
            except RuntimeError:
                manifest["restoration"] = "FAILED: API may still use the load-test configuration"
        save()
        report = render(manifest)
        (directory / "loadtest.md").write_text(report)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(report)
        print(report)
    if manifest.get("blocked_reason") or any(scenario_metrics(row)["flags"] for row in manifest["scenarios"]) or str(manifest.get("restoration", "")).startswith("FAILED"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
