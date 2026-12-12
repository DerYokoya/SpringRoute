from __future__ import annotations

import logging
from typing import Callable

from sqlalchemy import func, select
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

log = logging.getLogger(__name__)

EventEmitter = Callable[[str, str, dict | None], None]


def make_event_writer(session: Session, run: Run) -> EventEmitter:
    """Writes one run_events row per call and commits it, so a live stream sees it."""

    def emit(step: str, message: str, payload: dict | None = None) -> None:
        last = session.scalar(
            select(func.max(RunEvent.sequence)).where(RunEvent.run_id == run.id)
        )
        session.add(
            RunEvent(
                run_id=run.id,
                sequence=(last or 0) + 1,
                step=step,
                message=message,
                payload=payload or {},
            )
        )
        session.commit()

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

    execute_run(session, gateway, run, emit=writer)
    # execute_run marks the Run done; keep it `running` until the report exists so a
    # live stream never ends before the check, comparison and explanation steps.
    run.status = "running"
    check_outputs(session, gateway, run, emit=writer)

    report = finalize_report(session, run, emit=writer, status="done")
    run.status = "done"
    session.commit()
    return report


execute_pipeline = run_pipeline


def run_pipeline_safely(session_factory, gateway_factory, run_id: int) -> None:
    """Background entry point: never leaves a Run stuck in `running`.

    Any failure ends the Run as `failed` with a visible `error` event. Details
    go to the server log, not the event stream.
    """
    gateway = None
    with session_factory() as session:
        run = session.get(Run, run_id)
        if run is None:
            return
        try:
            run.status = "running"
            session.commit()
            gateway = gateway_factory()
            run_pipeline(session, gateway, run)
        except Exception as exc:  # noqa: BLE001 - boundary: report, don't crash the thread
            log.exception("Run %s failed", run_id)
            session.rollback()
            run = session.get(Run, run_id)
            run.status = "running"  # stays running until the error event and report exist
            run.outcome = "failed"
            session.commit()
            try:
                make_event_writer(session, run)(
                    "error",
                    f"The run could not be completed ({type(exc).__name__}).",
                    {"error_type": type(exc).__name__},
                )
                finalize_report(session, run, status="done")
            except Exception:  # noqa: BLE001
                log.exception("Could not finish the failure report for run %s", run_id)
                session.rollback()
                run = session.get(Run, run_id)
            run.status = "done"
            run.outcome = "failed"
            session.commit()
        finally:
            if gateway is not None and hasattr(gateway, "close"):
                gateway.close()
