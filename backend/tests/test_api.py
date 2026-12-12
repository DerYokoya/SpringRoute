import json
import threading
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

import app.main as main
from app.db import ensure_schema, make_engine
from app.models import Benchmark, EvidenceSummary, Model, Run, RunEvent, TaskType
from app.openrouter import GatewayResult

FIRST = "mistralai/mistral-small-3.2-24b-instruct"
SECOND = "meta-llama/llama-3.3-70b-instruct"
JUDGE = "google/gemma-4-31b-it"


class FakeGateway:
    def __init__(self, gate: threading.Event | None = None):
        self.gate = gate
        self.calls: list[str] = []

    def preferred_provider(self, model_id):
        return "mock-host"

    def close(self):
        pass

    def complete(self, model_id, messages, **kwargs):
        self.calls.append(model_id)
        if self.gate is not None:
            assert self.gate.wait(timeout=10), "test gate never released"
        output = "4" if model_id == JUDGE else f"answer from {model_id}"
        return GatewayResult(
            outcome="success", requested_model=model_id, output=output, served_host="mock-host",
            input_tokens=1000, output_tokens=100, latency_ms=120, status_code=200,
        )


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = make_engine(f"sqlite:///{tmp_path / 'api.db'}")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(main, "SessionLocal", factory)
    monkeypatch.setattr(main, "STREAM_POLL_SECONDS", 0.01)
    monkeypatch.setattr(main, "RUNS_PER_HOUR", 0)
    monkeypatch.setattr(main, "OFFLINE", False)
    gateway = FakeGateway()
    monkeypatch.setattr(main, "make_gateway", lambda: gateway)
    with TestClient(main.app, raise_server_exceptions=False) as test_client:
        with factory() as session:
            for task, models in (("classification", (FIRST, SECOND)),):
                task_row = session.scalar(select(TaskType).where(TaskType.name == task))
                bench = session.scalar(
                    select(Benchmark).where(Benchmark.task_type_id == task_row.id).order_by(Benchmark.version.desc())
                )
                for name in models:
                    model = session.scalar(select(Model).where(Model.openrouter_id == name))
                    session.add(EvidenceSummary(
                        model_id=model.id, benchmark_id=bench.id, quality_score=Decimal("0.97"),
                        cases_scored=30, p95_latency_ms=300, mean_input_tokens=Decimal(100),
                        mean_output_tokens=Decimal(10), evidence_label="live",
                    ))
            session.commit()
        test_client.gateway = gateway
        test_client.factory = factory
        yield test_client


def _body(**overrides):
    body = {
        "task_type": "classification",
        "workload_template": "Classify: {{input}}",
        "sample_inputs": [f"ticket {i}" for i in range(5)],
        "constraints": {"min_quality": 0.9},
        "preference": "cost_first",
        "allow_list": None,
    }
    body.update(overrides)
    return body


def _sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        lines = [l for l in block.splitlines() if not l.startswith(":")]
        if not lines:
            continue
        name = lines[0].removeprefix("event: ")
        events.append((name, json.loads(lines[1].removeprefix("data: "))))
    return events


def test_health_models_and_benchmarks(client):
    assert client.get("/health").json() == {"status": "ok", "offline": False}
    models = client.get("/models").json()["models"]
    assert len(models) >= 8 and all(m["id"].startswith("m_") for m in models)
    assert sum(m["is_baseline"] for m in models) == 1
    tasks = {t["name"]: t for t in client.get("/benchmarks").json()["task_types"]}
    assert tasks["classification"]["supported"] and len(tasks["classification"]["evidence"]) == 2
    assert all(e["cases_scored"] and e["evidence_label"] for e in tasks["classification"]["evidence"])


def test_post_returns_queued_and_stream_runs_through_every_step_to_done(client):
    response = client.post("/runs", json=_body())
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "queued" and body["stream_url"] == f"/runs/{body['run_id']}/stream"

    events = _sse(client.get(body["stream_url"]).text)
    names = [n for n, _ in events]
    assert names[-1] == "done" and set(names[:-1]) == {"step"}
    steps = [p["step"] for n, p in events if n == "step"]
    assert steps[:4] == ["analyze_workload", "load_evidence", "filter_candidates", "rank_candidates"]
    assert steps[-2:] == ["compare_baseline", "explain"] and "execute" in steps
    sequences = [p["sequence"] for n, p in events if n == "step"]
    assert sequences == list(range(1, len(sequences) + 1))
    assert events[-1][1] == {"run_id": body["run_id"], "outcome": "completed"}

    report = client.get(f"/runs/{body['run_id']}").json()
    assert report["status"] == "done" and report["outcome"] == "completed"
    assert report["selected_model_id"] and len(report["executions"]) == 5
    assert report["baseline"]["cost_comparison"]["percent_saving"] is not None


def test_stream_is_live_and_post_does_not_wait_for_the_pipeline(client):
    gate = threading.Event()
    client.gateway.gate = gate
    try:
        run_id = client.post("/runs", json=_body()).json()["run_id"]  # returns while the model call blocks
        status = client.get(f"/runs/{run_id}").json()["status"]
        assert status in ("queued", "running")
    finally:
        gate.set()
    events = _sse(client.get(f"/runs/{run_id}/stream").text)
    assert events[-1][0] == "done"


def test_run_is_not_reported_done_before_the_last_step(client):
    run_id = client.post("/runs", json=_body()).json()["run_id"]
    events = _sse(client.get(f"/runs/{run_id}/stream").text)
    assert events[-2][1]["step"] == "explain"  # done only after the final step event
    with client.factory() as session:
        run = session.get(Run, int(run_id.removeprefix("run_")))
        assert run.status == "done" and run.report["status"] == "done"


