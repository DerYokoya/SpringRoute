"""Invariant tests 1, 2, 4, 5 and 6 from docs/SPEC.md section 5."""
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.benchmark_runner import _rebuild_evidence
from app.benchmarks import seed_benchmarks
from app.invariants import check_single_baseline
from app.models import (
    Base,
    Benchmark,
    BenchmarkCase,
    CaseResult,
    EvaluationRun,
    EvidenceSummary,
    Model,
    PriceSnapshot,
    Run,
    RunCandidateDecision,
    TaskType,
)
from app.registry import seed_registry
from app.seed import seed_task_types
from app.selection import (
    CandidateDecision,
    CandidateInput,
    filter_candidates,
    infeasible_reasons,
    rank_candidates,
    select_candidates,
)


def _session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return Session(engine)


def _seeded():
    session = _session()
    seed_registry(session)
    seed_task_types(session)
    seed_benchmarks(session)
    session.commit()
    return session


def _model(model_id=1, name="vendor/m", *, size_class="small", size_known=True):
    return Model(
        id=model_id,
        openrouter_id=name,
        display_name=name,
        maker="test",
        size_class=size_class,
        size_known=size_known,
        supported_task_types=["summarization"],
    )


def _evidence(quality=Decimal("0.9"), cases=30, label="cached"):
    return EvidenceSummary(
        quality_score=quality,
        cases_scored=cases,
        p95_latency_ms=100,
        mean_input_tokens=Decimal(100),
        mean_output_tokens=Decimal(50),
        evidence_label=label,
    )


def _price(model_id, input_price, output_price):
    return PriceSnapshot(
        id=model_id,
        model_id=model_id,
        input_price_per_mtok=input_price,
        output_price_per_mtok=output_price,
        source="test",
    )


def _filter(candidates, **overrides):
    args = dict(
        task_name="summarization",
        min_quality=None,
        max_cost_per_request=None,
        max_latency_ms=None,
        preference="cost_first",
        allow_list=None,
    )
    args.update(overrides)
    return filter_candidates(candidates, **args)


# ---- Invariant 1: exactly one enabled baseline ----------------------------
def test_inv1_seeded_registry_has_exactly_one_enabled_baseline():
    session = _seeded()
    check_single_baseline(session)
    baselines = session.scalars(
        select(Model).where(Model.is_baseline.is_(True), Model.enabled.is_(True))
    ).all()
    assert len(baselines) == 1


def test_inv1_zero_baselines_is_rejected():
    session = _seeded()
    for model in session.scalars(select(Model)):
        model.is_baseline = False
    session.commit()
    with pytest.raises(AssertionError, match="found 0"):
        check_single_baseline(session)


def test_inv1_database_refuses_a_second_baseline():
    session = _seeded()
    other = session.scalar(select(Model).where(Model.is_baseline.is_(False), Model.enabled.is_(True)))
    other.is_baseline = True
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
    check_single_baseline(session)


def test_inv1_disabled_baseline_does_not_count():
    session = _seeded()
    baseline = session.scalar(select(Model).where(Model.is_baseline.is_(True)))
    baseline.enabled = False
    session.commit()
    with pytest.raises(AssertionError, match="found 0"):
        check_single_baseline(session)


# ---- Invariant 2: unavailable outcomes never affect Quality ---------------
def _evaluation_with_results(session, outcomes):
    task = session.scalar(select(TaskType).where(TaskType.name == "classification"))
    benchmark = session.scalar(
        select(Benchmark).where(Benchmark.task_type_id == task.id).order_by(Benchmark.version.desc())
    )
    model = session.scalar(select(Model).where(Model.openrouter_id == "recursive/flint-v1.1:free"))
    cases = session.scalars(
        select(BenchmarkCase).where(BenchmarkCase.benchmark_id == benchmark.id)
    ).all()
    evaluation = EvaluationRun(
        model_id=model.id, benchmark_id=benchmark.id, cases_planned=len(outcomes)
    )
    session.add(evaluation)
    session.flush()
    for case, (outcome, score) in zip(cases, outcomes):
        session.add(
            CaseResult(
                evaluation_run_id=evaluation.id,
                case_id=case.id,
                outcome=outcome,
                score=score,
                input_tokens=10,
                output_tokens=5,
                latency_ms=100,
            )
        )
    session.commit()
    return evaluation


