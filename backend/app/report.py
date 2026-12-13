"""T15: Baseline comparison (`compare_baseline`) and the report (`explain`).

The report is the JSON contract of GET /runs/{id} in docs/SPEC.md. Ids are
serialized as run_N / m_N / ps_N. It is built only from stored rows, so it can
be rebuilt later and explains the same decision (invariant 8).
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .check_output import UNAVAILABLE_PREFIX
from .execution import compute_cost, cost_crosscheck
from .models import (
    Benchmark,
    EvidenceSummary,
    Model,
    PriceSnapshot,
    Run,
    RunCandidateDecision,
    RunExecution,
    TaskType,
)
from .registry import latest_price_snapshot
from .selection import _INPUT_WEIGHT, SIZE_FACTORS, infeasible_reasons  # noqa: F401

ENERGY_FORMULA = "size_factor x (output_tokens + 0.1 x input_tokens)"
COST_BASIS = (
    "Estimate: the Selected model's recorded tokens priced at the Baseline's "
    "Price snapshot. The Baseline was not called."
)
Emit = Callable[[str, str, dict], None]


def run_ref(i: int) -> str:
    return f"run_{i}"


def model_ref(i: int | None) -> str | None:
    return None if i is None else f"m_{i}"


def snapshot_ref(i: int | None) -> str | None:
    return None if i is None else f"ps_{i}"


def _num(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _latest_benchmark_ids(session: Session, run: Run) -> list[int]:
    return list(
        session.scalars(
            select(Benchmark.id)
            .where(Benchmark.task_type_id == run.task_type_id)
            .order_by(Benchmark.version.desc(), Benchmark.id.desc())
        )
    )


def compare_baseline(session: Session, run: Run, *, emit: Emit | None = None) -> dict:
    """Compare the Run's cost with the single configured Baseline.

    Stores the Baseline model and the Price snapshot used on the Run
    (invariant 8). A snapshot already stored is reused, never replaced by a
    newer price. `percent_saving` is null while the Baseline is free
    (invariant 7), and whenever either cost is unknown.
    """
    baseline = (
        session.get(Model, run.baseline_model_id)
        if run.baseline_model_id is not None
        else session.scalar(
            select(Model).where(Model.is_baseline.is_(True), Model.enabled.is_(True))
        )
    )
    if baseline is None:
        if emit:
            emit("compare_baseline", "No Baseline configured; comparison skipped.", {})
        return {
            "model_id": None, "price_snapshot_id": None, "is_free": None,
            "cost_comparison": None, "quality_score": None, "cases_scored": None,
            "evidence_label": None,
        }
    snapshot = (
        session.get(PriceSnapshot, run.baseline_price_snapshot_id)
        if run.baseline_price_snapshot_id is not None
        else latest_price_snapshot(session, baseline.id)
    )
    run.baseline_model_id = baseline.id
    run.baseline_price_snapshot_id = snapshot.id if snapshot is not None else None

    rows = session.scalars(
        select(RunExecution).where(RunExecution.run_id == run.id).order_by(RunExecution.id)
    ).all()
    successes = [r for r in rows if r.outcome == "success"]

    selected_usd: Decimal | None = None
    baseline_usd: Decimal | None = None
    reason: str | None = None
    if not rows:
        reason = "no executions to compare"
    else:
        costs = [r.computed_cost for r in rows]  # every attempt is real spend
        selected_usd = None if any(c is None for c in costs) else sum(costs, Decimal(0))
        base_costs = [compute_cost(snapshot, r.input_tokens, r.output_tokens) for r in successes]
        baseline_usd = (
            sum(base_costs, Decimal(0)) if successes and all(c is not None for c in base_costs) else None
        )
        if selected_usd is None or baseline_usd is None:
            reason = "cost unavailable for at least one execution or the Baseline price"

    percent: Decimal | None = None
    if (
        not baseline.is_free  # invariant 7
        and selected_usd is not None
        and baseline_usd is not None
        and baseline_usd > 0
    ):
        percent = ((baseline_usd - selected_usd) / baseline_usd * 100).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    evidence = None
    benchmark_ids = _latest_benchmark_ids(session, run)
    if benchmark_ids:
        evidence = session.scalar(
            select(EvidenceSummary)
            .where(
                EvidenceSummary.model_id == baseline.id,
                EvidenceSummary.benchmark_id == benchmark_ids[0],
            )
            .order_by(EvidenceSummary.computed_at.desc(), EvidenceSummary.id.desc())
            .limit(1)
        )
    has_quality = evidence is not None and evidence.quality_score is not None
    n = len(successes)
    result = {
        "model_id": model_ref(baseline.id),
        "display_name": baseline.display_name,
        "price_snapshot_id": snapshot_ref(run.baseline_price_snapshot_id),
        "is_free": baseline.is_free,
        "cost_comparison": {
            "selected_usd": _num(selected_usd),
            "baseline_usd": _num(baseline_usd),
            "percent_saving": _num(percent),
            "per_request_selected_usd": _num(selected_usd / n) if selected_usd is not None and n else None,
            "per_request_baseline_usd": _num(baseline_usd / n) if baseline_usd is not None and n else None,
            "requests": n,
            "basis": COST_BASIS,
            "unavailable_reason": reason,
        },
        # Quality only ever travels with its case count and label (invariant 6).
        "quality_score": _num(evidence.quality_score) if has_quality else None,
        "cases_scored": evidence.cases_scored if has_quality else None,
        "evidence_label": evidence.evidence_label if has_quality else None,
    }
    if emit:
        cc = result["cost_comparison"]
        if percent is not None:
            msg = f"Selected ${cc['selected_usd']:.6f} vs Baseline ${cc['baseline_usd']:.6f} ({percent}% saving)."
        elif baseline.is_free:
            msg = "Baseline is free: dollar amounts only, no percentage saving."
        else:
            msg = "Cost comparison unavailable."
        emit("compare_baseline", msg, {"baseline_model_id": result["model_id"]})
    session.flush()
    return result


def _decision(row: RunCandidateDecision, names: dict[int, str]) -> dict:
    if row.quality_score is not None and (row.cases_scored is None or row.evidence_label is None):
        raise ValueError("Quality score without case count and evidence label")  # invariant 6
    return {
        "model_id": model_ref(row.model_id),
        "display_name": names.get(row.model_id),
        "eligible": row.eligible,
        "rank": row.rank,
        "exclusion_reasons": list(row.exclusion_reasons or []),
        "quality_score": _num(row.quality_score),
        "cases_scored": row.cases_scored,
        "evidence_label": row.evidence_label,
        "p95_latency_ms": row.p95_latency_ms,
        "estimated_cost_per_request": _num(row.estimated_cost_per_request),
        "energy_index": _num(row.energy_index),
        "price_snapshot_id": snapshot_ref(row.price_snapshot_id),
    }


def _execution(row: RunExecution) -> dict:
    return {
        "attempt": row.attempt,
        "model_id": model_ref(row.model_id),
        "sample_index": row.sample_index,
        "outcome": row.outcome,
        "output": row.output,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "latency_ms": row.latency_ms,
        "computed_cost": _num(row.computed_cost),
        "provider_reported_cost": _num(row.provider_reported_cost),
        "cost_check": cost_crosscheck(row.computed_cost, row.provider_reported_cost),
        "served_host": row.served_host,
        "judge_score": _num(row.judge_score),
        "warning": row.warning,
        "constraint_violations": list(row.constraint_violations or []),
    }


def _warnings(executions: list[dict]) -> list[dict]:
    found: list[dict] = []
    for e in executions:
        base = {"sample_index": e["sample_index"], "attempt": e["attempt"], "model_id": e["model_id"]}
        if e["warning"] and e["warning"].startswith(UNAVAILABLE_PREFIX):
            found.append({**base, "kind": "check_unavailable", "message": e["warning"]})
        elif e["warning"]:
            found.append({**base, "kind": "low_judge_score", "message": e["warning"]})
        for violation in e["constraint_violations"]:
            found.append({**base, "kind": violation, "message": f"Observed value breached the cap ({violation})."})
        if e["cost_check"] == "mismatch":
            found.append({**base, "kind": "cost_mismatch",
                          "message": "Computed cost differs from the provider-reported cost."})
    return found


_FAILURE_WORDS = {
    "hard_failure": "the model rejected the request or returned no usable text",
    "unavailable_rate_limit": "the provider rate limited the request",
    "unavailable_call_error": "the provider timed out or returned an error",
}


def _explain_failed(report: dict, name) -> str:
    """A failed Run has no (reliable) selected model, so it never reads as a ranking."""
    executions = report["executions"]
    answered = len({e["sample_index"] for e in executions if e["outcome"] == "success"})
    if not executions:
        return (
            "The run failed before any sample ran, so there is no output. "
            "The limits were not relaxed."
        )
    failures = [e for e in executions if e["outcome"] != "success"]
    if not failures:
        return (
            f"All {answered} samples answered, but the run stopped before it finished, "
            "so the report is incomplete."
        )
    why = lambda e: _FAILURE_WORDS.get(e["outcome"], "the call failed")  # noqa: E731
    first = failures[0]
    parts = [f"Sample {first['sample_index'] + 1} failed on {name(first['model_id'])}: {why(first)}."]
    retry = report["retry"]
    second = next((e for e in failures if e["attempt"] == 2), None) if retry["used"] else None
    if second is not None:
        parts.append(f"The single Retry on {name(second['model_id'])} failed too: {why(second)}.")
    elif not retry["used"]:
        parts.append("No Retry was possible because no other candidate passed the limits.")
    parts.append(
        f"{answered} of {report['sample_count']} samples completed. "
        "The limits were not relaxed to find another model."
    )
    return " ".join(parts)


def explain(report: dict, names: dict[str, str]) -> str:
    """One plain-language paragraph; it only restates what the report holds."""
    name = lambda ref: names.get(ref, ref)  # noqa: E731
    if report["outcome"] == "failed":
        return _explain_failed(report, name)
    if report["outcome"] == "infeasible":
        n = len(report["infeasible_reasons"] or {})
        return (
            f"No candidate satisfied every hard constraint, so nothing was run. "
            f"All {n} candidates were excluded; the limits were not relaxed."
        )
    eligible = [d for d in report["decisions"] if d["eligible"]]
    excluded = len(report["decisions"]) - len(eligible)
    parts = [
        f"{name(report['selected_model_id'])} ranked first of {len(eligible)} eligible "
        f"candidates ({excluded} excluded) on the {report['request']['preference']} preference."
    ]
    if report["retry"]["used"]:
        parts.append(
            f"A single Retry moved to {name(report['retry']['model_id'])} after {report['retry']['trigger']}."
        )
    cc = (report["baseline"] or {}).get("cost_comparison")
    if cc and cc["selected_usd"] is not None and cc["baseline_usd"] is not None:
        tail = (
            f" ({cc['percent_saving']}% saving)" if cc["percent_saving"] is not None
            else " (Baseline is free; no percentage shown)" if report["baseline"]["is_free"] else ""
        )
        parts.append(f"Cost ${cc['selected_usd']:.6f} against ${cc['baseline_usd']:.6f} for the Baseline{tail}.")
    if report["warnings"]:
        parts.append(f"{len(report['warnings'])} warning(s) recorded; none changed the outcome.")
    parts.append("Quality is benchmark quality for this task type, not a claim about your data.")
    return " ".join(parts)


def build_report(session: Session, run: Run, *, status: str | None = None) -> dict:
    task = session.get(TaskType, run.task_type_id)
    names = {m.id: m.display_name for m in session.scalars(select(Model))}
    decisions = list(
        session.scalars(select(RunCandidateDecision).where(RunCandidateDecision.run_id == run.id))
    )
    decisions.sort(key=lambda d: (d.rank is None, d.rank or 0, d.model_id))
    executions = [
        _execution(r)
        for r in session.scalars(
            select(RunExecution)
            .where(RunExecution.run_id == run.id)
            .order_by(RunExecution.attempt, RunExecution.sample_index, RunExecution.id)
        )
    ]
    decision_dicts = [_decision(d, names) for d in decisions]

    retry_model = next((e["model_id"] for e in executions if e["attempt"] == 2), None)
    assumptions = run.energy_assumptions or {}
    sensitivity = assumptions.get("medium_factor_sensitivity")
    infeasible = None
    if run.outcome == "infeasible":
        infeasible = {
            model_ref(d.model_id): list(d.exclusion_reasons or []) for d in decisions
        }

    report = {
        "run_id": run_ref(run.id),
        "status": status or run.status,
        "outcome": run.outcome,
        "sample_count": len(run.sample_inputs or []),
        "request": {
            "task_type": task.name if task else None,
            "workload_template": run.workload_template,
            "sample_inputs": list(run.sample_inputs or []),
            "constraints": {
                "min_quality": _num(run.min_quality),
                "max_cost_per_request": _num(run.max_cost_per_request),
                "max_latency_ms": run.max_latency_ms,
            },
            "preference": run.preference,
            "allow_list": run.allow_list,
        },
        "selected_model_id": model_ref(run.selected_model_id),
        "decisions": decision_dicts,
        "executions": executions,
        "retry": {"used": run.retry_used, "trigger": run.retry_trigger, "model_id": retry_model},
        "baseline": compare_baseline(session, run),
        # Read from the assumptions stored on the Run, so later changes to the
        # constants never rewrite an old explanation (invariant 8).
        "energy": {
            "formula": ENERGY_FORMULA,
            "assumptions": {
                "factors": assumptions.get(
                    "size_factors", {k: int(v) for k, v in SIZE_FACTORS.items()}
                ),
                "input_weight": assumptions.get("input_weight", float(_INPUT_WEIGHT)),
            },
            "sensitivity": sensitivity,
            "unit": assumptions.get("unit", "relative index, not kWh or CO2"),
        },
        "warnings": _warnings(executions),
        "infeasible_reasons": infeasible,
    }
    report["explanation"] = explain(report, {model_ref(k): v for k, v in names.items()})
    return report


def finalize_report(
    session: Session, run: Run, *, emit: Emit | None = None, status: str | None = None
) -> dict:
    """compare_baseline then explain; stores the report on the Run."""
    compare_baseline(session, run, emit=emit)
    report = build_report(session, run, status=status)
    run.report = report
    if emit:
        emit("explain", report["explanation"], {"run_id": report["run_id"]})
    session.flush()
    return report
