from __future__ import annotations

from typing import Callable

from sqlalchemy.orm import Session

from .check_output import check_outputs
from .execution import execute_run
from .models import Run, RunEvent
from .report import finalize_report
from .selection import select_candidates


PIPELINE_STEPS = (
    "analyze_workload",
    "load_evidence",
    "filter_candidates",
    "rank_candidates",
    "execute",
    "check_output",
    "compare_baseline",
    "explain",
)

EventEmitter = Callable[[str, str, dict | None], None]


def make_event_writer(session: Session, run: Run) -> EventEmitter:
    def emit(step: str, message: str, payload: dict | None = None) -> None:
        next_sequence = (
            max(
                (
                    event.sequence
                    for event in session.query(RunEvent)
                    .filter(RunEvent.run_id == run.id)
                    .all()
                ),
                default=0,
            )
            + 1
        )
        session.add(
            RunEvent(
                run_id=run.id,
                sequence=next_sequence,
                step=step,
                message=message,
                payload=payload or {},
            )
        )
        session.flush()

    return emit


def run_pipeline(
    session: Session,
    gateway,
    run: Run,
    *,
    emit: EventEmitter | None = None,
) -> dict:
    """Execute all eight spec pipeline steps and return the final report."""
    if run.id is None:
        raise ValueError("Run must be persisted before running the pipeline")

    writer = emit or make_event_writer(session, run)

    writer("analyze_workload", "Workload request accepted.",
           {"task_type_id": run.task_type_id, "sample_count": len(run.sample_inputs)})

    writer("load_evidence", "Loading stored benchmark evidence and price snapshots.")
    decisions = select_candidates(session, run)
    session.flush()

    eligible = [decision for decision in decisions if decision.eligible]
    excluded = [decision for decision in decisions if not decision.eligible]
    writer(
        "filter_candidates",
        f"{len(excluded)} of {len(decisions)} candidates excluded.",
        {"excluded": [
            {
                "model_id": f"m_{decision.model_id}",
                "reasons": list(decision.exclusion_reasons or []),
            }
            for decision in excluded
        ]},
    )
    writer(
        "rank_candidates",
        f"{len(eligible)} eligible candidates ranked on {run.preference}.",
        {"eligible_count": len(eligible), "preference": run.preference},
    )

    execute_summary = execute_run(session, gateway, run, emit=writer)
    check_outputs(session, gateway, run, emit=writer)

    report = finalize_report(session, run, emit=writer)
    session.commit()
    return report


execute_pipeline = run_pipeline