def test_inv2_unavailable_outcomes_do_not_change_quality_or_case_count():
    session = _seeded()
    evaluation = _evaluation_with_results(
        session,
        [("scored", Decimal(1))] * 3
        + [("unavailable_rate_limit", None), ("unavailable_call_error", None)],
    )
    _rebuild_evidence(session, evaluation)
    summary = session.scalar(
        select(EvidenceSummary).where(EvidenceSummary.model_id == evaluation.model_id)
    )
    assert summary.quality_score == Decimal(1)  # not diluted to 3/5
    assert summary.cases_scored == 3


def test_inv2_only_genuine_failures_count_as_wrong():
    session = _seeded()
    evaluation = _evaluation_with_results(
        session,
        [("scored", Decimal(1)), ("hard_failure", None), ("unavailable_rate_limit", None)],
    )
    _rebuild_evidence(session, evaluation)
    summary = session.scalar(
        select(EvidenceSummary).where(EvidenceSummary.model_id == evaluation.model_id)
    )
    assert summary.cases_scored == 2
    assert summary.quality_score == Decimal("0.5")


def test_inv2_all_unavailable_produces_no_quality_score():
    session = _seeded()
    evaluation = _evaluation_with_results(
        session, [("unavailable_rate_limit", None)] * 3
    )
    _rebuild_evidence(session, evaluation)
    assert session.scalar(
        select(EvidenceSummary).where(EvidenceSummary.model_id == evaluation.model_id)
    ) is None


# ---- Invariant 4: hard constraints never relaxed --------------------------
def test_inv4_impossible_constraints_are_infeasible_with_every_reason():
    candidates = [
        CandidateInput(_model(1, "vendor/a"), _evidence(Decimal("0.5")), _price(1, Decimal(1), Decimal(1))),
        CandidateInput(_model(2, "vendor/b"), None, None),
    ]
    decisions = rank_candidates(
        _filter(candidates, min_quality=Decimal("0.99"), max_latency_ms=10, max_cost_per_request=Decimal("0.0000001")),
        "cost_first",
    )
    assert all(d.rank is None and not d.eligible for d in decisions)
    reasons = infeasible_reasons(decisions)
    assert reasons == {
        "vendor/a": ["quality_below_min", "cost_above_max", "latency_above_max"],
        "vendor/b": ["missing_evidence", "price_unknown"],
    }


def test_inv4_feasible_set_is_not_reported_infeasible():
    candidates = [CandidateInput(_model(), _evidence(), _price(1, Decimal(1), Decimal(1)))]
    assert infeasible_reasons(rank_candidates(_filter(candidates), "cost_first")) is None


def test_inv4_selection_never_relaxes_constraints_on_real_registry():
    session = _seeded()
    task = session.scalar(select(TaskType).where(TaskType.name == "classification"))
    run = Run(
        task_type_id=task.id,
        workload_template="x",
        sample_inputs=["s"],
        min_quality=Decimal(1),  # nothing has evidence yet
        preference="cost_first",
    )
    session.add(run)
    session.commit()
    rows = select_candidates(session, run)
    assert rows and all(not r.eligible and r.rank is None and r.exclusion_reasons for r in rows)
    assert all("missing_evidence" in r.exclusion_reasons for r in rows)


def test_inv4_cheaper_ineligible_model_never_beats_eligible_one():
    cheap_but_weak = CandidateInput(
        _model(1, "vendor/cheap"), _evidence(Decimal("0.4")), _price(1, Decimal("0.01"), Decimal("0.01"))
    )
    pricey_but_ok = CandidateInput(
        _model(2, "vendor/ok"), _evidence(Decimal("0.9")), _price(2, Decimal(5), Decimal(5))
    )
    ranked = rank_candidates(
        _filter([cheap_but_weak, pricey_but_ok], min_quality=Decimal("0.8")), "cost_first"
    )
    assert [d.model.openrouter_id for d in ranked if d.rank == 1] == ["vendor/ok"]


