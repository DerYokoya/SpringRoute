from decimal import Decimal

import pytest
from sqlalchemy import select

from app.check_output import (
    UNAVAILABLE_PREFIX,
    check_outputs,
    record_constraint_violations,
)
from app.execution import execute_run
from app.models import Model, Run, RunExecution, TaskType
from app.openrouter import GatewayResult
from app.selection import select_candidates
from tests.test_execution import FIRST, SECOND, ScriptedGateway, _rows, _setup


class JudgeGateway:
    """Returns scripted judge answers in call order; records calls."""

    def __init__(self, answers=("4",), outcome="success"):
        self.answers = list(answers)
        self.outcome = outcome
        self.calls = []

    def complete(self, model_id, messages, **kwargs):
        self.calls.append((model_id, messages, kwargs))
        if self.outcome != "success":
            return GatewayResult(outcome=self.outcome, requested_model=model_id, latency_ms=5)
        answer = self.answers[min(len(self.calls), len(self.answers)) - 1]
        return GatewayResult(
            outcome="success", requested_model=model_id, output=answer,
            input_tokens=200, output_tokens=1, latency_ms=30,
        )


def _summarization_run(**kwargs):
    """_setup uses classification; flip the run to summarization (judge rubric)."""
    session, run = _setup(**kwargs)
    # Re-point the same evidence at the summarization benchmark.
    from app.models import Benchmark, EvidenceSummary
    task = session.scalar(select(TaskType).where(TaskType.name == "summarization"))
    bench = session.scalar(select(Benchmark).where(Benchmark.task_type_id == task.id).order_by(Benchmark.version.desc()))
    for ev in session.scalars(select(EvidenceSummary)):
        ev.benchmark_id = bench.id
    run.task_type_id = task.id
    session.commit()
    select_candidates(session, run)
    session.commit()
    return session, run


def _snapshot(session, run):
    return (run.outcome, run.status, run.retry_used, run.retry_trigger, run.selected_model_id,
            session.query(RunExecution).filter_by(run_id=run.id).count())


def test_paid_judge_checks_one_representative_sample():
    session, run = _summarization_run(samples=("a", "bb", "ccc"))
    execute_run(session, ScriptedGateway(), run)
    judge = JudgeGateway(["4"])
    summary = check_outputs(session, judge, run)

    assert summary.scope == "representative" and len(judge.calls) == 1
    scored = [r for r in _rows(session, run) if r.judge_score is not None]
    assert len(scored) == 1 and scored[0].judge_score == Decimal(1)
    assert judge.calls[0][2]["reasoning_enabled"] is False
    # judge sees the raw sample, not the templated prompt
    assert judge.calls[0][1][1]["content"].count("Classify") == 0
    # (0.20*200 + 0.40*1) / 1e6
    assert summary.judge_cost == Decimal("0.0000404")


def test_free_judge_checks_every_successful_sample():
    session, run = _summarization_run()
    execute_run(session, ScriptedGateway(), run)
    judge_model = session.scalar(select(Model).where(Model.openrouter_id == "google/gemma-4-31b-it"))
    judge_model.is_free = True
    session.commit()
    judge = JudgeGateway(["4"])
    summary = check_outputs(session, judge, run)
    assert summary.scope == "all" and len(judge.calls) == 3 and summary.judged_samples == [0, 1, 2]


@pytest.mark.parametrize("answer,warns", [("0", True), ("1", True), ("2", True), ("3", False), ("4", False)])
def test_low_judge_score_sets_warning_only_at_or_below_threshold(answer, warns):
    session, run = _summarization_run(samples=("s0",))
    execute_run(session, ScriptedGateway(), run)
    check_outputs(session, JudgeGateway([answer]), run)
    row = _rows(session, run)[0]
    assert (row.warning is not None) is warns
    assert row.judge_score == Decimal(answer) / 4


def test_warning_never_changes_outcome_retry_or_rows():
    session, run = _summarization_run()
    execute_run(session, ScriptedGateway({(FIRST, "s1"): "unavailable_rate_limit"}), run)
    session.commit()
    before = _snapshot(session, run)
    check_outputs(session, JudgeGateway(["0"]), run)
    assert _snapshot(session, run) == before
    assert any(r.warning for r in _rows(session, run))


