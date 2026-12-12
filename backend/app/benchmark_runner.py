from __future__ import annotations

import argparse
import os
import time
from datetime import datetime, timezone
from decimal import Decimal
from math import ceil
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .benchmarks import seed_benchmarks
from .db import SessionLocal, engine, ensure_schema
from .models import (
    Benchmark,
    BenchmarkCase,
    CaseResult,
    EvaluationRun,
    EvidenceSummary,
    Model,
    TaskType,
)
from .openrouter import GatewayResult, OpenRouterClient
from .registry import latest_price_snapshot, seed_registry
from .scoring import (
    candidate_messages,
    exact_match_score,
    field_f1_score,
    judge_messages,
    parse_judge_score,
)
from .seed import seed_task_types

MAX_BACKOFF_SECONDS = 60
# These models can spend the whole completion budget on reasoning and return no answer text.
REASONING_DISABLED_MODELS = frozenset({"nousresearch/hermes-4-405b"})
MODEL_MAX_TOKENS = {
    "meta/muse-ember-1.1:free": 8192,
    "recursive/flint-v1.1:free": 4096,
}


def _computed_cost(
    session: Session,
    model_id: int,
    input_tokens: int | None,
    output_tokens: int | None,
) -> Decimal | None:
    if input_tokens is None or output_tokens is None:
        return None
    snapshot = latest_price_snapshot(session, model_id)
    if snapshot is None or snapshot.input_price_per_mtok is None or snapshot.output_price_per_mtok is None:
        return None
    total = (
        snapshot.input_price_per_mtok * input_tokens
        + snapshot.output_price_per_mtok * output_tokens
    ) / Decimal(1_000_000)
    return total


def _save_candidate_call(
    session: Session,
    result: CaseResult,
    model_id: int,
    gateway: GatewayResult,
) -> None:
    result.output = gateway.output
    result.input_tokens = gateway.input_tokens
    result.output_tokens = gateway.output_tokens
    result.latency_ms = gateway.latency_ms
    result.computed_cost = _computed_cost(
        session, model_id, gateway.input_tokens, gateway.output_tokens
    )
    result.provider_reported_cost = gateway.provider_reported_cost
    result.served_host = gateway.served_host


def _save_judge_call(
    session: Session,
    result: CaseResult,
    judge_model_id: int,
    gateway: GatewayResult,
) -> None:
    result.judge_output = gateway.output
    result.judge_model_id = judge_model_id
    result.judge_input_tokens = gateway.input_tokens
    result.judge_output_tokens = gateway.output_tokens
    result.judge_latency_ms = gateway.latency_ms
    result.judge_computed_cost = _computed_cost(
        session, judge_model_id, gateway.input_tokens, gateway.output_tokens
    )
    result.judge_provider_reported_cost = gateway.provider_reported_cost
    result.judge_served_host = gateway.served_host


def _candidate_provider(
    gateway: OpenRouterClient,
    evaluation: EvaluationRun,
    model: Model,
) -> str | None:
    if evaluation.pinned_host:
        return evaluation.pinned_host
    provider = gateway.preferred_provider(model.openrouter_id)
    evaluation.pinned_host = provider
    return provider


def _latest_case_result(
    session: Session,
    evaluation_run_id: int,
    case_id: int,
) -> CaseResult | None:
    return session.scalar(
        select(CaseResult)
        .where(
            CaseResult.evaluation_run_id == evaluation_run_id,
            CaseResult.case_id == case_id,
        )
        .order_by(CaseResult.attempt_number.desc())
        .limit(1)
    )


