"""Seed task types. Only task types with a Benchmark become supported (ADR 0001);
P0 benchmarks cover classification and summarization. The others are seeded so
the API can distinguish 'known but unsupported' from unknown, but have no
benchmark row until P1."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import TaskType

TASK_TYPES = [
    ("classification", "exact_match", "Assign one label from a fixed set."),
    ("summarization", "judge_rubric", "Condense a text under a fixed rubric."),
    ("extraction", "field_f1", "Pull structured fields from text. (P1)"),
    ("constrained_qa", "exact_match", "Answer from a given context. (P1)"),
]


def seed_task_types(session: Session) -> None:
    existing = set(session.scalars(select(TaskType.name)))
    for name, kind, desc in TASK_TYPES:
        if name not in existing:
            session.add(TaskType(name=name, scorer_kind=kind, description=desc))
    session.commit()
