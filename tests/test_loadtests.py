"""Offline stub/service integration and hand-made Locust statistics fixtures."""

import csv
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import requests
from fastapi.testclient import TestClient

from api.app import create_app
from LegalRag.query_analyser import Analyser, LegalQueryAnalysis
from LegalRag.rag_pipeline import RAGPipeline
from legora.config import Settings
from legora.llm_client import StubClient, create_client
from legora.usage import collect_usage, track_llm
from loadtests.report import render, scenario_metrics
from loadtests.run import client_command, scenarios
from loadtests.workload import LoadSettings, failure_label, load_queries, query_payload, workload_hash


def settings() -> Settings:
    """Use explicit nonfunctional credentials; provider clients must never be created in stub mode."""
    return Settings(_env_file=None, gemini_api_key="test", neo4j_uri="bolt://test", neo4j_username="test",
                    neo4j_password="test", qdrant_url="http://test", kanoon_token="test",
                    stub_llm=True, stub_llm_latency_ms=0, enable_query_cache=True)


def test_fixed_delay_stubs_never_record_provider_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sleep once per fake attempt, retain valid analysis shape and label fake work separately."""
    delays = []
    monkeypatch.setattr("legora.llm_client.sleep", delays.append)
    client = StubClient(125)
    with collect_usage() as usage:
        analyze = track_llm(client.models.generate_content)(model="test", contents="User Query: My bike is missing?",
                                                            config={"response_schema": LegalQueryAnalysis})
        answer = track_llm(client.models.generate_content)(model="test", contents="Generation prompt")
        judge = track_llm(client.models.generate_content)(model="test", contents="Judge prompt",
                                                          config={"response_mime_type": "application/json"})
    assert delays == [.125, .125, .125]
    assert analyze.parsed.legal_concepts == ["My bike is missing?"] and analyze.parsed.acts == []
    assert "STUB_LLM" in answer.text and json.loads(judge.text)["benchmark_stub"] is True
    assert usage.snapshot().stub_llm_calls == 3 and usage.snapshot().llm_calls == 0
    assert usage.snapshot().prompt_tokens.actual == usage.snapshot().completion_tokens.estimated == 0


def test_factory_real_mode_and_stub_schema_boundary() -> None:
    """Real clients remain the default, and the stub cannot draft fake gold data."""
    factory = Mock(return_value="real client")
    assert create_client(SimpleNamespace(stub_llm=False), factory, api_key="test") == "real client"
    factory.assert_called_once_with(api_key="test")
    assert isinstance(create_client(settings(), factory), StubClient)
    with pytest.raises(ValueError, match="runtime"):
        StubClient(0).models.generate_content(model="test", contents="no gold", config={"response_schema": dict})


def test_runtime_stub_api_analysis_cache_and_mode_headers() -> None:
    """The real analysis/generation/judge path uses stubs; only heavy retrieval I/O is replaced."""
    configuration = settings()
    analyser = Analyser(configuration)
    retriever = Mock()
    retriever.hybrid.analyser = analyser

    def retrieve(query: str, **kwargs: object) -> dict:
        """Keep the real query-analysis LRU while replacing database/model I/O."""
        analyser.analyze_query(query)
        point = SimpleNamespace(payload={"chunk_id": "BNS-303", "text": "Fixture"})
        return {"statutory_results": [point], "vector_results": [point], "node_ids": ["BNS-303"],
                "graph_context": {}, "judgments": [], "final_context": "BNS-303"}

    retriever.retrieve.side_effect = retrieve
    with patch("LegalRag.rag_pipeline.get_settings", return_value=configuration), patch(
        "LLM.llm.get_settings", return_value=configuration
    ), patch("evaluator.LLM_evaluator.get_settings", return_value=configuration), patch(
        "LegalRag.rag_pipeline.LegalRetriever", return_value=retriever
    ), patch("google.genai.Client", side_effect=AssertionError("No provider client allowed")):
        pipeline = RAGPipeline()
        app = create_app(lambda: pipeline, configuration, checks_factory=lambda _: {
            "gemini": lambda: pipeline.llm.client.models.get(model="test"), "qdrant": lambda: 1, "neo4j": lambda: 1,
        })
        with TestClient(app) as client:
            first = client.post("/query", json=query_payload("A query?", 5))
            second = client.post("/query", json=query_payload("A query?", 5))
            health = client.get("/health")
    assert first.status_code == second.status_code == health.status_code == 200
    assert first.headers["X-Legora-LLM-Mode"] == health.headers["X-Legora-LLM-Mode"] == "stubbed-llm"
    assert first.headers["X-Legora-Data-Caches"] == "enabled"
    assert first.json()["usage"]["stub_llm_calls"] == 3
    assert second.json()["usage"]["stub_llm_calls"] == 2
    assert first.json()["usage"]["llm_calls"] == second.json()["usage"]["llm_calls"] == 0
    assert second.json()["usage"]["caches"]["query"]["hits"] == 1
    assert first.json()["attempts"] == 1 and "STUB_LLM" in first.json()["answer"]


def test_query_rewriter_is_also_stubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    """No hidden Gemini rewrite call remains if a caller elects to include judgments."""
    from retrieval.judgments import LegalQueryRewriter

    monkeypatch.setattr("retrieval.judgments.get_settings", settings)
    with patch("google.genai.Client", side_effect=AssertionError("Must not use Gemini")):
        rewriter = LegalQueryRewriter("test")
        with collect_usage() as usage:
            assert rewriter.rewrite("My own query?") == "My own query?"
    assert usage.snapshot().stub_llm_calls == 1


def test_gold_dev_only_and_explicit_fallback(tmp_path: Path) -> None:
    """Performance tuning never reads held-out test questions into its request population."""
    path = tmp_path / "gold.jsonl"
    path.write_text('\n'.join(json.dumps(row) for row in [
        {"question": "Development", "split": "dev"}, {"question": "Held out", "split": "test"},
    ]))
    config = LoadSettings(gold_path=path)
    assert load_queries(config) == (["Development"], "gold_dev")
    assert load_queries(LoadSettings(gold_path=tmp_path / "absent"))[1] == "synthetic_fallback_not_gold"
    path.write_text("")
    with pytest.raises(ValueError):
        load_queries(config)


def test_payload_and_hash_are_reproducible() -> None:
    """Query set ordering and request controls are frozen across cold and warm phases."""
    assert workload_hash(["a", "b"]) == workload_hash(["a", "b"])
    assert workload_hash(["a", "b"]) != workload_hash(["b", "a"])
    assert query_payload("q", 5) == {"query": "q", "top_k": 5, "include_graph": True, "include_judgments": False}
    with pytest.raises(ValueError):
        LoadSettings(think_min_seconds=3, think_max_seconds=1)


@pytest.mark.parametrize("status,error,body,label", [
    (0, requests.ReadTimeout(), None, "client_timeout"),
    (0, requests.ConnectionError(), None, "connection_error"),
    (502, None, {"detail": "Query service is busy; retry later."}, "api_busy_timeout"),
    (502, None, {}, "http_502"), (200, None, {}, "invalid_response"),
    (200, None, {"answer": "answer"}, None),
])
def test_failure_labels(status: int, error: object, body: object, label: str | None) -> None:
    """Error CSVs contain bounded categories instead of raw provider/URL/response text."""
    assert failure_label(status, error, body) == label


def csv_fixture(directory: Path, failures: int = 2) -> dict:
    """Hand-made test CSVs are written only to pytest temporary paths, not benchmark reports."""
    scenario = scenarios(directory)[0]
    scenario.update(status="completed_with_errors" if failures else "completed", exit_code=1 if failures else 0)
    prefix = Path(scenario["csv_prefix"])
    with Path(str(prefix) + "_stats.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["Type", "Name", "Request Count", "Failure Count", "Requests/s", "50%", "95%", "99%"])
        writer.writeheader()
        writer.writerow({"Type": "POST", "Name": "/query", "Request Count": 10, "Failure Count": failures,
                         "Requests/s": 2, "50%": 100, "95%": 1000, "99%": 2000})
    with Path(str(prefix) + "_failures.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["Error", "Occurrences"])
        writer.writeheader()
        if failures:
            writer.writerow({"Error": "client_timeout", "Occurrences": 1})
    Path(str(prefix) + "_runtime.json").write_text(json.dumps({"unfinished": 0}))
    return scenario


def test_csv_metrics_and_error_timeout_flags(tmp_path: Path) -> None:
    """Compute exact metrics from tiny supplied counts, never from invented production samples."""
    scenario = csv_fixture(tmp_path)
    metrics = scenario_metrics(scenario)
    assert (metrics["rps"], metrics["p50"], metrics["p95"], metrics["p99"]) == (2, 100, 1000, 2000)
    assert metrics["error_rate"] == .2 and metrics["timeouts"] == 1
    assert "ERRORS: 2/10" in metrics["flags"] and "TIMEOUTS: 1" in metrics["flags"]


def test_unavailable_runs_and_invalid_numbers_stay_na(tmp_path: Path) -> None:
    """No traffic or an unavailable Docker engine is not a measured zero-latency run."""
    manifest = {"machine": {"cpu": "fixture"}, "commit": "fixture", "scenarios": scenarios(tmp_path)}
    for row in manifest["scenarios"]:
        row["reason"] = "DOCKER_UNAVAILABLE"
    report = render(manifest)
    assert "not production" in report and report.count("DOCKER_UNAVAILABLE") == 9
    assert "NA" in report
    scenario = csv_fixture(tmp_path, failures=0)
    stats = Path(scenario["csv_prefix"] + "_stats.csv")
    stats.write_text(stats.read_text().replace(",2,100,", ",nan,100,"))
    assert scenario_metrics(scenario)["rps"] is None


def test_forced_shutdown_and_process_failure_are_flagged(tmp_path: Path) -> None:
    """A short/failed client must not present clean p99 claims after censoring in-flight work."""
    scenario = csv_fixture(tmp_path, failures=0)
    Path(scenario["csv_prefix"] + "_runtime.json").write_text(json.dumps({"unfinished": 2}))
    scenario["exit_code"] = 2
    flags = scenario_metrics(scenario)["flags"]
    assert "UNFINISHED: 2" in flags and "LOCUST_PROCESS_ERROR" in flags


def test_matrix_contains_all_requested_scenarios(tmp_path: Path) -> None:
    """Four stub concurrencies each have both cache starts, plus a real one-user phase."""
    matrix = scenarios(tmp_path)
    assert len(matrix) == 9
    assert {(row["users"], row["cache"]) for row in matrix if row["mode"] == "stubbed-llm"} == {
        (n, cache) for n in (1, 5, 10, 25) for cache in ("initially-cold", "prewarmed")}
    assert matrix[-1]["mode"] == "real-llm" and matrix[-1]["users"] == 1


def test_locust_timespan_arguments_are_integers(tmp_path: Path) -> None:
    """Locust rejects '60.0' even though the HTTP timeout is correctly represented as a float."""
    args = client_command(scenarios(tmp_path)[0], "http://127.0.0.1:8000", 120, 59.5)
    assert args[args.index("--stop-timeout") + 1] == "60"
    assert args[args.index("--run-time") + 1] == "120"


def test_low_disk_space_blocks_before_docker_mutation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A low-space machine gets a not-run report without starting/building containers."""
    from loadtests.run import main

    def command(args: list[str], *unused: object, **kwargs: object) -> str:
        """Permit metadata reads only; any Docker operation would violate the tested guard."""
        assert args[0] == "git"
        return "fixture-commit" if args[1] == "rev-parse" else ""

    monkeypatch.setattr("loadtests.run.command", command)
    monkeypatch.setattr("loadtests.run.machine_specs", lambda: {"cpu": "fixture"})
    monkeypatch.setattr("loadtests.run.version", lambda name: "fixture")
    monkeypatch.setattr("loadtests.run.shutil.disk_usage", lambda path: SimpleNamespace(free=1024))
    monkeypatch.setattr("sys.argv", ["loadtests", "--output-root", str(tmp_path / "runs"), "--report", str(tmp_path / "report.md")])
    with pytest.raises(SystemExit) as failure:
        main()
    assert failure.value.code == 1
    report = (tmp_path / "report.md").read_text()
    assert report.count("INSUFFICIENT_DISK_SPACE") == 10