def _record_judge_score(
    session: Session,
    gateway: OpenRouterClient,
    result: CaseResult,
    benchmark: Benchmark,
    case: BenchmarkCase,
    judge: Model,
    provider: str | None,
) -> None:
    result.judge_model_id = judge.id
    result.outcome = "unavailable_call_error"
    result.error_detail = "Judge evaluation pending"
    session.commit()

    judge_result = gateway.complete(
        judge.openrouter_id,
        judge_messages(benchmark.rubric_text or "", case.input, result.output or ""),
        max_tokens=8,
        provider_order=[provider] if provider else None,
        reasoning_enabled=False,
    )
    _save_judge_call(session, result, judge.id, judge_result)
    if judge_result.outcome != "success":
        result.outcome = (
            "unavailable_call_error"
            if judge_result.outcome == "hard_failure"
            else judge_result.outcome
        )
        result.error_detail = judge_result.error_detail
        session.commit()
        return
    try:
        result.score = parse_judge_score(judge_result.output or "")
    except ValueError as exc:
        result.outcome = "unavailable_call_error"
        result.error_detail = str(exc)
    else:
        result.outcome = "scored"
        result.error_detail = None
    session.commit()


def _update_case_count(session: Session, evaluation: EvaluationRun) -> None:
    latest_by_case: dict[int, CaseResult] = {}
    rows = session.scalars(
        select(CaseResult)
        .where(CaseResult.evaluation_run_id == evaluation.id)
        .order_by(CaseResult.attempt_number)
    )
    for row in rows:
        latest_by_case[row.case_id] = row
    evaluation.cases_scored = sum(
        row.outcome in ("scored", "hard_failure") for row in latest_by_case.values()
    )


def _rebuild_evidence(session: Session, evaluation: EvaluationRun) -> None:
    rows = list(
        session.scalars(
            select(CaseResult)
            .where(CaseResult.evaluation_run_id == evaluation.id)
            .order_by(CaseResult.attempt_number)
        )
    )
    latest_by_case: dict[int, CaseResult] = {}
    for row in rows:
        latest_by_case[row.case_id] = row
    terminal = [
        row for row in latest_by_case.values()
        if row.outcome in ("scored", "hard_failure")
    ]
    if not terminal:
        return

    scores = [
        row.score if row.outcome == "scored" and row.score is not None else Decimal(0)
        for row in terminal
    ]
    latencies = sorted(
        row.latency_ms for row in terminal if row.latency_ms is not None
    )
    p95_latency = latencies[max(0, ceil(0.95 * len(latencies)) - 1)] if latencies else None
    input_counts = [row.input_tokens for row in terminal if row.input_tokens is not None]
    output_counts = [row.output_tokens for row in terminal if row.output_tokens is not None]
    summary = session.scalar(
        select(EvidenceSummary).where(
            EvidenceSummary.model_id == evaluation.model_id,
            EvidenceSummary.benchmark_id == evaluation.benchmark_id,
        )
    )
    if summary is None:
        summary = EvidenceSummary(
            model_id=evaluation.model_id,
            benchmark_id=evaluation.benchmark_id,
            cases_scored=0,
            evidence_label="live",
        )
        session.add(summary)
    summary.quality_score = sum(scores, Decimal(0)) / len(scores)
    summary.cases_scored = len(terminal)
    summary.p95_latency_ms = p95_latency
    summary.mean_input_tokens = (
        Decimal(sum(input_counts)) / len(input_counts) if input_counts else None
    )
    summary.mean_output_tokens = (
        Decimal(sum(output_counts)) / len(output_counts) if output_counts else None
    )
    summary.evidence_label = "live"
    summary.computed_at = datetime.now(timezone.utc)
    session.commit()


