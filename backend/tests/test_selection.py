from decimal import Decimal

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.benchmarks import seed_benchmarks
from app.models import (
    Base,
    Benchmark,
    EvidenceSummary,
    Model,
    PriceSnapshot,
    Run,
    RunCandidateDecision,
    TaskType,
)
from app.registry import latest_price_snapshot, seed_registry
from app.seed import seed_task_types
from app.selection import (
    CandidateInput,
    energy_sensitivity,
    filter_candidates,
    rank_candidates,
    select_candidates,
)


def _candidate(
    model_id,
    model_name,
    size_class,
    input_tokens,
    output_tokens,
    input_price,
    output_price,
    latency,
    *,
    quality=Decimal("0.8"),
    cases=30,
    size_known=True,
    supported_tasks=None,
):
    model = Model(
        id=model_id,
        openrouter_id=model_name,
        display_name=model_name,
        maker="test",
        size_class=size_class,
        size_known=size_known,
        supported_task_types=supported_tasks or ["summarization"],
    )
    evidence = EvidenceSummary(
        quality_score=quality,
        cases_scored=cases,
        p95_latency_ms=latency,
        mean_input_tokens=Decimal(input_tokens),
        mean_output_tokens=Decimal(output_tokens),
        evidence_label="cached",
    )
    price = PriceSnapshot(
        id=model_id,
        model_id=model_id,
        input_price_per_mtok=input_price,
        output_price_per_mtok=output_price,
        source="test",
    )
    return CandidateInput(model, evidence, price)


def test_filter_collects_every_exclusion_reason():
    candidate = _candidate(
        1,
        "vendor/model",
        None,
        100,
        100,
        Decimal(1),
        Decimal(1),
        20,
        quality=Decimal("0.5"),
        size_known=False,
        supported_tasks=["classification"],
    )

    decision = filter_candidates(
        [candidate],
        task_name="summarization",
        min_quality=Decimal("0.9"),
        max_cost_per_request=Decimal("0.000001"),
        max_latency_ms=10,
        preference="energy_first",
        allow_list=["vendor/other"],
    )[0]

    assert not decision.eligible
    assert decision.exclusion_reasons == (
        "task_unsupported",
        "not_allow_listed",
        "quality_below_min",
        "cost_above_max",
        "latency_above_max",
        "energy_index_unavailable",
    )


def test_rank_preferences_and_energy_sensitivity():
    candidates = [
        _candidate(
            1, "vendor/small", "small", 100, 100, Decimal(1), Decimal(1), 50
        ),
        _candidate(
            2,
            "vendor/medium",
            "medium",
            100,
            100,
            Decimal("0.2"),
            Decimal("0.4"),
            20,
        ),
        _candidate(
            3,
            "vendor/large",
            "large",
            10,
            20,
            Decimal("0.1"),
            Decimal("0.1"),
            30,
        ),
    ]

    ranked_by_cost = rank_candidates(
        filter_candidates(
            candidates,
            task_name="summarization",
            min_quality=None,
            max_cost_per_request=None,
            max_latency_ms=None,
            preference="cost_first",
            allow_list=None,
        ),
        "cost_first",
    )
    ranked_by_latency = rank_candidates(
        filter_candidates(
            candidates,
            task_name="summarization",
            min_quality=None,
            max_cost_per_request=None,
            max_latency_ms=None,
            preference="latency_first",
            allow_list=None,
        ),
        "latency_first",
    )
    ranked_by_energy = rank_candidates(
        filter_candidates(
            candidates,
            task_name="summarization",
            min_quality=None,
            max_cost_per_request=None,
            max_latency_ms=None,
            preference="energy_first",
            allow_list=None,
        ),
        "energy_first",
    )

    assert [decision.model.openrouter_id for decision in ranked_by_cost] == [
        "vendor/large",
        "vendor/medium",
        "vendor/small",
    ]
    assert [decision.model.openrouter_id for decision in ranked_by_latency] == [
        "vendor/medium",
        "vendor/large",
        "vendor/small",
    ]
    assert [decision.model.openrouter_id for decision in ranked_by_energy] == [
        "vendor/small",
        "vendor/medium",
        "vendor/large",
    ]
    assert energy_sensitivity(ranked_by_energy) == {
        "medium_factor_range": [5, 20],
        "ranking_changes": True,
    }


def test_selection_persists_latest_evidence_and_price_snapshot():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed_registry(session)
        seed_task_types(session)
        seed_benchmarks(session)
        task = session.scalar(
            select(TaskType).where(TaskType.name == "classification")
        )
        benchmark = session.scalar(
            select(Benchmark)
            .where(Benchmark.task_type_id == task.id)
            .order_by(Benchmark.version.desc())
            .limit(1)
        )
        model = session.scalar(
            select(Model).where(Model.openrouter_id == "recursive/flint-v1.1:free")
        )
        evidence = EvidenceSummary(
            model_id=model.id,
            benchmark_id=benchmark.id,
            quality_score=Decimal("0.9"),
            cases_scored=30,
            p95_latency_ms=100,
            mean_input_tokens=Decimal(100),
            mean_output_tokens=Decimal(20),
            evidence_label="live",
        )
        run = Run(
            task_type_id=task.id,
            workload_template="Classify support tickets",
            sample_inputs=["sample"],
            preference="cost_first",
            allow_list=[model.openrouter_id],
        )
        session.add_all([evidence, run])
        session.commit()

        decisions = select_candidates(session, run)
        session.commit()

        eligible = [decision for decision in decisions if decision.eligible]
        assert len(eligible) == 1
        assert eligible[0].model_id == model.id
        assert eligible[0].rank == 1
        assert eligible[0].cases_scored == 30
        assert eligible[0].price_snapshot_id == latest_price_snapshot(
            session, model.id
        ).id
        assert run.energy_assumptions["medium_factor_sensitivity"] == {
            "medium_factor_range": [5, 20],
            "ranking_changes": False,
        }
        assert session.scalar(
            select(RunCandidateDecision).where(
                RunCandidateDecision.run_id == run.id,
                RunCandidateDecision.model_id == model.id,
            )
        ) is not None