def test_late_client_replays_the_same_events(client):
    run_id = client.post("/runs", json=_body()).json()["run_id"]
    first = client.get(f"/runs/{run_id}/stream").text
    assert client.get(f"/runs/{run_id}/stream").text == first


def test_infeasible_run_streams_to_done_without_calling_any_model(client):
    run_id = client.post("/runs", json=_body(constraints={"min_quality": 1.0})).json()["run_id"]
    events = _sse(client.get(f"/runs/{run_id}/stream").text)
    assert events[-1][1]["outcome"] == "infeasible" and client.gateway.calls == []
    report = client.get(f"/runs/{run_id}").json()
    assert report["outcome"] == "infeasible" and report["infeasible_reasons"]


def test_pipeline_crash_ends_the_run_as_failed_with_a_visible_error_event(client, monkeypatch):
    def boom():
        raise RuntimeError("secret-looking detail sk-or-xyz")

    monkeypatch.setattr(main, "make_gateway", boom)
    run_id = client.post("/runs", json=_body()).json()["run_id"]
    text = client.get(f"/runs/{run_id}/stream").text
    events = _sse(text)
    assert events[-1] == ("done", {"run_id": run_id, "outcome": "failed"})
    error = next(p for n, p in events if n == "step" and p["step"] == "error")
    assert "RuntimeError" in error["message"]
    assert "sk-or" not in text  # exception text never reaches the client
    assert client.get(f"/runs/{run_id}").json()["status"] == "done"


@pytest.mark.parametrize(
    "body,field",
    [
        (_body(sample_inputs=["a", "b", "c", "d"]), "sample_inputs"),
        (_body(sample_inputs=[f"s{i}" for i in range(11)]), "sample_inputs"),
        (_body(constraints={"min_quality": 2}), "constraints.min_quality"),
        (_body(preference="fastest"), "preference"),
        (_body(sample_inputs=["a", " ", "c", "d", "e"]), "sample_inputs"),
        (_body(allow_list=[]), "allow_list"),  # an empty list would exclude every model
    ],
)
def test_validation_errors_use_the_error_envelope(client, body, field):
    response = client.post("/runs", json=body)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error" and error["details"]["field"] == field
    assert error["message"]


def test_unsupported_task_is_rejected_not_mapped(client):
    response = client.post("/runs", json=_body(task_type="translation"))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "task_unsupported"
    with client.factory() as session:
        assert session.query(Run).count() == 0


def test_unknown_run_and_route_use_not_found_envelope(client):
    for path in ("/runs/run_999", "/runs/run_999/stream", "/runs/garbage", "/nope"):
        response = client.get(path)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found", path


def test_rate_limiter_returns_429_envelope(client, monkeypatch):
    monkeypatch.setattr(main, "RUNS_PER_HOUR", 2)
    monkeypatch.setattr(main, "run_limiter", main._RunLimiter())
    assert client.post("/runs", json=_body()).status_code == 201
    assert client.post("/runs", json=_body()).status_code == 201
    third = client.post("/runs", json=_body())
    assert third.status_code == 429 and third.json()["error"]["code"] == "rate_limited"


def test_rate_limiter_window_expires():
    limiter = main._RunLimiter()
    assert limiter.allow("c", 1, now=0) and not limiter.allow("c", 1, now=10)
    assert limiter.allow("c", 1, now=3601)
    assert limiter.allow("c", 0, now=0)  # 0 disables


def test_offline_mode_does_not_hang_the_stream(client, monkeypatch):
    monkeypatch.setattr(main, "OFFLINE", True)
    body = client.post("/runs", json=_body()).json()
    assert body["offline"] is True and client.gateway.calls == []
    assert _sse(client.get(body["stream_url"]).text)[-1][0] == "done"


def test_run_history_lists_runs_and_csv_export_works(client):
    run_id = client.post("/runs", json=_body()).json()["run_id"]
    client.get(f"/runs/{run_id}/stream")  # stream blocks until the run is done

    listing = client.get("/runs").json()["runs"]
    assert listing and listing[0]["run_id"] == run_id
    row = listing[0]
    assert row["task_type"] == "classification" and row["status"] == "done"
    assert row["outcome"] == "completed" and row["sample_count"] == 5
    assert row["selected_model_id"] and row["selected_model"]

    csv_resp = client.get(f"/runs/{run_id}?format=csv")
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in csv_resp.headers["content-disposition"]
    lines = csv_resp.text.strip().splitlines()
    assert lines[0].startswith("run_id,task_type")
    assert len(lines) == 6  # header + one row per sample
    assert run_id in lines[1]


def test_allow_list_accepts_public_m_ids(client):
    with client.factory() as session:
        ids = [
            f"m_{model.id}"
            for model in session.scalars(
                select(Model).where(Model.openrouter_id.in_([FIRST, SECOND]))
            )
        ]
    run_id = client.post("/runs", json=_body(allow_list=ids)).json()["run_id"]
    client.get(f"/runs/{run_id}/stream")
    report = client.get(f"/runs/{run_id}").json()
    assert report["outcome"] == "completed"
    assert report["selected_model_id"] in ids


def test_internal_errors_are_wrapped_without_leaking_details(client, monkeypatch):
    def broken(*_a, **_k):
        raise ValueError("database password is hunter2")

    monkeypatch.setattr(main, "build_report", broken)
    run_id = client.post("/runs", json=_body()).json()["run_id"]
    client.get(f"/runs/{run_id}/stream")
    with client.factory() as session:  # force the fallback path in GET /runs/{id}
        session.get(Run, int(run_id.removeprefix("run_"))).report = None
        session.commit()
    response = client.get(f"/runs/{run_id}")
    assert response.status_code == 500
    assert response.json() == {"error": {"code": "internal", "message": "Something went wrong on our side."}}