def run_evaluation(
    session: Session,
    gateway: OpenRouterClient,
    evaluation_run_id: int,
    *,
    max_attempts_per_case: int = 2,
    backoff_seconds: float = 1,
    sleep: Callable[[float], None] = time.sleep,
) -> EvaluationRun:
    if max_attempts_per_case < 1:
        raise ValueError("max_attempts_per_case must be at least one")
    if backoff_seconds < 0:
        raise ValueError("backoff_seconds cannot be negative")

    evaluation = session.get(EvaluationRun, evaluation_run_id)
    if evaluation is None:
        raise ValueError(f"EvaluationRun {evaluation_run_id} does not exist")
    if evaluation.status == "done":
        return evaluation

    benchmark = session.get(Benchmark, evaluation.benchmark_id)
    model = session.get(Model, evaluation.model_id)
    if benchmark is None or model is None:
        raise ValueError("Evaluation run references a missing benchmark or model")
    task = session.get(TaskType, benchmark.task_type_id)
    if task is None:
        raise ValueError("Benchmark references a missing task type")
    judge = session.get(Model, benchmark.judge_model_id) if benchmark.judge_model_id else None
    scorer_kind = task.scorer_kind
    if scorer_kind not in ("exact_match", "field_f1", "judge_rubric"):
        raise ValueError(f"Unsupported scorer kind: {scorer_kind}")
    if scorer_kind == "judge_rubric" and (
        judge is None or judge.enabled or not benchmark.rubric_text
    ):
        raise ValueError("Rubric benchmark requires a registered judge-only model and rubric")

    cases = list(
        session.scalars(
            select(BenchmarkCase)
            .where(BenchmarkCase.benchmark_id == benchmark.id)
            .order_by(BenchmarkCase.id)
        )
    )
    evaluation.cases_planned = len(cases)
    evaluation.status = "running"
    if evaluation.started_at is None:
        evaluation.started_at = datetime.now(timezone.utc)
    session.commit()

    candidate_provider = _candidate_provider(gateway, evaluation, model)
    judge_provider = gateway.preferred_provider(judge.openrouter_id) if judge else None
    session.commit()

    for case in cases:
        prior = _latest_case_result(session, evaluation.id, case.id)
        if prior and prior.outcome in ("scored", "hard_failure"):
            continue

        if scorer_kind == "judge_rubric" and prior and prior.output:
            _record_judge_score(
                session, gateway, prior, benchmark, case, judge, judge_provider
            )
            if prior.outcome != "scored":
                evaluation.status = "paused"
                _update_case_count(session, evaluation)
                session.commit()
                return evaluation
            continue

        next_attempt = (prior.attempt_number + 1) if prior else 1
        for retry_index in range(max_attempts_per_case):
            candidate_result = gateway.complete(
                model.openrouter_id,
                candidate_messages(task.name, case.input),
                max_tokens=MODEL_MAX_TOKENS.get(model.openrouter_id, 512),
                provider_order=[candidate_provider] if candidate_provider else None,
                reasoning_enabled=(
                    False if model.openrouter_id in REASONING_DISABLED_MODELS else None
                ),
            )
            result = CaseResult(
                evaluation_run_id=evaluation.id,
                case_id=case.id,
                attempt_number=next_attempt + retry_index,
                outcome=candidate_result.outcome,
                error_detail=candidate_result.error_detail,
            )
            _save_candidate_call(session, result, model.id, candidate_result)
            session.add(result)
            session.flush()

            if candidate_result.outcome == "hard_failure":
                result.outcome = "hard_failure"
                session.commit()
                break
            if candidate_result.outcome != "success":
                session.commit()
                if retry_index + 1 < max_attempts_per_case:
                    sleep(min(backoff_seconds * (2**retry_index), MAX_BACKOFF_SECONDS))
                    continue
                evaluation.status = "paused"
                _update_case_count(session, evaluation)
                session.commit()
                return evaluation

            if scorer_kind in ("exact_match", "field_f1"):
                if case.reference is None:
                    raise ValueError(f"Case {case.id} has no reference")
                scorer = (
                    exact_match_score
                    if scorer_kind == "exact_match"
                    else field_f1_score
                )
                result.score = scorer(candidate_result.output or "", case.reference)
                result.outcome = "scored"
                result.error_detail = None
                session.commit()
                break

            _record_judge_score(
                session, gateway, result, benchmark, case, judge, judge_provider
            )
            if result.outcome != "scored":
                evaluation.status = "paused"
                _update_case_count(session, evaluation)
                session.commit()
                return evaluation
            break
        _update_case_count(session, evaluation)
        session.commit()

    evaluation.status = "done"
    evaluation.finished_at = datetime.now(timezone.utc)
    _update_case_count(session, evaluation)
    session.commit()
    _rebuild_evidence(session, evaluation)
    return evaluation


