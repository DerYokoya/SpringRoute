from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.benchmarks import seed_benchmarks
from app.benchmark_runner import _computed_cost, run_evaluation, run_full_benchmarks
from app.models import (
    Base,
    Benchmark,
    BenchmarkCase,
    CaseResult,
    EvaluationRun,
    EvidenceSummary,
    Model,
    PriceSnapshot,
    TaskType,
)
from app.openrouter import GatewayResult
from app.registry import seed_registry
from app.seed import seed_task_types


class FakeGateway:
    def __init__(self, fail_first_candidate=False):
        self.fail_first_candidate = fail_first_candidate
        self.failed = False
        self.calls = []

    def preferred_provider(self, model_id):
        return "mock-provider"

    def complete(self, model_id, messages, **kwargs):
        self.calls.append((model_id, messages, kwargs))
        if (
            self.fail_first_candidate
            and not self.failed
            and not model_id.startswith("google/")
        ):
            self.failed = True
            return GatewayResult(
                outcome="unavailable_rate_limit",
                requested_model=model_id,
                latency_ms=20,
                status_code=429,
                error_detail="limited",
            )
        output = "4" if model_id.startswith("google/") else "billing"
        if messages[0]["content"].startswith("Summarize"):
            output = "A concise summary of the support issue."
        return GatewayResult(
            outcome="success",
            requested_model=model_id,
            output=output,
            served_model=model_id,
            served_host="Mock Provider",
            input_tokens=10,
            output_tokens=5,
            provider_reported_cost=Decimal(0),
            latency_ms=25,
            status_code=200,
        )


def _session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = Session(engine)
    seed_registry(session)
    seed_task_types(session)
    seed_benchmarks(session)
    return session


def _new_evaluation(session, task_name):
    benchmark = session.scalar(
        select(Benchmark)
        .join(TaskType, Benchmark.task_type_id == TaskType.id)
        .where(TaskType.name == task_name)
    )
    model = session.scalar(
        select(Model).where(Model.enabled.is_(True)).order_by(Model.id).limit(1)
    )
    evaluation = EvaluationRun(
        model_id=model.id,
        benchmark_id=benchmark.id,
        cases_planned=benchmark.case_count,
        cases_scored=0,
        status="queued",
    )
    session.add(evaluation)
    session.commit()
    return evaluation


def test_summarization_persists_candidate_and_judge_usage():
    session = _session()
    evaluation = _new_evaluation(session, "summarization")
    result = run_evaluation(
        session, FakeGateway(), evaluation.id, max_attempts_per_case=1
    )
    first_case = session.scalar(
        select(CaseResult)
        .where(CaseResult.evaluation_run_id == evaluation.id)
        .order_by(CaseResult.case_id)
        .limit(1)
    )
    assert result.status == "done"
    assert first_case.outcome == "scored"
    assert first_case.score == Decimal(1)
    assert first_case.input_tokens == 10
    assert first_case.judge_input_tokens == 10
    assert first_case.judge_model_id == session.scalar(
        select(Benchmark.judge_model_id).where(
            Benchmark.id == evaluation.benchmark_id
        )
    )
    assert first_case.served_host == "Mock Provider"
    assert first_case.judge_served_host == "Mock Provider"
    assert first_case.provider_reported_cost == Decimal(0)
    assert first_case.judge_provider_reported_cost == Decimal(0)


def test_resumed_summarization_records_each_case_judge_model():
    class PauseOnSecondJudge(FakeGateway):
        def __init__(self):
            super().__init__()
            self.judge_calls = 0

        def complete(self, model_id, messages, **kwargs):
            if model_id == "google/gemma-4-31b-it":
                self.judge_calls += 1
                if self.judge_calls == 2:
                    return GatewayResult(
                        outcome="unavailable_rate_limit",
                        requested_model=model_id,
                        status_code=429,
                        error_detail="limited",
                    )
            return super().complete(model_id, messages, **kwargs)

    session = _session()
    evaluation = _new_evaluation(session, "summarization")
    gateway = PauseOnSecondJudge()
    paused = run_evaluation(
        session, gateway, evaluation.id, max_attempts_per_case=1
    )
    assert paused.status == "paused"

    first_judge_id = session.scalar(
        select(Model.id).where(Model.openrouter_id == "google/gemma-4-31b-it")
    )
    failed_judge_result = session.scalar(
        select(CaseResult)
        .where(
            CaseResult.evaluation_run_id == evaluation.id,
            CaseResult.outcome == "unavailable_rate_limit",
        )
        .order_by(CaseResult.case_id)
    )
    assert failed_judge_result.judge_model_id == first_judge_id

    paid_judge = Model(
        openrouter_id="google/gemma-4-31b-it-replacement",
        display_name="Google: Gemma 4 31B",
        maker="Google",
        size_class="medium",
        active_parameters_b=Decimal("30.7"),
        size_known=True,
        is_free=False,
        context_window=262_144,
        supported_task_types=["summarization"],
        enabled=False,
        is_baseline=False,
    )
    session.add(paid_judge)
    session.flush()
    benchmark = session.get(Benchmark, evaluation.benchmark_id)
    benchmark.judge_model_id = paid_judge.id
    session.commit()

    resumed = run_evaluation(
        session, gateway, evaluation.id, max_attempts_per_case=1
    )
    results = list(
        session.scalars(
            select(CaseResult)
            .where(CaseResult.evaluation_run_id == evaluation.id)
            .order_by(CaseResult.case_id, CaseResult.attempt_number)
        )
    )
    latest_by_case = {}
    for result in results:
        latest_by_case[result.case_id] = result

    assert resumed.status == "done"
    assert latest_by_case[min(latest_by_case)].judge_model_id == first_judge_id
    assert all(
        result.judge_model_id == paid_judge.id
        for case_id, result in latest_by_case.items()
        if case_id != min(latest_by_case)
    )


