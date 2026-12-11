import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.invariants import check_single_baseline
from app.models import Base, Model
from app.seed import seed_task_types
from sqlalchemy import select
from app.models import TaskType


@pytest.fixture()
def session():
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    with Session(eng) as s:
        yield s


def _m(oid, baseline=False, enabled=True):
    return Model(openrouter_id=oid, display_name=oid, maker="x", is_baseline=baseline, enabled=enabled)


def test_every_table_has_id_and_created_at():
    for t in Base.metadata.tables.values():
        assert "id" in t.c and "created_at" in t.c, t.name


def test_two_baselines_rejected(session):
    session.add_all([_m("a", True), _m("b", True)])
    with pytest.raises(IntegrityError):
        session.commit()


def test_invariant_1_exactly_one_enabled_baseline(session):
    session.add_all([_m("a"), _m("b")])
    session.commit()
    with pytest.raises(AssertionError):
        check_single_baseline(session)
    session.get(Model, 1).is_baseline = True
    session.commit()
    check_single_baseline(session)
    session.get(Model, 1).enabled = False  # disabled baseline no longer counts
    session.commit()
    with pytest.raises(AssertionError):
        check_single_baseline(session)


def test_seed_task_types_idempotent(session):
    seed_task_types(session)
    seed_task_types(session)
    assert len(list(session.scalars(select(TaskType)))) == 4