def _latest_benchmarks(session: Session) -> list[Benchmark]:
    latest: dict[int, Benchmark] = {}
    rows = session.scalars(
        select(Benchmark).order_by(Benchmark.task_type_id, Benchmark.version, Benchmark.id)
    )
    for row in rows:
        latest[row.task_type_id] = row
    return list(latest.values())


def run_full_benchmarks(
    session: Session,
    gateway: OpenRouterClient,
    *,
    max_attempts_per_case: int = 2,
    backoff_seconds: float = 1,
    sleep: Callable[[float], None] = time.sleep,
) -> list[EvaluationRun]:
    candidates = list(
        session.scalars(select(Model).where(Model.enabled.is_(True)).order_by(Model.id))
    )
    benchmarks = _latest_benchmarks(session)
    results: list[EvaluationRun] = []
    for benchmark in benchmarks:
        task = session.get(TaskType, benchmark.task_type_id)
        if task is None:
            raise ValueError(f"Benchmark {benchmark.id} references a missing task type")
        for model in candidates:
            if task.name not in model.supported_task_types:
                continue
            evaluation = session.scalar(
                select(EvaluationRun)
                .where(
                    EvaluationRun.model_id == model.id,
                    EvaluationRun.benchmark_id == benchmark.id,
                    EvaluationRun.status.in_(("queued", "running", "paused")),
                )
                .order_by(EvaluationRun.id.desc())
                .limit(1)
            )
            if evaluation is None:
                evaluation = session.scalar(
                    select(EvaluationRun)
                    .where(
                        EvaluationRun.model_id == model.id,
                        EvaluationRun.benchmark_id == benchmark.id,
                        EvaluationRun.status == "done",
                    )
                    .order_by(EvaluationRun.id.desc())
                    .limit(1)
                )
                if evaluation is not None:
                    results.append(evaluation)
                    continue
                case_count = session.scalar(
                    select(Benchmark.case_count).where(Benchmark.id == benchmark.id)
                )
                evaluation = EvaluationRun(
                    model_id=model.id,
                    benchmark_id=benchmark.id,
                    cases_planned=case_count or 0,
                    cases_scored=0,
                    status="queued",
                )
                session.add(evaluation)
                session.commit()
            completed = run_evaluation(
                session,
                gateway,
                evaluation.id,
                max_attempts_per_case=max_attempts_per_case,
                backoff_seconds=backoff_seconds,
                sleep=sleep,
            )
            results.append(completed)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Run resumable OpenRouter benchmarks")
    parser.add_argument("--max-attempts-per-case", type=int, default=2)
    parser.add_argument("--backoff-seconds", type=float, default=1)
    args = parser.parse_args()
    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        raise SystemExit("Set OPENROUTER_API_KEY in the process environment")

    ensure_schema(engine)
    with SessionLocal() as session, OpenRouterClient(api_key) as gateway:
        seed_registry(session)
        seed_task_types(session)
        seed_benchmarks(session)
        quota = gateway.get_free_model_quota()
        print(
            "OpenRouter free-model requests: "
            f"{quota.used}/{quota.limit} used; {quota.remaining} remaining"
        )
        missing_ids = gateway.verify_registry_ids(session)
        if missing_ids:
            raise SystemExit(
                "OpenRouter /models is missing registry IDs: " + ", ".join(missing_ids)
            )
        print("All seeded registry model IDs are present in OpenRouter /models")
        runs = run_full_benchmarks(
            session,
            gateway,
            max_attempts_per_case=args.max_attempts_per_case,
            backoff_seconds=args.backoff_seconds,
        )
        for run in runs:
            print(
                f"evaluation_run={run.id} model_id={run.model_id} "
                f"benchmark_id={run.benchmark_id} status={run.status} "
                f"cases_scored={run.cases_scored}/{run.cases_planned}"
            )


if __name__ == "__main__":
    main()
