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
