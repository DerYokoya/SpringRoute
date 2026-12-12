"""Seed task types. Only task types with a Benchmark become supported (ADR 0001);
all four seeded types have benchmarks in benchmarks.py."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import TaskType

TASK_TYPES = [
    ("classification", "exact_match", "Assign one label from a fixed set."),
    ("summarization", "judge_rubric", "Condense a text under a fixed rubric."),
    ("extraction", "field_f1", "Pull structured fields from text."),
    ("constrained_qa", "exact_match", "Answer from a given context with a constrained output."),
]


def seed_task_types(session: Session) -> None:
    existing = set(session.scalars(select(TaskType.name)))
    for name, kind, desc in TASK_TYPES:
        if name not in existing:
            session.add(TaskType(name=name, scorer_kind=kind, description=desc))
    session.commit()
