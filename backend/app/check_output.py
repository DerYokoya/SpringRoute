"""T14: post-execution check. Everything here is advisory.

- `constraint_violations`: observed cost/latency above the user's caps, stored
  as facts. They never trigger a Retry.
- Judge Warning: a low rubric score on a sample output sets `warning` and
  nothing else. It never changes outcome, retry state or Run status.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable, Protocol, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from .execution import compute_cost
from .models import Benchmark, Model, PriceSnapshot, Run, RunExecution
from .openrouter import GatewayResult
from .scoring import judge_messages, parse_judge_score

LOW_SCORE_THRESHOLD = Decimal("0.5")  # rubric 0-2 of 4: "misses an important fact or action"
UNAVAILABLE_PREFIX = "check_unavailable: "
Emit = Callable[[str, str, dict], None]


class JudgeGateway(Protocol):
    def complete(self, model_id: str, messages: Sequence[dict], **kwargs) -> GatewayResult: ...


@dataclass
class CheckSummary:
    scope: str  # none | all | representative
    judged_samples: list[int] = field(default_factory=list)
    warned_samples: list[int] = field(default_factory=list)
    unavailable_samples: list[int] = field(default_factory=list)
    violation_samples: list[int] = field(default_factory=list)
    judge_cost: Decimal | None = None  # not part of the selected model's cost
    reason: str | None = None


def record_constraint_violations(session: Session, run: Run) -> list[int]:
    """Flag rows whose observed cost/latency exceed the caps; returns sample indexes.

    A row is evaluated on the cumulative cost and latency of its sample up to
    and including that row, so a retried sample's final row carries the failed
    attempt's time and money too. Unknown cost is never counted as zero and is
    never a violation.
    """
    rows = session.scalars(
        select(RunExecution)
        .where(RunExecution.run_id == run.id)
        .order_by(RunExecution.sample_index, RunExecution.attempt, RunExecution.id)
    ).all()
    flagged: set[int] = set()
    running: dict[int, tuple[int, Decimal | None]] = {}
    for row in rows:
        latency_so_far, cost_so_far = running.get(row.sample_index, (0, Decimal(0)))
        latency_so_far += row.latency_ms or 0
        cost_so_far = (
            cost_so_far + row.computed_cost
            if cost_so_far is not None and row.computed_cost is not None
            else None
        )
        running[row.sample_index] = (latency_so_far, cost_so_far)

        violations: list[str] = []
        if run.max_cost_per_request is not None and cost_so_far is not None and cost_so_far > run.max_cost_per_request:
            violations.append("cost_above_max")
        if run.max_latency_ms is not None and latency_so_far > run.max_latency_ms:
            violations.append("latency_above_max")
        row.constraint_violations = violations
        if violations:
            flagged.add(row.sample_index)
    session.flush()
    return sorted(flagged)


def _representative(rows: list[RunExecution]) -> RunExecution:
    """Median-length output; ties go to the lowest sample index."""
    ordered = sorted(rows, key=lambda r: (len(r.output or ""), r.sample_index))
    return ordered[(len(ordered) - 1) // 2]


def check_outputs(
    session: Session,
    gateway: JudgeGateway,
    run: Run,
    *,
    emit: Callable[[str, str, dict], None] | None = None,
) -> CheckSummary:
    def say(message: str, payload: dict | None = None) -> None:
        if emit is not None:
            emit("check_output", message, payload or {})

    rows = session.scalars(
        select(RunExecution).where(RunExecution.run_id == run.id).order_by(RunExecution.id)
    ).all()
    if any(r.judge_score is not None or r.warning is not None for r in rows):
        raise ValueError(f"Run {run.id} has already been checked")

    summary = CheckSummary(scope="none")
    summary.violation_samples = record_constraint_violations(session, run)
    if summary.violation_samples:
        say("Observed cost or latency above a cap (recorded, no Retry).",
            {"samples": summary.violation_samples})

    successes = [r for r in rows if r.outcome == "success" and r.output]
    benchmark = session.scalar(
        select(Benchmark)
        .where(
            Benchmark.task_type_id == run.task_type_id,
            Benchmark.rubric_text.is_not(None),
            Benchmark.judge_model_id.is_not(None),
        )
        .order_by(Benchmark.version.desc())
        .limit(1)
    )
    if benchmark is None:
        summary.reason = "no rubric judge for this task type"
        say("No sanity check for this task type.")
        return summary
    if not successes:
        summary.reason = "no successful outputs to check"
        return summary
    judge = session.get(Model, benchmark.judge_model_id)
    if judge is None:
        summary.reason = "judge model missing"
        return summary

    if judge.is_free:
        targets, summary.scope = successes, "all"
    else:
        targets, summary.scope = [_representative(successes)], "representative"
    say(f"Checking {len(targets)} of {len(successes)} outputs with {judge.display_name}.",
        {"scope": summary.scope})

    snapshot = session.scalar(
        select(PriceSnapshot)
        .where(PriceSnapshot.model_id == judge.id)
        .order_by(PriceSnapshot.captured_at.desc(), PriceSnapshot.id.desc())
        .limit(1)
    )
    total_cost: Decimal | None = Decimal(0)
    for row in targets:
        result = gateway.complete(
            judge.openrouter_id,
            judge_messages(benchmark.rubric_text, run.sample_inputs[row.sample_index], row.output),
            max_tokens=8,
            reasoning_enabled=False,
        )
        cost = compute_cost(snapshot, result.input_tokens, result.output_tokens)
        total_cost = total_cost + cost if total_cost is not None and cost is not None else None

        if result.outcome != "success":
            row.warning = f"{UNAVAILABLE_PREFIX}judge call {result.outcome}"
            summary.unavailable_samples.append(row.sample_index)
            continue
        try:
            score = parse_judge_score(result.output or "")
        except ValueError as exc:
            row.warning = f"{UNAVAILABLE_PREFIX}{exc}"
            summary.unavailable_samples.append(row.sample_index)
            continue
        row.judge_score = score
        summary.judged_samples.append(row.sample_index)
        if score <= LOW_SCORE_THRESHOLD:
            row.warning = (
                f"Low judge score {score} (warning at {LOW_SCORE_THRESHOLD} or below); "
                "an estimate, not a Retry trigger."
            )
            summary.warned_samples.append(row.sample_index)
            say(f"Warning on sample {row.sample_index}: judge score {score}.",
                {"sample_index": row.sample_index, "score": str(score)})
    summary.judge_cost = total_cost
    session.flush()
    return summary