# ---- Invariant 5: null price is not free; null size has no Energy index ---
@pytest.mark.parametrize(
    "price",
    [
        None,
        PriceSnapshot(id=1, model_id=1, input_price_per_mtok=None, output_price_per_mtok=Decimal(1), source="t"),
        PriceSnapshot(id=1, model_id=1, input_price_per_mtok=Decimal(1), output_price_per_mtok=None, source="t"),
    ],
)
def test_inv5_null_price_is_never_treated_as_free(price):
    candidate = CandidateInput(_model(), _evidence(), price)
    capped = _filter([candidate], max_cost_per_request=Decimal("1"))[0]
    assert not capped.eligible and "price_unknown" in capped.exclusion_reasons
    assert capped.estimated_cost_per_request is None  # not 0
    cost_first = _filter([candidate], preference="cost_first")[0]
    assert not cost_first.eligible and "price_unknown" in cost_first.exclusion_reasons


def test_inv5_genuinely_free_model_is_distinct_from_unknown_price():
    free = CandidateInput(_model(1, "vendor/free"), _evidence(), _price(1, Decimal(0), Decimal(0)))
    unknown = CandidateInput(_model(2, "vendor/unknown"), _evidence(), None)
    decisions = rank_candidates(_filter([free, unknown], max_cost_per_request=Decimal("1")), "cost_first")
    by_id = {d.model.openrouter_id: d for d in decisions}
    assert by_id["vendor/free"].eligible and by_id["vendor/free"].estimated_cost_per_request == 0
    assert not by_id["vendor/unknown"].eligible


def test_inv5_unknown_price_still_ok_when_cost_is_irrelevant():
    candidate = CandidateInput(_model(), _evidence(), None)
    decision = _filter([candidate], preference="latency_first")[0]
    assert decision.eligible and decision.estimated_cost_per_request is None


def test_inv5_null_size_gets_no_energy_index_even_with_a_size_class():
    candidate = CandidateInput(
        _model(size_class="small", size_known=False), _evidence(), _price(1, Decimal(1), Decimal(1))
    )
    decision = _filter([candidate], preference="cost_first")[0]
    assert decision.energy_index is None
    energy = _filter([candidate], preference="energy_first")[0]
    assert not energy.eligible and "energy_index_unavailable" in energy.exclusion_reasons


def test_inv5_registry_model_with_unknown_size_is_excluded_from_energy_first():
    session = _seeded()
    task = session.scalar(select(TaskType).where(TaskType.name == "classification"))
    benchmark = session.scalar(select(Benchmark).where(Benchmark.task_type_id == task.id))
    muse = session.scalar(select(Model).where(Model.openrouter_id == "meta/muse-ember-1.1:free"))
    session.add(
        EvidenceSummary(
            model_id=muse.id,
            benchmark_id=benchmark.id,
            quality_score=Decimal(1),
            cases_scored=30,
            p95_latency_ms=100,
            mean_input_tokens=Decimal(100),
            mean_output_tokens=Decimal(10),
            evidence_label="live",
        )
    )
    run = Run(task_type_id=task.id, workload_template="x", sample_inputs=["s"], preference="energy_first")
    session.add(run)
    session.commit()
    row = next(r for r in select_candidates(session, run) if r.model_id == muse.id)
    assert row.energy_index is None
    assert not row.eligible and "energy_index_unavailable" in row.exclusion_reasons


# ---- Invariant 6: Quality always paired with case count and label ---------
def test_inv6_decisions_with_quality_carry_cases_and_label():
    candidates = [
        CandidateInput(_model(1, "vendor/a"), _evidence(label="cached"), _price(1, Decimal(1), Decimal(1))),
        CandidateInput(_model(2, "vendor/b"), _evidence(label="live", cases=12), _price(2, Decimal(1), Decimal(1))),
        CandidateInput(_model(3, "vendor/c"), None, None),
    ]
    for decision in rank_candidates(_filter(candidates), "cost_first"):
        if decision.quality_score is not None:
            assert decision.cases_scored is not None and decision.cases_scored > 0
            assert decision.evidence_label in {"cached", "live"}
        else:
            assert decision.cases_scored is None  # no score, no count


def test_inv6_quality_without_case_count_or_label_cannot_be_constructed():
    base = dict(
        model=_model(),
        price_snapshot=None,
        eligible=True,
        exclusion_reasons=(),
        quality_score=Decimal("0.9"),
        p95_latency_ms=1,
        estimated_cost_per_request=None,
        energy_index=None,
        mean_input_tokens=None,
        mean_output_tokens=None,
    )
    with pytest.raises(ValueError):
        CandidateDecision(cases_scored=None, evidence_label="live", **base)
    with pytest.raises(ValueError):
        CandidateDecision(cases_scored=30, evidence_label=None, **base)
    CandidateDecision(cases_scored=30, evidence_label="live", **base)