def test_judge_failure_is_visible_and_not_disguised_as_a_low_score():
    session, run = _summarization_run(samples=("s0",))
    execute_run(session, ScriptedGateway(), run)
    summary = check_outputs(session, JudgeGateway(outcome="unavailable_rate_limit"), run)
    row = _rows(session, run)[0]
    assert row.judge_score is None and row.warning.startswith(UNAVAILABLE_PREFIX)
    assert summary.unavailable_samples == [0] and summary.warned_samples == []
    assert run.outcome == "completed"

    session2, run2 = _summarization_run(samples=("s0",))
    execute_run(session2, ScriptedGateway(), run2)
    check_outputs(session2, JudgeGateway(["great answer"]), run2)
    row2 = _rows(session2, run2)[0]
    assert row2.judge_score is None and row2.warning.startswith(UNAVAILABLE_PREFIX)


def test_failed_executions_are_never_judged():
    session, run = _summarization_run(samples=("s0", "s1"))
    execute_run(session, ScriptedGateway({(FIRST, "s0"): "hard_failure"}), run)
    judge = JudgeGateway(["4"])
    check_outputs(session, judge, run)
    failed = [r for r in _rows(session, run) if r.outcome != "success"]
    assert failed and all(r.judge_score is None and r.warning is None for r in failed)


def test_classification_has_no_judge_and_makes_no_call():
    session, run = _setup(samples=("s0",))
    execute_run(session, ScriptedGateway(), run)
    judge = JudgeGateway()
    summary = check_outputs(session, judge, run)
    assert summary.scope == "none" and judge.calls == []
    assert _rows(session, run)[0].warning is None


def test_constraint_violations_are_facts_not_retry_triggers():
    session, run = _setup(samples=("s0", "s1"))
    run.max_latency_ms = 100  # gateway reports 250 ms
    run.max_cost_per_request = Decimal("0.0001")  # cost is 0.000095: within
    session.commit()
    execute_run(session, ScriptedGateway(), run)
    before = _snapshot(session, run)
    flagged = record_constraint_violations(session, run)
    assert flagged == [0, 1]
    assert [r.constraint_violations for r in _rows(session, run)] == [["latency_above_max"]] * 2
    assert _snapshot(session, run) == before and not run.retry_used

    run.max_cost_per_request = Decimal("0.00005")
    record_constraint_violations(session, run)
    assert _rows(session, run)[0].constraint_violations == ["cost_above_max", "latency_above_max"]


def test_unset_caps_and_unknown_cost_produce_no_violations():
    session, run = _setup(samples=("s0",))
    execute_run(session, ScriptedGateway(tokens=(None, None)), run)
    run.max_cost_per_request = Decimal("0.000000001")  # cost unknown -> cannot violate
    assert record_constraint_violations(session, run) == []
    assert _rows(session, run)[0].constraint_violations == []


def test_retry_cost_and_latency_count_toward_the_same_caps():
    session, run = _setup(samples=("s0", "s1"))
    # each call: 250 ms. Cap 400: a single call passes, failed attempt + retry (40+250) passes,
    # but a cap of 280 is exceeded only once the failed attempt's 40 ms is added.
    run.max_latency_ms = 280
    session.commit()
    execute_run(session, ScriptedGateway({(FIRST, "s1"): "unavailable_rate_limit"}), run)
    record_constraint_violations(session, run)
    rows = _rows(session, run)
    by = {(r.sample_index, r.attempt): r.constraint_violations for r in rows}
    assert by[(0, 1)] == []  # 250 ms alone is fine
    assert by[(1, 1)] == []  # failed call: 40 ms
    assert by[(1, 2)] == ["latency_above_max"]  # 40 + 250 = 290 > 280


def test_run_cannot_be_checked_twice():
    session, run = _summarization_run(samples=("s0",))
    execute_run(session, ScriptedGateway(), run)
    check_outputs(session, JudgeGateway(["4"]), run)
    with pytest.raises(ValueError, match="already been checked"):
        check_outputs(session, JudgeGateway(["4"]), run)
