from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.invariants import check_single_baseline
from app.models import Base, Model, PriceSnapshot
from app.registry import seed_registry, verify_ids


def _s():
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    return Session(e)


def test_seed_idempotent_one_baseline():
    s = _s()
    seed_registry(s); seed_registry(s)
    assert s.query(Model).count() == 3
    assert s.query(PriceSnapshot).count() == 3
    check_single_baseline(s)
    assert s.scalar(select(Model).where(Model.is_baseline)).openrouter_id.startswith("recursive/")


def test_unknown_size_has_no_class():  # invariant 5 groundwork
    s = _s(); seed_registry(s)
    m = s.scalar(select(Model).where(Model.openrouter_id == "meta/muse-ember-1.1:free"))
    assert m.size_known is False and m.size_class is None


def test_verify_ids():
    s = _s(); seed_registry(s)
    assert sorted(verify_ids(s, {"recursive/flint-v1.1:free"})) == [
        "liquid/lfm-3-1.7b:free", "meta/muse-ember-1.1:free"]