def test_inv6_persisted_decisions_keep_the_pair():
    session = _seeded()
    task = session.scalar(select(TaskType).where(TaskType.name == "classification"))
    benchmark = session.scalar(select(Benchmark).where(Benchmark.task_type_id == task.id))
    model = session.scalar(select(Model).where(Model.openrouter_id == "nousresearch/hermes-4-405b"))
    session.add(
        EvidenceSummary(
            model_id=model.id, benchmark_id=benchmark.id, quality_score=Decimal("0.95"),
            cases_scored=30, p95_latency_ms=500,
            mean_input_tokens=Decimal(50), mean_output_tokens=Decimal(5), evidence_label="live",
        )
    )
    run = Run(task_type_id=task.id, workload_template="x", sample_inputs=["s"], preference="cost_first")
    session.add(run)
    session.commit()
    select_candidates(session, run)
    session.commit()
    rows = session.scalars(select(RunCandidateDecision).where(RunCandidateDecision.run_id == run.id)).all()
    scored = [r for r in rows if r.quality_score is not None]
    assert scored
    assert all(r.cases_scored == 30 and r.evidence_label == "live" for r in scored)


def test_inv6_evidence_rows_cannot_omit_case_count():
    session = _seeded()
    task = session.scalar(select(TaskType).where(TaskType.name == "classification"))
    benchmark = session.scalar(select(Benchmark).where(Benchmark.task_type_id == task.id))
    model = session.scalar(select(Model))
    session.add(EvidenceSummary(model_id=model.id, benchmark_id=benchmark.id, quality_score=Decimal(1), cases_scored=None))
    with pytest.raises(IntegrityError):
        session.commit()


# ===== T17: invariants 3, 7 and 8 (end to end through the pipeline) ========
import json  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

from app import selection as selection_module  # noqa: E402
from app.models import RunEvent  # noqa: E402
from app.openrouter import GatewayResult  # noqa: E402
from app.pipeline import run_pipeline  # noqa: E402
from app.report import build_report  # noqa: E402
from tests.test_execution import (  # noqa: E402
    FIRST,
    SECOND,
    ScriptedGateway,
    _model_id,
    _rows,
    _setup,
)


class BilledFailureGateway(ScriptedGateway):
    """Failed calls still report tokens, as a provider that bills for them would."""

    def complete(self, model_id, messages, **kwargs):
        result = super().complete(model_id, messages, **kwargs)
        if result.outcome == "success":
            return result
        return GatewayResult(
            outcome=result.outcome, requested_model=model_id, output=None,
            input_tokens=1000, output_tokens=100, latency_ms=40, status_code=result.status_code,
        )


class AlwaysFailing(ScriptedGateway):
    def complete(self, model_id, messages, **kwargs):
        self.calls.append((model_id, messages[-1]["content"], kwargs))
        return GatewayResult(outcome="unavailable_rate_limit", requested_model=model_id,
                             latency_ms=10, status_code=429)


def _free_baseline(session):
    baseline = session.scalar(select(Model).where(Model.is_baseline.is_(True)))
    baseline.is_free = True
    session.commit()


# ---- Invariant 3: at most one Retry; its cost and latency count -----------
def test_inv3_every_call_failing_still_means_one_retry_only():
    session, run = _setup(samples=("a", "b", "c", "d", "e"))
    gateway = AlwaysFailing()
    run_pipeline(session, gateway, run)
    assert len(gateway.calls) == 2  # first attempt + the one Retry
    assert run.retry_used and run.outcome == "failed"
    assert {r.attempt for r in _rows(session, run)} == {1, 2}


def test_inv3_failures_on_both_models_across_samples_never_cause_a_second_retry():
    session, run = _setup(samples=("s0", "s1", "s2", "s3", "s4"))
    gateway = ScriptedGateway({(FIRST, "s0"): "unavailable_call_error", (SECOND, "s3"): "hard_failure"})
    run_pipeline(session, gateway, run)
    rows = _rows(session, run)
    assert run.retry_trigger == "unavailable_call_error" and run.outcome == "failed"
    assert {r.model_id for r in rows} == {_model_id(session, FIRST), _model_id(session, SECOND)}
    assert max(r.attempt for r in rows) == 2
    assert sum(1 for r in rows if r.attempt == 2 and r.sample_index == 0) == 1
    assert max(r.sample_index for r in rows) == 3  # stopped at the second failure


