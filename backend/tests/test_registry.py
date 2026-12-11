from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.invariants import check_single_baseline
from app.models import Base, Model, PriceSnapshot
from app.registry import latest_price_snapshot, seed_registry, verify_ids


def _s():
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    return Session(e)


def test_seed_idempotent_one_baseline():
    s = _s()
    seed_registry(s); seed_registry(s)
    assert s.query(Model).count() == 8
    assert s.query(PriceSnapshot).count() == 8
    assert s.query(Model).filter(Model.enabled.is_(True)).count() == 7
    check_single_baseline(s)
    assert s.scalar(select(Model).where(Model.is_baseline)).openrouter_id.startswith("nousresearch/")


def test_seed_updates_existing_baseline_and_appends_changed_price_snapshot():
    s = _s()
    seed_registry(s)
    flint = s.scalar(select(Model).where(
        Model.openrouter_id == "recursive/flint-v1.1:free"
    ))
    hermes = s.scalar(select(Model).where(
        Model.openrouter_id == "nousresearch/hermes-4-405b"
    ))
    hermes.is_baseline = False
    s.flush()
    flint.is_baseline = True
    old_snapshot = s.scalar(select(PriceSnapshot).where(
        PriceSnapshot.model_id == flint.id
    ))
    old_snapshot.source = "legacy registry"
    s.commit()

    seed_registry(s)

    assert s.scalar(select(Model).where(Model.is_baseline)).openrouter_id == (
        "nousresearch/hermes-4-405b"
    )
    snapshots = list(s.scalars(
        select(PriceSnapshot)
        .where(PriceSnapshot.model_id == flint.id)
        .order_by(PriceSnapshot.id)
    ))
    assert len(snapshots) == 2
    assert snapshots[0].source == "legacy registry"
    assert snapshots[1].source == "OpenRouter /api/v1/models, captured 2026-12-11"


def test_judge_model_is_registered_but_hidden_from_candidate_picker():
    s = _s()
    seed_registry(s)
    judge = s.scalar(select(Model).where(
        Model.openrouter_id == "google/gemma-4-31b-it"
    ))
    assert judge is not None
    assert judge.enabled is False
    assert judge.is_free is False
    assert judge.size_known is True
    assert judge.size_class == "medium"
    assert judge.active_parameters_b == Decimal("30.7")
    assert judge.supported_task_types == ["summarization"]
    snapshot = latest_price_snapshot(s, judge.id)
    assert snapshot.input_price_per_mtok == Decimal("0.20")
    assert snapshot.output_price_per_mtok == Decimal("0.40")


def test_paid_models_have_prices_and_disclosed_size_classes():
    s = _s()
    seed_registry(s)
    expected = {
        "meta-llama/llama-3.1-8b-instruct": (
            Decimal("8"), "small", Decimal("0.05"), Decimal("0.08")
        ),
        "mistralai/mistral-small-3.2-24b-instruct": (
            Decimal("24"), "medium", Decimal("0.075"), Decimal("0.20")
        ),
        "meta-llama/llama-3.3-70b-instruct": (
            Decimal("70"), "medium", Decimal("0.59"), Decimal("0.79")
        ),
        "nousresearch/hermes-4-405b": (
            Decimal("405"), "large", Decimal("1.00"), Decimal("3.00")
        ),
    }
    for model_id, (parameters, size_class, input_price, output_price) in expected.items():
        model = s.scalar(select(Model).where(Model.openrouter_id == model_id))
        snapshot = latest_price_snapshot(s, model.id)
        assert model.is_free is False
        assert model.size_known is True
        assert model.active_parameters_b == parameters
        assert model.size_class == size_class
        assert snapshot.input_price_per_mtok == input_price
        assert snapshot.output_price_per_mtok == output_price


def test_latest_price_snapshot_prefers_captured_at_over_insert_order():
    s = _s()
    seed_registry(s)
    model = s.scalar(select(Model).where(
        Model.openrouter_id == "meta-llama/llama-3.1-8b-instruct"
    ))
    current = latest_price_snapshot(s, model.id)
    s.add(PriceSnapshot(
        model_id=model.id,
        input_price_per_mtok=Decimal("9"),
        output_price_per_mtok=Decimal("9"),
        source="backdated duplicate",
        captured_at=current.captured_at - timedelta(days=1),
    ))
    s.commit()
    latest = latest_price_snapshot(s, model.id)
    assert latest.id != current.id or latest.source == current.source
    assert latest.input_price_per_mtok == Decimal("0.05")
    assert latest.captured_at >= current.captured_at

    s.add(PriceSnapshot(
        model_id=model.id,
        input_price_per_mtok=Decimal("1.25"),
        output_price_per_mtok=Decimal("2.50"),
        source="newer capture",
        captured_at=datetime.now(timezone.utc) + timedelta(minutes=1),
    ))
    s.commit()
    newest = latest_price_snapshot(s, model.id)
    assert newest.source == "newer capture"
    assert newest.input_price_per_mtok == Decimal("1.25")


def test_unknown_size_has_no_class():  # invariant 5 groundwork
    s = _s(); seed_registry(s)
    m = s.scalar(select(Model).where(Model.openrouter_id == "meta/muse-ember-1.1:free"))
    assert m.size_known is False and m.size_class is None


def test_verify_ids():
    s = _s(); seed_registry(s)
    assert sorted(verify_ids(s, {
        "recursive/flint-v1.1:free",
        "google/gemma-4-31b-it",
    })) == [
        "liquid/lfm-3-1.7b:free",
        "meta-llama/llama-3.1-8b-instruct",
        "meta-llama/llama-3.3-70b-instruct",
        "meta/muse-ember-1.1:free",
        "mistralai/mistral-small-3.2-24b-instruct",
        "nousresearch/hermes-4-405b",
    ]
