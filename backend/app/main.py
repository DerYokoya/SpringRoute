from __future__ import annotations

import csv
import io
import json
import threading
import time
from collections import defaultdict, deque
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from .benchmarks import seed_benchmarks
from .config import OFFLINE, OPENROUTER_API_KEY, RUNS_PER_HOUR
from .db import SessionLocal, ensure_schema
from .models import (
    Benchmark,
    CaseResult,
    EvidenceSummary,
    EvaluationRun,
    Model,
    PriceSnapshot,
    Run,
    RunEvent,
    TaskType,
)
from .openrouter import OpenRouterClient
from .pipeline import run_pipeline_safely
from .registry import latest_price_snapshot, seed_registry
from .report import build_report
from .seed import seed_task_types


app = FastAPI(title="SpringRoute", version="1.0.0")

# The plain-HTML frontend is served from a different origin during development.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

STREAM_POLL_SECONDS = 0.25
STREAM_KEEPALIVE_SECONDS = 10
STREAM_MAX_SECONDS = 15 * 60


def _error(status: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    body = {"code": code, "message": message}
    if details:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


@app.exception_handler(RequestValidationError)
async def _validation_error(_request: Request, exc: RequestValidationError):
    first = exc.errors()[0] if exc.errors() else {}
    location = [str(part) for part in first.get("loc", ()) if part != "body"]
    message = str(first.get("msg", "Invalid request")).removeprefix("Value error, ")
    field = ".".join(location)
    return _error(422, "validation_error", f"{field}: {message}" if field else message,
                  {"field": field} if field else None)


@app.exception_handler(StarletteHTTPException)
async def _http_error(_request: Request, exc: StarletteHTTPException):
    if isinstance(exc.detail, dict) and "code" in exc.detail:
        return _error(exc.status_code, exc.detail["code"], exc.detail.get("message", ""),
                      exc.detail.get("details"))
    if exc.status_code == 404:
        return _error(404, "not_found", "Not found" if exc.detail in (None, "Not Found") else str(exc.detail))
    return _error(exc.status_code, "internal", str(exc.detail))


@app.exception_handler(Exception)
async def _unexpected_error(_request: Request, _exc: Exception):
    return _error(500, "internal", "Something went wrong on our side.")


class _RunLimiter:
    """Per-client sliding window for POST /runs (public demo budget protection)."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, client: str, limit: int, now: float | None = None) -> bool:
        if limit <= 0:
            return True
        now = time.monotonic() if now is None else now
        with self._lock:
            hits = self._hits[client]
            while hits and now - hits[0] > 3600:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True


run_limiter = _RunLimiter()


def make_gateway():
    if not OPENROUTER_API_KEY:
        raise RuntimeError("OPENROUTER_API_KEY is not configured")
    return OpenRouterClient(OPENROUTER_API_KEY)


def start_background(target, *args) -> None:
    threading.Thread(target=target, args=args, daemon=True).start()


class Constraints(BaseModel):
    min_quality: Decimal | None = Field(default=None, ge=0, le=1)
    max_cost_per_request: Decimal | None = Field(default=None, ge=0)
    max_latency_ms: int | None = Field(default=None, ge=0)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_type: str
    workload_template: str = Field(min_length=1)
    sample_inputs: list[str] = Field(min_length=5, max_length=10)
    constraints: Constraints = Field(default_factory=Constraints)
    preference: Literal["cost_first", "latency_first", "energy_first"] = "cost_first"
    allow_list: list[str] | None = None

    @field_validator("sample_inputs")
    @classmethod
    def _no_blank_samples(cls, samples: list[str]) -> list[str]:
        if any(not sample.strip() for sample in samples):
            raise ValueError("sample_inputs cannot contain blank samples")
        return samples

    @field_validator("allow_list")
    @classmethod
    def _no_blank_model_ids(cls, model_ids: list[str] | None) -> list[str] | None:
        if model_ids is not None and not model_ids:
            raise ValueError("allow_list must name at least one model, or be null for Auto")
        if model_ids is not None and any(not model_id.strip() for model_id in model_ids):
            raise ValueError("allow_list cannot contain blank model ids")
        return model_ids


def get_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def _sse_payload(event_name: str, payload: dict) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, default=str)}\n\n"


@app.on_event("startup")
def startup() -> None:
    ensure_schema(SessionLocal.kw["bind"])
    with SessionLocal() as session:
        seed_registry(session)
        seed_task_types(session)
        seed_benchmarks(session)


@app.get("/health")
def health():
    return {"status": "ok", "offline": OFFLINE}


@app.get("/models")
def list_models(session: Session = Depends(get_session)):
    rows = []
    for model in session.scalars(select(Model).order_by(Model.id)):
        snapshot = latest_price_snapshot(session, model.id)
        availability = {"state": "ok"}
        latest_case = session.scalar(
            select(CaseResult)
            .join(
                EvaluationRun,
                CaseResult.evaluation_run_id == EvaluationRun.id,
            )
            .where(EvaluationRun.model_id == model.id)
            .order_by(CaseResult.id.desc())
            .limit(1)
        )
        if latest_case is not None:
            if latest_case.outcome == "unavailable_rate_limit":
                availability = {"state": "rate_limited"}
            elif latest_case.outcome in (
                "unavailable_call_error",
                "hard_failure",
            ):
                availability = {"state": "call_error"}
        rows.append({
            "id": f"m_{model.id}",
            "display_name": model.display_name,
            "maker": model.maker,
            "size_class": model.size_class,
            "size_known": model.size_known,
            "is_free": model.is_free,
            "context_window": model.context_window,
            "price": None if snapshot is None else {
                "input_per_mtok": (
                    float(snapshot.input_price_per_mtok)
                    if snapshot.input_price_per_mtok is not None else None
                ),
                "output_per_mtok": (
                    float(snapshot.output_price_per_mtok)
                    if snapshot.output_price_per_mtok is not None else None
                ),
                "captured_at": snapshot.captured_at.isoformat(),
                "source": snapshot.source,
            },
            "supported_task_types": model.supported_task_types,
            "enabled": model.enabled,
            "is_baseline": model.is_baseline,
            "availability": availability,
        })
    return {"models": rows}


@app.get("/benchmarks")
def list_benchmarks(session: Session = Depends(get_session)):
    result = []
    for task in session.scalars(select(TaskType).order_by(TaskType.id)):
        benchmark = session.scalar(
            select(Benchmark)
            .where(Benchmark.task_type_id == task.id)
            .order_by(Benchmark.version.desc(), Benchmark.id.desc())
            .limit(1)
        )
        evidence = []
        if benchmark is not None:
            evidence_by_model = {}
            for row in session.scalars(
                select(EvidenceSummary)
                .where(EvidenceSummary.benchmark_id == benchmark.id)
                .order_by(EvidenceSummary.computed_at.desc(), EvidenceSummary.id.desc())
            ):
                evidence_by_model.setdefault(row.model_id, row)
            evidence = [
                {
                    "model_id": f"m_{row.model_id}",
                    "quality_score": (
                        float(row.quality_score)
                        if row.quality_score is not None else None
                    ),
                    "cases_scored": row.cases_scored,
                    "evidence_label": row.evidence_label,
                    "computed_at": row.computed_at.isoformat(),
                }
                for row in evidence_by_model.values()
            ]
        result.append({
            "name": task.name,
            "scorer_kind": task.scorer_kind,
            "supported": benchmark is not None,
            "benchmark": None if benchmark is None else {
                "version": benchmark.version,
                "case_count": benchmark.case_count,
                "origin_note": benchmark.origin_note,
            },
            "evidence": evidence,
        })
    return {"task_types": result}


@app.post("/runs", status_code=201)
def create_run(request: RunRequest, http_request: Request, session: Session = Depends(get_session)):
    client = http_request.client.host if http_request.client else "unknown"
    if not run_limiter.allow(client, RUNS_PER_HOUR):
        raise HTTPException(
            status_code=429,
            detail={"code": "rate_limited", "message": "Too many runs from this client. Try again later."},
        )
    task = session.scalar(select(TaskType).where(TaskType.name == request.task_type))
    if task is None:
        raise HTTPException(
            status_code=422,
            detail={"code": "task_unsupported", "message": f"Unknown task type: {request.task_type}"},
        )
    benchmark = session.scalar(
        select(Benchmark)
        .where(Benchmark.task_type_id == task.id)
        .order_by(Benchmark.version.desc())
        .limit(1)
    )
    if benchmark is None:
        raise HTTPException(
            status_code=422,
            detail={"code": "task_unsupported", "message": f"Task type has no benchmark: {request.task_type}"},
        )

    run = Run(
        task_type_id=task.id,
        workload_template=request.workload_template,
        sample_inputs=request.sample_inputs,
        min_quality=request.constraints.min_quality,
        max_cost_per_request=request.constraints.max_cost_per_request,
        max_latency_ms=request.constraints.max_latency_ms,
        preference=request.preference,
        allow_list=request.allow_list,
        status="queued",
    )
    session.add(run)
    session.commit()

    response = {
        "run_id": f"run_{run.id}",
        "status": "queued",
        "stream_url": f"/runs/run_{run.id}/stream",
    }
    if OFFLINE:  # T19 serves saved results; live runs are not started
        return {**response, "offline": True}
    start_background(run_pipeline_safely, SessionLocal, make_gateway, run.id)
    return response


def _parse_run_id(run_id: str) -> int:
    prefix = "run_"
    if not run_id.startswith(prefix):
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        return int(run_id[len(prefix):])
    except ValueError:
        raise HTTPException(status_code=404, detail="Run not found")


@app.get("/runs")
def list_runs(limit: int = 50, session: Session = Depends(get_session)):
    """P1 run history: newest first, one summary row per Run."""
    limit = max(1, min(limit, 200))
    task_names = {t.id: t.name for t in session.scalars(select(TaskType))}
    model_names = {m.id: m.display_name for m in session.scalars(select(Model))}
    runs = session.scalars(select(Run).order_by(Run.id.desc()).limit(limit)).all()
    return {
        "runs": [
            {
                "run_id": f"run_{run.id}",
                "task_type": task_names.get(run.task_type_id),
                "status": run.status,
                "outcome": run.outcome,
                "preference": run.preference,
                "sample_count": len(run.sample_inputs or []),
                "selected_model_id": (
                    f"m_{run.selected_model_id}"
                    if run.selected_model_id is not None else None
                ),
                "selected_model": model_names.get(run.selected_model_id),
                "constraints": {
                    "min_quality": (
                        float(run.min_quality) if run.min_quality is not None else None
                    ),
                    "max_cost_per_request": (
                        float(run.max_cost_per_request)
                        if run.max_cost_per_request is not None else None
                    ),
                    "max_latency_ms": run.max_latency_ms,
                },
            }
            for run in runs
        ]
    }


def _run_csv(run_id: str, report: dict) -> Response:
    names = {
        d["model_id"]: d.get("display_name")
        for d in report.get("decisions", [])
    }
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "run_id", "task_type", "model_id", "model", "attempt", "sample_index",
        "outcome", "input_tokens", "output_tokens", "latency_ms",
        "computed_cost_usd", "provider_reported_cost_usd", "cost_check",
        "served_host", "judge_score", "warning", "constraint_violations",
    ])
    req = report.get("request") or {}
    for e in report.get("executions", []):
        writer.writerow([
            run_id, req.get("task_type"), e.get("model_id"),
            names.get(e.get("model_id")), e.get("attempt"), e.get("sample_index"),
            e.get("outcome"), e.get("input_tokens"), e.get("output_tokens"),
            e.get("latency_ms"), e.get("computed_cost"),
            e.get("provider_reported_cost"), e.get("cost_check"),
            e.get("served_host"), e.get("judge_score"), e.get("warning"),
            ";".join(e.get("constraint_violations") or []),
        ])
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{run_id}.csv"'},
    )


@app.get("/runs/{run_id}")
def get_run(run_id: str, format: str | None = None, session: Session = Depends(get_session)):
    run = session.get(Run, _parse_run_id(run_id))
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    report = run.report if run.report is not None else build_report(session, run)
    if format == "csv":
        return _run_csv(run_id, report)
    if format not in (None, "", "json"):
        raise HTTPException(
            status_code=422,
            detail={"code": "validation_error", "message": "format must be json or csv"},
        )
    return report


@app.get("/runs/{run_id}/stream")
def stream_run(run_id: str, session: Session = Depends(get_session)):
    numeric_id = _parse_run_id(run_id)
    if session.get(Run, numeric_id) is None:
        raise HTTPException(status_code=404, detail="Run not found")

    def generate():
        """Replays stored events, then follows new ones until the Run is done."""
        last_sequence = 0
        started = last_sent = time.monotonic()
        while True:
            with SessionLocal() as poll:
                events = list(
                    poll.scalars(
                        select(RunEvent)
                        .where(RunEvent.run_id == numeric_id, RunEvent.sequence > last_sequence)
                        .order_by(RunEvent.sequence)
                    )
                )
                run = poll.get(Run, numeric_id)
                finished = run.status == "done"
                outcome = run.outcome
                queued_offline = OFFLINE and run.status == "queued"
            for event in events:
                last_sequence = event.sequence
                last_sent = time.monotonic()
                yield _sse_payload("step", {
                    "sequence": event.sequence,
                    "step": event.step,
                    "message": event.message,
                    "payload": event.payload,
                    "timestamp": event.timestamp.isoformat(),
                })
            if (finished and not events) or queued_offline:
                yield _sse_payload("done", {"run_id": run_id, "outcome": outcome or "failed"})
                return
            if time.monotonic() - started > STREAM_MAX_SECONDS:
                yield _sse_payload("done", {"run_id": run_id, "outcome": outcome or "failed"})
                return
            if time.monotonic() - last_sent > STREAM_KEEPALIVE_SECONDS:
                last_sent = time.monotonic()
                yield ": keepalive\n\n"
            time.sleep(STREAM_POLL_SECONDS)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# Serve the plain HTML/CSS/JS frontend at /ui when the folder is present.
_frontend_dir = Path(__file__).resolve().parents[2] / "frontend"
if _frontend_dir.is_dir():
    app.mount("/ui", StaticFiles(directory=_frontend_dir, html=True), name="ui")
