"""SpringRoute schema (SPEC.md section 4). Portable column kinds only.
Null means unknown, never zero."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (JSON, Boolean, DateTime, ForeignKey, Index, Integer,
                        Numeric, String, Text, text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


def _dec(p=20, s=10):
    return Numeric(p, s, asdecimal=True)


# ---------------- Registry ----------------
class Model(Base):
    __tablename__ = "models"
    openrouter_id: Mapped[str] = mapped_column(String, unique=True)
    display_name: Mapped[str] = mapped_column(String)
    maker: Mapped[str] = mapped_column(String)
    size_class: Mapped[str | None] = mapped_column(String, nullable=True)  # small|medium|large
    active_parameters_b: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    size_known: Mapped[bool] = mapped_column(Boolean, default=False)
    is_free: Mapped[bool] = mapped_column(Boolean, default=False)
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    supported_task_types: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    is_baseline: Mapped[bool] = mapped_column(Boolean, default=False)

    # Invariant 1 (partial): at most one baseline row. "Exactly one enabled" is
    # checked by app.invariants.check_single_baseline.
    __table_args__ = (
        Index("uq_single_baseline", "is_baseline", unique=True,
              sqlite_where=text("is_baseline = 1"),
              postgresql_where=text("is_baseline")),
    )


class PriceSnapshot(Base):  # append-only; readers use the latest row per model
    __tablename__ = "price_snapshots"
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id"))
    input_price_per_mtok: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    output_price_per_mtok: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    source: Mapped[str] = mapped_column(String)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# ---------------- Benchmarks and Evidence ----------------
class TaskType(Base):
    __tablename__ = "task_types"
    name: Mapped[str] = mapped_column(String, unique=True)
    scorer_kind: Mapped[str] = mapped_column(String)  # exact_match|field_f1|judge_rubric
    description: Mapped[str] = mapped_column(Text)


class Benchmark(Base):  # versioned; a new version never edits an old one
    __tablename__ = "benchmarks"
    task_type_id: Mapped[int] = mapped_column(ForeignKey("task_types.id"))
    version: Mapped[int] = mapped_column(Integer)
    case_count: Mapped[int] = mapped_column(Integer)
    rubric_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    judge_model_id: Mapped[int | None] = mapped_column(ForeignKey("models.id"), nullable=True)
    origin_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (Index("uq_benchmark_version", "task_type_id", "version", unique=True),)


class BenchmarkCase(Base):
    __tablename__ = "benchmark_cases"
    benchmark_id: Mapped[int] = mapped_column(ForeignKey("benchmarks.id"))
    input: Mapped[str] = mapped_column(Text)
    reference: Mapped[str | None] = mapped_column(Text, nullable=True)
    difficulty_tag: Mapped[str] = mapped_column(String)  # easy|hard|ambiguous|long|noisy
    spot_checked: Mapped[bool] = mapped_column(Boolean, default=False)


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id"))
    benchmark_id: Mapped[int] = mapped_column(ForeignKey("benchmarks.id"))
    pinned_host: Mapped[str | None] = mapped_column(String, nullable=True)
    region: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cases_planned: Mapped[int] = mapped_column(Integer)
    cases_scored: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String, default="queued")  # queued|running|paused|done


class CaseResult(Base):
    __tablename__ = "case_results"
    evaluation_run_id: Mapped[int] = mapped_column(ForeignKey("evaluation_runs.id"))
    case_id: Mapped[int] = mapped_column(ForeignKey("benchmark_cases.id"))
    attempt_number: Mapped[int] = mapped_column(Integer, default=1)
    outcome: Mapped[str] = mapped_column(String)  # scored|hard_failure|unavailable_rate_limit|unavailable_call_error
    score: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)  # null unless scored
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    computed_cost: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    provider_reported_cost: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    served_host: Mapped[str | None] = mapped_column(String, nullable=True)
    judge_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    judge_model_id: Mapped[int | None] = mapped_column(ForeignKey("models.id"), nullable=True)
    judge_input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    judge_output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    judge_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    judge_computed_cost: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    judge_provider_reported_cost: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    judge_served_host: Mapped[str | None] = mapped_column(String, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (
        Index("ix_case_results_run_outcome", "evaluation_run_id", "outcome"),
        Index(
            "uq_case_result_attempt",
            "evaluation_run_id",
            "case_id",
            "attempt_number",
            unique=True,
        ),
    )


class EvidenceSummary(Base):  # derived; rebuilt, never hand-edited
    __tablename__ = "evidence_summaries"
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id"))
    benchmark_id: Mapped[int] = mapped_column(ForeignKey("benchmarks.id"))
    quality_score: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    cases_scored: Mapped[int] = mapped_column(Integer)
    p95_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mean_input_tokens: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    mean_output_tokens: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    evidence_label: Mapped[str] = mapped_column(String, default="cached")  # cached|live
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


# ---------------- Runs ----------------
class Run(Base):
    __tablename__ = "runs"
    task_type_id: Mapped[int] = mapped_column(ForeignKey("task_types.id"))
    workload_template: Mapped[str] = mapped_column(Text)
    sample_inputs: Mapped[list] = mapped_column(JSON)
    min_quality: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    max_cost_per_request: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    max_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    preference: Mapped[str] = mapped_column(String)  # cost_first|latency_first|energy_first
    allow_list: Mapped[list | None] = mapped_column(JSON, nullable=True)  # null = Auto
    baseline_model_id: Mapped[int | None] = mapped_column(ForeignKey("models.id"), nullable=True)
    baseline_price_snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("price_snapshots.id"), nullable=True)
    status: Mapped[str] = mapped_column(String, default="queued")  # queued|running|done
    outcome: Mapped[str | None] = mapped_column(String, nullable=True)  # completed|infeasible|failed
    selected_model_id: Mapped[int | None] = mapped_column(ForeignKey("models.id"), nullable=True)
    retry_used: Mapped[bool] = mapped_column(Boolean, default=False)
    retry_trigger: Mapped[str | None] = mapped_column(String, nullable=True)
    energy_assumptions: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    report: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class RunCandidateDecision(Base):
    __tablename__ = "run_candidate_decisions"
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id"))
    price_snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("price_snapshots.id"), nullable=True)
    eligible: Mapped[bool] = mapped_column(Boolean)
    rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exclusion_reasons: Mapped[list] = mapped_column(JSON, default=list)
    quality_score: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    cases_scored: Mapped[int | None] = mapped_column(Integer, nullable=True)
    p95_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_cost_per_request: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    energy_index: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    evidence_label: Mapped[str | None] = mapped_column(String, nullable=True)


class RunExecution(Base):
    __tablename__ = "run_executions"
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    attempt: Mapped[int] = mapped_column(Integer)  # 1 or 2
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id"))
    sample_index: Mapped[int] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(String)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    computed_cost: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    provider_reported_cost: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    served_host: Mapped[str | None] = mapped_column(String, nullable=True)
    judge_score: Mapped[Decimal | None] = mapped_column(_dec(), nullable=True)
    warning: Mapped[str | None] = mapped_column(Text, nullable=True)
    constraint_violations: Mapped[list] = mapped_column(JSON, default=list)


class RunEvent(Base):
    __tablename__ = "run_events"
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    sequence: Mapped[int] = mapped_column(Integer)
    step: Mapped[str] = mapped_column(String)
    message: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    __table_args__ = (Index("ix_run_events_run_seq", "run_id", "sequence"),)
