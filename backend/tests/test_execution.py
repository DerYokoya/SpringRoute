from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.benchmarks import seed_benchmarks
from app.execution import (
    build_messages,
    compute_cost,
    cost_crosscheck,
    execute_run,
)
from app.models import (
    Base,
    Benchmark,
    EvidenceSummary,
    Model,
    PriceSnapshot,
    Run,
    RunExecution,
    TaskType,
)
from app.openrouter import GatewayResult
from app.registry import seed_registry
from app.seed import seed_task_types
from app.selection import select_candidates

FIRST = "mistralai/mistral-small-3.2-24b-instruct"  # $0.075 / $0.20 per Mtok
SECOND = "meta-llama/llama-3.3-70b-instruct"  # $0.59 / $0.79 per Mtok


class ScriptedGateway:
    """outcomes: {(model_id, sample_text): outcome}; default success."""

    def __init__(self, outcomes=None, reported_cost=None, tokens=(1000, 100)):
        self.outcomes = outcomes or {}
        self.reported_cost = reported_cost
        self.tokens = tokens
        self.calls = []

    def preferred_provider(self, model_id):
        return "mock-host"

    def complete(self, model_id, messages, **kwargs):
        sample = messages[-1]["content"]
        self.calls.append((model_id, sample, kwargs))
        outcome = next(
            (o for (m, s), o in self.outcomes.items() if m == model_id and s in sample),
            "success",
        )
        if outcome != "success":
            return GatewayResult(
                outcome=outcome,
                requested_model=model_id,
                latency_ms=40,
                status_code=429 if outcome == "unavailable_rate_limit" else 500,
                error_detail=outcome,
            )
        return GatewayResult(
            outcome="success",
            requested_model=model_id,
            output=f"answer from {model_id}",
            served_host="mock-host",
            input_tokens=self.tokens[0],
            output_tokens=self.tokens[1],
            provider_reported_cost=self.reported_cost,
            latency_ms=250,
            status_code=200,
        )


def _setup(samples=("s0", "s1", "s2"), preference="cost_first", with_second=True, template="Classify: {{input}}"):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = Session(engine)
    seed_registry(session)
    seed_task_types(session)
    seed_benchmarks(session)
    task = session.scalar(select(TaskType).where(TaskType.name == "classification"))
    benchmark = session.scalar(
        select(Benchmark).where(Benchmark.task_type_id == task.id).order_by(Benchmark.version.desc())
    )
    for name, quality, latency in ((FIRST, "0.99", 100), (SECOND, "0.95", 200)):
        if name == SECOND and not with_second:
            continue
        model = session.scalar(select(Model).where(Model.openrouter_id == name))
        session.add(
            EvidenceSummary(
                model_id=model.id, benchmark_id=benchmark.id, quality_score=Decimal(quality),
                cases_scored=30, p95_latency_ms=latency, mean_input_tokens=Decimal(100),
                mean_output_tokens=Decimal(10), evidence_label="live",
            )
        )
    run = Run(
        task_type_id=task.id, workload_template=template, sample_inputs=list(samples),
        preference=preference, status="queued",
    )
    session.add(run)
    session.commit()
    select_candidates(session, run)
    session.commit()
    return session, run


def _rows(session, run):
    return session.scalars(
        select(RunExecution).where(RunExecution.run_id == run.id).order_by(RunExecution.id)
    ).all()


def _model_id(session, name):
    return session.scalar(select(Model.id).where(Model.openrouter_id == name))


def test_all_samples_run_on_selected_model_with_cost_from_price_snapshot():
    session, run = _setup()
    gateway = ScriptedGateway()
    summary = execute_run(session, gateway, run)

    rows = _rows(session, run)
    assert summary.outcome == run.outcome == "completed"
    assert run.status == "done" and not run.retry_used and run.retry_trigger is None
    assert [r.sample_index for r in rows] == [0, 1, 2]
    assert {r.attempt for r in rows} == {1}
    assert {r.model_id for r in rows} == {_model_id(session, FIRST)} == {run.selected_model_id}
    # (0.075*1000 + 0.20*100) / 1e6
    assert rows[0].computed_cost == Decimal("0.000095")
    assert rows[0].latency_ms == 250 and rows[0].served_host == "mock-host"
    assert gateway.calls[0][1] == "Classify: s0"
    assert gateway.calls[0][2]["provider_order"] == ["mock-host"]


@pytest.mark.parametrize("trigger", ["unavailable_rate_limit", "unavailable_call_error", "hard_failure"])
def test_one_retry_moves_failed_and_remaining_samples_and_keeps_completed(trigger):
    session, run = _setup()
    gateway = ScriptedGateway({(FIRST, "s1"): trigger})
    summary = execute_run(session, gateway, run)

    rows = _rows(session, run)
    assert summary.outcome == "completed" and run.retry_used and run.retry_trigger == trigger
    first, second = _model_id(session, FIRST), _model_id(session, SECOND)
    assert [(r.attempt, r.model_id, r.sample_index, r.outcome) for r in rows] == [
        (1, first, 0, "success"),  # completed sample keeps its result
        (1, first, 1, trigger),  # failure is recorded, with its cause
        (2, second, 1, "success"),
        (2, second, 2, "success"),
    ]
    assert run.selected_model_id == first  # report shows both models


