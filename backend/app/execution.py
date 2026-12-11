"""T13: execute a Run's samples on the Selected model, with at most one Retry.

Only this step (and check_output, T14) calls the gateway at run time. The
decision path that precedes it reads stored evidence only (ADR 0002).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable, Protocol, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from .benchmark_runner import MODEL_MAX_TOKENS, REASONING_DISABLED_MODELS
from .models import (
    Benchmark,
    EvaluationRun,
    Model,
    PriceSnapshot,
    Run,
    RunCandidateDecision,
    RunExecution,
)
from .openrouter import GatewayResult

INPUT_PLACEHOLDER = "{{input}}"
DEFAULT_MAX_TOKENS = 512
# Relative + absolute slack: providers round reported costs.
COST_REL_TOLERANCE = Decimal("0.01")
COST_ABS_TOLERANCE = Decimal("0.000001")
_MILLION = Decimal(1_000_000)

Emit = Callable[[str, str, dict], None]


class Gateway(Protocol):
    def complete(self, model_id: str, messages: Sequence[dict], **kwargs) -> GatewayResult: ...

    def preferred_provider(self, model_id: str) -> str | None: ...


@dataclass
class ExecutionSummary:
    outcome: str  # completed | failed | infeasible
    retry_used: bool = False
    retry_trigger: str | None = None
    executions: list[RunExecution] = field(default_factory=list)
    cost_mismatches: list[int] = field(default_factory=list)  # sample indexes


def build_messages(template: str, sample: str) -> list[dict[str, str]]:
    """Fill `{{input}}`; if the template has no placeholder, append the sample."""
    if INPUT_PLACEHOLDER in template:
        content = template.replace(INPUT_PLACEHOLDER, sample)
    else:
        content = f"{template}\n{sample}"
    return [{"role": "user", "content": content}]


def compute_cost(
    snapshot: PriceSnapshot | None,
    input_tokens: int | None,
    output_tokens: int | None,
) -> Decimal | None:
    """Recorded tokens x the Price snapshot. Unknown is None, never zero."""
    if (
        snapshot is None
        or snapshot.input_price_per_mtok is None
        or snapshot.output_price_per_mtok is None
        or input_tokens is None
        or output_tokens is None
    ):
        return None
    return (
        snapshot.input_price_per_mtok * input_tokens
        + snapshot.output_price_per_mtok * output_tokens
    ) / _MILLION


def cost_crosscheck(computed: Decimal | None, reported: Decimal | None) -> str:
    """'match' | 'mismatch' | 'unavailable' (either side missing)."""
    if computed is None or reported is None:
        return "unavailable"
    allowed = max(COST_ABS_TOLERANCE, abs(reported) * COST_REL_TOLERANCE)
    return "match" if abs(computed - reported) <= allowed else "mismatch"


def _pinned_host(
    session: Session, gateway: Gateway, model: Model, benchmark_ids: list[int]
) -> str | None:
    """Prefer the host the stored evidence was measured on."""
    host = session.scalar(
        select(EvaluationRun.pinned_host)
        .where(
            EvaluationRun.model_id == model.id,
            EvaluationRun.benchmark_id.in_(benchmark_ids),
            EvaluationRun.pinned_host.is_not(None),
        )
        .order_by(EvaluationRun.id.desc())
        .limit(1)
    )
    return host or gateway.preferred_provider(model.openrouter_id)


def _call(
    session: Session,
    gateway: Gateway,
    run: Run,
    decision: RunCandidateDecision,
    model: Model,
    host: str | None,
    attempt: int,
    sample_index: int,
) -> RunExecution:
    result = gateway.complete(
        model.openrouter_id,
        build_messages(run.workload_template, run.sample_inputs[sample_index]),
        max_tokens=MODEL_MAX_TOKENS.get(model.openrouter_id, DEFAULT_MAX_TOKENS),
        provider_order=[host] if host else None,
        reasoning_enabled=False if model.openrouter_id in REASONING_DISABLED_MODELS else None,
    )
    # Cost uses the Price snapshot the decision recorded, so a run is explainable later.
    snapshot = (
        session.get(PriceSnapshot, decision.price_snapshot_id)
        if decision.price_snapshot_id is not None
        else None
    )
    row = RunExecution(
        run_id=run.id,
        attempt=attempt,
        model_id=model.id,
        sample_index=sample_index,
        outcome=result.outcome,
        output=result.output,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        latency_ms=result.latency_ms,
        computed_cost=compute_cost(snapshot, result.input_tokens, result.output_tokens),
        provider_reported_cost=result.provider_reported_cost,
        served_host=result.served_host,
        constraint_violations=[],  # T14
    )
    session.add(row)
    session.flush()
    return row


def execute_run(
    session: Session,
    gateway: Gateway,
    run: Run,
    *,
    emit: Emit | None = None,
) -> ExecutionSummary:
    """Run every sample on the Selected model; one Retry per Run, not per sample.

    On a Hard failure or Unavailable outcome the failed sample and all
    not-yet-run samples move to the next-ranked eligible Candidate. Completed
    samples keep their results. A second failure ends the Run as `failed`.
    Constraints are never relaxed: only candidates that passed the filter run.
    """
    if run.id is None:
        raise ValueError("Run must be persisted before execution")
    if run.status == "done" or session.scalar(
        select(RunExecution.id).where(RunExecution.run_id == run.id).limit(1)
    ):
        raise ValueError(f"Run {run.id} has already been executed")

    def say(step: str, message: str, payload: dict | None = None) -> None:
        if emit is not None:
            emit(step, message, payload or {})

    ranked = list(
        session.scalars(
            select(RunCandidateDecision)
            .where(RunCandidateDecision.run_id == run.id, RunCandidateDecision.eligible.is_(True))
            .order_by(RunCandidateDecision.rank)
        )
    )
    summary = ExecutionSummary(outcome="infeasible")
    if not ranked:
        run.outcome = "infeasible"
        run.selected_model_id = None
        run.status = "done"
        say("execute", "No eligible candidate; execution skipped (infeasible).")
        session.flush()
        return summary

    run.status = "running"
    run.selected_model_id = ranked[0].model_id
    benchmark_ids = list(
        session.scalars(select(Benchmark.id).where(Benchmark.task_type_id == run.task_type_id))
    )

    position = 0  # index into `ranked`
    attempt = 1
    host_cache: dict[int, str | None] = {}

    def current() -> tuple[RunCandidateDecision, Model, str | None]:
        decision = ranked[position]
        model = session.get(Model, decision.model_id)
        if decision.model_id not in host_cache:
            host_cache[decision.model_id] = _pinned_host(session, gateway, model, benchmark_ids)
        return decision, model, host_cache[decision.model_id]

    decision, model, host = current()
    say("execute", f"Running {len(run.sample_inputs)} samples on {model.display_name}.",
        {"model_id": model.id, "attempt": attempt})

    failed = False
    for index in range(len(run.sample_inputs)):
        row = _call(session, gateway, run, decision, model, host, attempt, index)
        summary.executions.append(row)

        if row.outcome != "success":
            trigger = row.outcome  # hard_failure | unavailable_rate_limit | unavailable_call_error
            can_retry = not run.retry_used and position + 1 < len(ranked)
            say("execute", f"Sample {index} failed on {model.display_name}: {trigger}.",
                {"model_id": model.id, "sample_index": index, "outcome": trigger})
            if not can_retry:
                failed = True
                break
            run.retry_used = True
            run.retry_trigger = trigger
            position += 1
            attempt = 2
            decision, model, host = current()
            say("execute", f"Retry: moving sample {index} onward to {model.display_name}.",
                {"model_id": model.id, "trigger": trigger})
            row = _call(session, gateway, run, decision, model, host, attempt, index)
            summary.executions.append(row)
            if row.outcome != "success":
                failed = True
                say("execute", f"Retry model also failed on sample {index}: {row.outcome}.",
                    {"model_id": model.id, "sample_index": index, "outcome": row.outcome})
                break

        if cost_crosscheck(row.computed_cost, row.provider_reported_cost) == "mismatch":
            summary.cost_mismatches.append(index)
            say("execute", f"Cost cross-check mismatch on sample {index}.",
                {"computed": str(row.computed_cost), "reported": str(row.provider_reported_cost)})

    run.outcome = "failed" if failed else "completed"
    run.status = "done"
    summary.outcome = run.outcome
    summary.retry_used = run.retry_used
    summary.retry_trigger = run.retry_trigger
    session.flush()
    return summary