def test_inv3_retry_cost_counts_toward_the_cost_cap_and_the_report_total():
    session, run = _setup(samples=("s0", "s1"))
    # FIRST call 0.000095; failed attempt billed 0.000095 + SECOND retry 0.000669 = 0.000764.
    # A cap of 0.0007 passes the retry alone but not the failed attempt plus the retry.
    run.max_cost_per_request = Decimal("0.0007")
    session.commit()
    report = run_pipeline(session, BilledFailureGateway({(FIRST, "s1"): "unavailable_rate_limit"}), run)
    final = next(e for e in report["executions"] if e["sample_index"] == 1 and e["attempt"] == 2)
    failed = next(e for e in report["executions"] if e["sample_index"] == 1 and e["attempt"] == 1)
    assert final["computed_cost"] == pytest.approx(0.000669)
    assert failed["constraint_violations"] == []
    assert final["constraint_violations"] == ["cost_above_max"]  # cumulative, not the retry alone
    # money spent on the failed attempt is part of the Run's cost
    assert report["baseline"]["cost_comparison"]["selected_usd"] == pytest.approx(0.000095 * 2 + 0.000669)
    assert report["outcome"] == "completed" and report["retry"]["used"]  # a violation is a fact, not a trigger


def test_inv3_retry_latency_counts_toward_the_latency_cap_through_the_pipeline():
    session, run = _setup(samples=("s0", "s1"))
    run.max_latency_ms = 280  # each success is 250 ms; failed attempt 40 ms + retry 250 ms = 290
    session.commit()
    report = run_pipeline(session, BilledFailureGateway({(FIRST, "s1"): "unavailable_call_error"}), run)
    by_key = {(e["sample_index"], e["attempt"]): e["constraint_violations"] for e in report["executions"]}
    assert by_key[(0, 1)] == [] and by_key[(1, 1)] == []
    assert by_key[(1, 2)] == ["latency_above_max"]
    assert any(w["kind"] == "latency_above_max" for w in report["warnings"])


def test_inv3_retry_never_uses_a_candidate_that_failed_the_constraints():
    session, run = _setup(samples=("s0", "s1"))
    run.max_latency_ms = 150  # FIRST p95 100 ms passes, SECOND p95 200 ms is excluded
    session.commit()
    gateway = ScriptedGateway({(FIRST, "s1"): "unavailable_rate_limit"})
    report = run_pipeline(session, gateway, run)
    second = next(d for d in report["decisions"] if d["model_id"] == f"m_{_model_id(session, SECOND)}")
    assert not second["eligible"] and "latency_above_max" in second["exclusion_reasons"]
    assert report["outcome"] == "failed" and not report["retry"]["used"]
    assert {call[0] for call in gateway.calls} == {FIRST}


# ---- Invariant 7: free Baseline means dollars, never a percentage ---------
def test_inv7_free_baseline_report_has_dollars_and_no_percentage_anywhere():
    session, run = _setup(samples=("s0", "s1"))
    _free_baseline(session)
    report = run_pipeline(session, ScriptedGateway(), run)
    cc = report["baseline"]["cost_comparison"]
    assert report["baseline"]["is_free"] is True
    assert cc["selected_usd"] is not None and cc["baseline_usd"] is not None
    assert cc["percent_saving"] is None
    import re
    text = report["explanation"]
    assert not re.search(r"\d\s*%", text) and "% saving" not in text  # no percentage figure
    assert "Baseline is free" in text  # and it says why
    stored = json.dumps(run.report)
    assert '"percent_saving": null' in stored
    # no other numeric field carries a percentage-like saving
    assert [k for k in cc if "percent" in k] == ["percent_saving"]