def test_second_failure_ends_run_as_failed_without_a_third_attempt():
    session, run = _setup()
    gateway = ScriptedGateway({(FIRST, "s0"): "unavailable_rate_limit", (SECOND, "s0"): "hard_failure"})
    summary = execute_run(session, gateway, run)

    assert summary.outcome == run.outcome == "failed"
    assert len(gateway.calls) == 2  # one attempt per model, then stop
    assert [r.outcome for r in _rows(session, run)] == ["unavailable_rate_limit", "hard_failure"]


def test_failure_after_retry_was_spent_does_not_retry_again():
    session, run = _setup()
    gateway = ScriptedGateway({(FIRST, "s0"): "unavailable_call_error", (SECOND, "s2"): "unavailable_rate_limit"})
    summary = execute_run(session, gateway, run)

    assert summary.outcome == "failed" and run.retry_trigger == "unavailable_call_error"
    assert len(_rows(session, run)) == 4 and all(r.attempt in (1, 2) for r in _rows(session, run))


def test_no_next_ranked_candidate_means_failed_not_relaxed():
    session, run = _setup(with_second=False)
    gateway = ScriptedGateway({(FIRST, "s1"): "unavailable_rate_limit"})
    summary = execute_run(session, gateway, run)

    assert summary.outcome == "failed" and not run.retry_used
    assert {c[0] for c in gateway.calls} == {FIRST}  # never a model that failed the filter


def test_infeasible_run_skips_execution():
    session, run = _setup()
    run.min_quality = Decimal(1)
    session.commit()
    select_candidates(session, run)
    gateway = ScriptedGateway()
    summary = execute_run(session, gateway, run)

    assert summary.outcome == run.outcome == "infeasible"
    assert run.selected_model_id is None and gateway.calls == [] and _rows(session, run) == []


def test_cost_uses_the_decisions_snapshot_not_a_newer_price():
    session, run = _setup()
    model_id = _model_id(session, FIRST)
    session.add(PriceSnapshot(model_id=model_id, input_price_per_mtok=Decimal(100),
                              output_price_per_mtok=Decimal(100), source="later",
                              captured_at=datetime.now(timezone.utc)))
    session.commit()
    execute_run(session, ScriptedGateway(), run)
    assert _rows(session, run)[0].computed_cost == Decimal("0.000095")


def test_missing_usage_gives_null_cost_never_zero():
    session, run = _setup(samples=("s0",))
    gateway = ScriptedGateway(tokens=(None, None))
    execute_run(session, gateway, run)
    assert _rows(session, run)[0].computed_cost is None


def test_cost_crosscheck_values_and_mismatch_is_reported():
    assert cost_crosscheck(Decimal("0.000095"), Decimal("0.000095")) == "match"
    assert cost_crosscheck(Decimal("0.000095"), Decimal("0.0000955")) == "match"  # rounding slack
    assert cost_crosscheck(Decimal("0.01"), Decimal("0.02")) == "mismatch"
    assert cost_crosscheck(Decimal("0.000095"), Decimal("0.0001")) == "mismatch"
    assert cost_crosscheck(None, Decimal("0.01")) == "unavailable"
    assert cost_crosscheck(Decimal("0.01"), None) == "unavailable"

    session, run = _setup(samples=("s0", "s1"))
    gateway = ScriptedGateway(reported_cost=Decimal("0.5"))
    summary = execute_run(session, gateway, run)
    assert summary.outcome == "completed" and summary.cost_mismatches == [0, 1]
    assert _rows(session, run)[0].provider_reported_cost == Decimal("0.5")  # stored beside it


def test_compute_cost_handles_unknown_price():
    assert compute_cost(None, 10, 10) is None
    assert compute_cost(PriceSnapshot(input_price_per_mtok=None, output_price_per_mtok=Decimal(1), source="t"), 1, 1) is None


def test_template_placeholder_and_fallback():
    assert build_messages("Summarize:\n{{input}}\nBe brief.", "TEXT")[0]["content"] == "Summarize:\nTEXT\nBe brief."
    assert build_messages("Classify this", "TEXT")[0]["content"] == "Classify this\nTEXT"


def test_run_cannot_be_executed_twice_and_events_are_emitted():
    session, run = _setup(samples=("s0",))
    events = []
    execute_run(session, ScriptedGateway(), run, emit=lambda step, msg, payload: events.append(step))
    assert events and set(events) == {"execute"}
    with pytest.raises(ValueError, match="already been executed"):
        execute_run(session, ScriptedGateway(), run)
