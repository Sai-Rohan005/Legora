"""Render measured Locust CSVs as explicitly local benchmark results."""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
from typing import Any


def scenario_metrics(scenario: dict[str, Any]) -> dict[str, Any]:
    """Read the POST /query row; absent/invalid measurements must never become zeros."""
    values: dict[str, Any] = dict.fromkeys(("requests", "rps", "p50", "p95", "p99", "error_rate", "timeouts"))
    values["flags"] = []
    prefix = Path(scenario["csv_prefix"])
    stats = prefix.with_name(prefix.name + "_stats.csv")
    if scenario["status"] not in {"completed", "completed_with_errors"} or not stats.exists():
        values["flags"] = [scenario.get("reason") or scenario["status"].upper()]
        return values
    try:
        with stats.open(newline="") as stream:
            rows = [row for row in csv.DictReader(stream) if row["Type"] == "POST" and row["Name"] == "/query"]
        if len(rows) != 1:
            raise ValueError("Missing or duplicate query stats")
        row = rows[0]
        count, failures = int(row["Request Count"]), int(row["Failure Count"])
        if count < 1 or not 0 <= failures <= count:
            raise ValueError("No completed requests or invalid counters")
        numbers = [float(row[key]) for key in ("Requests/s", "50%", "95%", "99%")]
        if any(not math.isfinite(value) or value < 0 for value in numbers):
            raise ValueError("Invalid duration/rate")
        values.update(requests=count, rps=numbers[0], p50=numbers[1], p95=numbers[2], p99=numbers[3],
                      error_rate=failures / count)
        failure_path = prefix.with_name(prefix.name + "_failures.csv")
        if failure_path.exists():
            with failure_path.open(newline="") as stream:
                failure_rows = list(csv.DictReader(stream))
            values["timeouts"] = sum(int(row["Occurrences"]) for row in failure_rows
                                     if "timeout" in row["Error"].lower())
            if any("mode_mismatch" in row["Error"] for row in failure_rows):
                values["flags"].append("LLM_MODE_MISMATCH")
        if failures:
            values["flags"].append(f"ERRORS: {failures}/{count}")
        if values["timeouts"]:
            values["flags"].append(f"TIMEOUTS: {values['timeouts']}")
        exceptions_path = prefix.with_name(prefix.name + "_exceptions.csv")
        if exceptions_path.exists():
            with exceptions_path.open(newline="") as stream:
                exceptions = sum(int(row["Count"]) for row in csv.DictReader(stream))
            if exceptions:
                values["flags"].append(f"CLIENT_EXCEPTIONS: {exceptions}")
        runtime = prefix.with_name(prefix.name + "_runtime.json")
        if runtime.exists():
            measured = json.loads(runtime.read_text())
            if measured.get("unfinished", 0):
                values["flags"].append(f"UNFINISHED: {measured['unfinished']}")
        else:
            values["flags"].append("MISSING_CLIENT_COMPLETION_COUNTERS")
        if scenario.get("exit_code") not in (0, 1) or (scenario.get("exit_code") == 1 and failures == 0):
            values["flags"].append("LOCUST_PROCESS_ERROR")
    except (OSError, ValueError, KeyError, TypeError):
        values = {**dict.fromkeys(("requests", "rps", "p50", "p95", "p99", "error_rate", "timeouts")),
                  "flags": ["INVALID_OR_EMPTY_CSV"]}
    return values


def render(manifest: dict[str, Any]) -> str:
    """Include protocol/hardware provenance and every planned scenario, including unavailable ones."""
    text = "# Local load-test results\n\n**Local benchmark only. These are not production numbers.**\n\n"
    metadata = {key: value for key, value in manifest.items() if key != "scenarios"}
    text += "```json\n" + json.dumps(metadata, indent=2) + "\n```\n\n"
    text += ("| LLM mode | Users | Cache start | Requests | Requests/s | p50 ms | p95 ms | p99 ms | Error rate | Timeouts | Flags |\n"
             "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---|\n")
    for scenario in manifest["scenarios"]:
        metrics = scenario_metrics(scenario)
        def show(value: Any) -> str:
            """Keep unavailable observations distinct from measured zero values."""
            return "NA" if value is None else str(value)
        cells = [scenario["mode"], str(scenario["users"]), scenario["cache"]]
        cells.extend(show(metrics[key]) for key in ("requests", "rps", "p50", "p95", "p99"))
        cells.append("NA" if metrics["error_rate"] is None else f"{metrics['error_rate'] * 100:.4f}%")
        cells.append(show(metrics["timeouts"]))
        cells.append(", ".join(metrics["flags"]) or "OK")
        text += "| " + " | ".join(cells) + " |\n"
    text += (
        "\nCold means initially empty application LRUs; they fill during the run. Warm means a restarted API "
        "preloaded by one sequential pass of the same query population, outside Locust measurement. LRU capacity/eviction "
        "can prevent every entry remaining hot. Model startup, prewarm and health checks are excluded; OS/database caches "
        "are not flushed. Each phase uses a fresh API process, so timed-out queued work cannot carry into the next phase.\n\n"
        "The API currently serializes queries behind a per-worker lock. One worker is used; concurrent users therefore "
        "measure queueing as well as retrieval/rerank/graph work. Requests include graph expansion and exclude Indian Kanoon. "
        "Stub mode replaces all Gemini calls with fixed-delay local fixtures. Its query analysis keeps the original query "
        "without act filtering, and its fake judge accepts the draft on the first attempt; it measures no answer quality. "
        "Real mode uses real analysis/generation/judging and can retry, so this is not a pure subtraction of provider latency.\n\n"
        "Locust percentiles are histogram estimates over completed requests, including failed samples; timeouts are censored "
        "at the client deadline. Timeout counts identify client/busy errors; generic HTTP 502 failures may also conceal upstream "
        "timeouts. UNFINISHED flags show requests killed at shutdown, which are not assigned invented latency. "
        "The active headless duration is 120–180 seconds as recorded above; bounded request draining may add time. "
        "RPS includes think time and the actual Locust accounting window, not just successful answers. "
        "Seeded query/think streams aid repeatability, but concurrent network scheduling is not deterministic. "
        "CSV prefixes, exit codes, elapsed times and warmup counts remain in the manifest. NA means unmeasured, not zero.\n"
    )
    return text


def main() -> None:
    """Rebuild a Markdown report directly from a saved manifest and its Locust CSVs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, default=Path("docs/results/loadtest.md"))
    args = parser.parse_args()
    report = render(json.loads(args.manifest.read_text()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report)
    print(report)


if __name__ == "__main__":
    main()
