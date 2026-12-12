from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.benchmarks import BENCHMARK_CASES, SUMMARIZATION_RUBRIC, seed_benchmarks
from app.models import Base, Benchmark, BenchmarkCase, Model, TaskType
from app.registry import seed_registry
from app.seed import seed_task_types


def test_seed_benchmarks_are_idempotent_and_record_review_metadata():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed_registry(session)
        seed_task_types(session)
        seed_benchmarks(session)
        seed_benchmarks(session)

        benchmarks = list(session.scalars(select(Benchmark)))
        assert len(benchmarks) == 4
        counts = {
            session.get(TaskType, b.task_type_id).name: b.case_count
            for b in benchmarks
        }
        assert counts == {
            "classification": 30,
            "summarization": 30,
            "extraction": 20,
            "constrained_qa": 20,
        }
        assert all("Synthetic" in benchmark.origin_note for benchmark in benchmarks)

        for benchmark in benchmarks:
            task_name = session.get(TaskType, benchmark.task_type_id).name
            cases = list(
                session.scalars(
                    select(BenchmarkCase).where(
                        BenchmarkCase.benchmark_id == benchmark.id
                    )
                )
            )
            assert len(cases) == benchmark.case_count
            assert sum(case.spot_checked for case in cases) == 6
            tags = [case.difficulty_tag for case in cases]
            if task_name in ("classification", "summarization"):
                assert tags.count("hard") >= 8
                assert tags.count("ambiguous") >= 8
            else:
                assert all(
                    tag in ("easy", "hard", "ambiguous", "long", "noisy")
                    for tag in tags
                )
            assert all(case.reference is None for case in cases) == (
                benchmark.judge_model_id is not None
            )

        summarization = next(
            benchmark
            for benchmark in benchmarks
            if session.get(TaskType, benchmark.task_type_id).name == "summarization"
        )
        judge = session.get(Model, summarization.judge_model_id)
        assert summarization.rubric_text == SUMMARIZATION_RUBRIC
        assert judge is not None and not judge.enabled
        assert judge.openrouter_id == "google/gemma-4-31b-it"
        assert len(BENCHMARK_CASES["classification"]) == 30
        assert len(BENCHMARK_CASES["summarization"]) == 30
        assert len(BENCHMARK_CASES["extraction"]) == 20
        assert len(BENCHMARK_CASES["constrained_qa"]) == 20


def test_smaller_existing_benchmark_is_left_in_place():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed_registry(session)
        seed_task_types(session)
        classification = session.scalar(
            select(TaskType).where(TaskType.name == "classification")
        )
        old = Benchmark(
            task_type_id=classification.id,
            version=1,
            case_count=5,
            origin_note="previous five-case set",
        )
        session.add(old)
        session.flush()
        session.add(
            BenchmarkCase(
                benchmark_id=old.id,
                input="old case",
                reference="billing",
                difficulty_tag="easy",
                spot_checked=False,
            )
        )
        session.commit()

        seed_benchmarks(session)

        session.refresh(old)
        assert old.case_count == 5
        assert old.origin_note == "previous five-case set"
        assert session.scalar(
            select(BenchmarkCase.input).where(BenchmarkCase.benchmark_id == old.id)
        ) == "old case"
        newer = session.scalar(
            select(Benchmark).where(
                Benchmark.task_type_id == classification.id,
                Benchmark.version == 2,
            )
        )
        assert newer is not None
        assert newer.case_count == 30


def test_seed_retargets_summarization_judge_without_a_new_version():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed_registry(session)
        seed_task_types(session)
        seed_benchmarks(session)
        summarization = session.scalar(
            select(Benchmark)
            .join(TaskType, Benchmark.task_type_id == TaskType.id)
            .where(TaskType.name == "summarization")
        )
        flint = session.scalar(
            select(Model).where(Model.openrouter_id == "recursive/flint-v1.1:free")
        )
        summarization.judge_model_id = flint.id
        session.commit()

        seed_benchmarks(session)

        session.refresh(summarization)
        judge = session.get(Model, summarization.judge_model_id)
        versions = list(
            session.scalars(
                select(Benchmark.version).where(
                    Benchmark.task_type_id == summarization.task_type_id
                )
            )
        )
        assert judge.openrouter_id == "google/gemma-4-31b-it"
        assert versions == [1]


def test_seed_benchmarks_requires_judge_model():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed_task_types(session)
        try:
            seed_benchmarks(session)
        except ValueError as exc:
            assert "judge-only" in str(exc)
        else:
            raise AssertionError("Expected missing judge configuration to fail")