def test_unavailable_case_is_resumed_without_losing_attempt_history():
    session = _session()
    evaluation = _new_evaluation(session, "classification")
    gateway = FakeGateway(fail_first_candidate=True)

    paused = run_evaluation(
        session,
        gateway,
        evaluation.id,
        max_attempts_per_case=1,
        sleep=lambda _: None,
    )
    assert paused.status == "paused"
    first_case = session.scalar(
        select(CaseResult)
        .where(CaseResult.evaluation_run_id == evaluation.id)
        .order_by(CaseResult.case_id)
        .limit(1)
    )
    assert first_case.outcome == "unavailable_rate_limit"
    assert first_case.attempt_number == 1

    completed = run_evaluation(
        session,
        gateway,
        evaluation.id,
        max_attempts_per_case=1,
        sleep=lambda _: None,
    )
    attempts = list(
        session.scalars(
            select(CaseResult)
            .where(
                CaseResult.evaluation_run_id == evaluation.id,
                CaseResult.case_id == first_case.case_id,
            )
            .order_by(CaseResult.attempt_number)
        )
    )
    assert completed.status == "done"
    assert [row.outcome for row in attempts] == [
        "unavailable_rate_limit",
        "scored",
    ]
    assert attempts[1].attempt_number == 2


@pytest.mark.parametrize(
    ("model_id", "max_tokens"),
    [
        ("meta/muse-ember-1.1:free", 8192),
        ("recursive/flint-v1.1:free", 4096),
    ],
)
def test_reasoning_models_keep_reasoning_enabled_with_a_larger_completion_budget(
    model_id, max_tokens
):
    session = _session()
    task = session.scalar(select(TaskType).where(TaskType.name == "classification"))
    model = session.scalar(select(Model).where(Model.openrouter_id == model_id))
    benchmark = Benchmark(
        task_type_id=task.id,
        version=2,
        case_count=1,
        origin_note="single test case",
    )
    session.add(benchmark)
    session.flush()
    case = BenchmarkCase(
        benchmark_id=benchmark.id,
        input="Classify this support request.",
        reference="billing",
        difficulty_tag="easy",
        spot_checked=False,
    )
    evaluation = EvaluationRun(
        model_id=model.id,
        benchmark_id=benchmark.id,
        cases_planned=1,
        cases_scored=0,
        status="queued",
    )
    session.add_all([case, evaluation])
    session.commit()
    gateway = FakeGateway()

    run_evaluation(session, gateway, evaluation.id, max_attempts_per_case=1)

    candidate_call = next(
        call for call in gateway.calls if call[0] == model_id
    )
    assert candidate_call[2]["max_tokens"] == max_tokens
    assert candidate_call[2]["reasoning_enabled"] is None


def test_full_benchmark_run_completes_once_and_builds_evidence():
    session = _session()
    gateway = FakeGateway()
    results = run_full_benchmarks(
        session,
        gateway,
        max_attempts_per_case=1,
        backoff_seconds=0,
        sleep=lambda _: None,
    )
    assert len(results) == 28
    assert all(result.status == "done" for result in results)
    assert len(list(session.scalars(select(EvidenceSummary)))) == 28
    assert len(list(session.scalars(select(EvaluationRun)))) == 28

    rerun = run_full_benchmarks(
        session,
        gateway,
        max_attempts_per_case=1,
        backoff_seconds=0,
        sleep=lambda _: None,
    )
    assert len(rerun) == 28
    assert len(list(session.scalars(select(EvaluationRun)))) == 28


def test_full_benchmark_continues_after_one_evaluation_is_rate_limited():
    session = _session()
    gateway = FakeGateway(fail_first_candidate=True)
    results = run_full_benchmarks(
        session,
        gateway,
        max_attempts_per_case=1,
        backoff_seconds=0,
        sleep=lambda _: None,
    )
    assert len(results) == 28
    assert sum(result.status == "paused" for result in results) == 1
    assert sum(result.status == "done" for result in results) == 27

    resumed = run_full_benchmarks(
        session,
        gateway,
        max_attempts_per_case=1,
        backoff_seconds=0,
        sleep=lambda _: None,
    )
    assert len(resumed) == 28
    assert all(result.status == "done" for result in resumed)