def test_inv7_zero_price_baseline_never_yields_a_percentage_even_if_not_flagged_free():
    session, run = _setup(samples=("s0",))
    baseline = session.scalar(select(Model).where(Model.is_baseline.is_(True)))
    snapshot = session.scalar(select(PriceSnapshot).where(PriceSnapshot.model_id == baseline.id))
    snapshot.input_price_per_mtok = snapshot.output_price_per_mtok = Decimal(0)
    session.commit()
    cc = run_pipeline(session, ScriptedGateway(), run)["baseline"]["cost_comparison"]
    assert cc["baseline_usd"] == 0 and cc["percent_saving"] is None


def test_inv7_rule_is_about_free_only_a_paid_baseline_still_gets_a_percentage():
    session, run = _setup(samples=("s0", "s1"))
    report = run_pipeline(session, ScriptedGateway(), run)
    assert report["baseline"]["is_free"] is False
    assert report["baseline"]["cost_comparison"]["percent_saving"] is not None
    assert "% saving" in report["explanation"]


# ---- Invariant 8: a Run can be explained later ----------------------------
def test_inv8_run_stores_snapshot_baseline_and_energy_assumptions():
    session, run = _setup(samples=("s0",))
    run_pipeline(session, ScriptedGateway(), run)
    assert run.baseline_model_id is not None and run.baseline_price_snapshot_id is not None
    assumptions = run.energy_assumptions
    assert assumptions["size_factors"] == {"small": 1, "medium": 10, "large": 100}
    assert assumptions["input_weight"] == 0.1 and "formula" in assumptions
    assert "medium_factor_sensitivity" in assumptions
    decisions = session.scalars(select(RunCandidateDecision).where(RunCandidateDecision.run_id == run.id)).all()
    assert decisions and all(d.price_snapshot_id is not None for d in decisions if d.estimated_cost_per_request is not None)


def test_inv8_rebuilding_the_report_after_prices_and_assumptions_change_gives_the_same_answer():
    session, run = _setup(samples=("s0", "s1"))
    stored = run_pipeline(session, ScriptedGateway(), run)
    now = datetime.now(timezone.utc)
    for name in (FIRST, SECOND, "nousresearch/hermes-4-405b"):  # candidates and the Baseline get new prices
        model = session.scalar(select(Model).where(Model.openrouter_id == name))
        session.add(PriceSnapshot(model_id=model.id, input_price_per_mtok=Decimal(50),
                                  output_price_per_mtok=Decimal(50), source="later", captured_at=now))
    session.commit()
    selection_module.SIZE_FACTORS["medium"] = Decimal(999)  # a later change to the assumptions
    try:
        rebuilt = build_report(session, run, status="done")
    finally:
        selection_module.SIZE_FACTORS["medium"] = Decimal(10)
    assert rebuilt == stored


def test_inv8_get_run_serves_the_stored_report_not_a_recomputation(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    import app.main as main
    from app.db import make_engine
    from tests.test_api import FakeGateway, _body

    engine = make_engine(f"sqlite:///{tmp_path / 'inv8.db'}")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(main, "SessionLocal", factory)
    monkeypatch.setattr(main, "STREAM_POLL_SECONDS", 0.01)
    monkeypatch.setattr(main, "RUNS_PER_HOUR", 0)
    monkeypatch.setattr(main, "make_gateway", lambda: FakeGateway())
    with TestClient(main.app) as client:
        with factory() as session:
            task = session.scalar(select(TaskType).where(TaskType.name == "classification"))
            bench = session.scalar(select(Benchmark).where(Benchmark.task_type_id == task.id).order_by(Benchmark.version.desc()))
            for name in (FIRST, SECOND):
                model = session.scalar(select(Model).where(Model.openrouter_id == name))
                session.add(EvidenceSummary(model_id=model.id, benchmark_id=bench.id, quality_score=Decimal("0.97"),
                                            cases_scored=30, p95_latency_ms=300, mean_input_tokens=Decimal(100),
                                            mean_output_tokens=Decimal(10), evidence_label="live"))
            session.commit()
        run_id = client.post("/runs", json=_body()).json()["run_id"]
        client.get(f"/runs/{run_id}/stream")
        before = client.get(f"/runs/{run_id}").json()
        with factory() as session:
            for model in session.scalars(select(Model)):
                session.add(PriceSnapshot(model_id=model.id, input_price_per_mtok=Decimal(77),
                                          output_price_per_mtok=Decimal(77), source="later",
                                          captured_at=datetime.now(timezone.utc)))
            session.commit()
        assert client.get(f"/runs/{run_id}").json() == before
