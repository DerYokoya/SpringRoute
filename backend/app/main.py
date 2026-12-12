from __future__ import annotations

import json
from decimal import Decimal
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .benchmarks import seed_benchmarks
from .config import OFFLINE, OPENROUTER_API_KEY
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
from .pipeline import run_pipeline
from .registry import latest_price_snapshot, seed_registry
from .report import build_report
from .seed import seed_task_types


app = FastAPI(title="SpringRoute", version="1.0.0")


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

    @model_validator(mode="after")
    def validate_samples(self) -> "RunRequest":
        if any(not sample.strip() for sample in self.sample_inputs):
            raise ValueError("sample_inputs cannot contain blank samples")
        if self.allow_list is not None and any(not model_id.strip() for model_id in self.allow_list):
            raise ValueError("allow_list cannot contain blank model ids")
        return self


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
    ensure_schema()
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
def create_run(request: RunRequest, session: Session = Depends(get_session)):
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

    if OFFLINE:
        return {
            "run_id": f"run_{run.id}",
            "status": "queued",
            "stream_url": f"/runs/run_{run.id}/stream",
            "offline": True,
        }

    gateway = OpenRouterClient(OPENROUTER_API_KEY)
    try:
        run_pipeline(session, gateway, run)
    finally:
        gateway.close()

    return {
        "run_id": f"run_{run.id}",
        "status": run.status,
        "stream_url": f"/runs/run_{run.id}/stream",
    }


def _parse_run_id(run_id: str) -> int:
    prefix = "run_"
    if not run_id.startswith(prefix):
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        return int(run_id[len(prefix):])
    except ValueError:
        raise HTTPException(status_code=404, detail="Run not found")


@app.get("/runs/{run_id}")
def get_run(run_id: str, session: Session = Depends(get_session)):
    run = session.get(Run, _parse_run_id(run_id))
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    if run.report is not None:
        return run.report
    return build_report(session, run)


@app.get("/runs/{run_id}/stream")
def stream_run(run_id: str, session: Session = Depends(get_session)):
    numeric_id = _parse_run_id(run_id)
    run = session.get(Run, numeric_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")

    events = list(
        session.scalars(
            select(RunEvent)
            .where(RunEvent.run_id == numeric_id)
            .order_by(RunEvent.sequence)
        )
    )

    def generate():
        for event in events:
            yield _sse_payload("step", {
                "sequence": event.sequence,
                "step": event.step,
                "message": event.message,
                "payload": event.payload,
                "timestamp": event.timestamp.isoformat(),
            })
        yield _sse_payload("done", {
            "run_id": run_id,
            "outcome": run.outcome,
        })

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
