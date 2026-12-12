import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.check_output import check_outputs
from app.execution import execute_run
from app.models import Model, PriceSnapshot, RunExecution
from app.report import build_report, compare_baseline, finalize_report
from app.selection import select_candidates
from tests.test_check_output import JudgeGateway, _summarization_run
from tests.test_execution import FIRST, SECOND, ScriptedGateway, _model_id, _rows, _setup

BASELINE = "nousresearch/hermes-4-405b"  # $1.00 / $3.00 per Mtok


def _executed(**kwargs):
    session, run = _setup(**kwargs)
    execute_run(session, ScriptedGateway(), run)
    session.commit()
    return session, run


def test_paid_baseline_gives_dollars_and_percentage():
    session, run = _executed(samples=("s0", "s1"))
    result = compare_baseline(session, run)
    cc = result["cost_comparison"]
    # selected: 2 x (0.075*1000 + 0.20*100)/1e6 ; baseline: 2 x (1.00*1000 + 3.00*100)/1e6
    assert cc["selected_usd"] == pytest.approx(0.00019)
    assert cc["baseline_usd"] == pytest.approx(0.0026)
    assert cc["percent_saving"] == pytest.approx(92.69)
    assert cc["per_request_selected_usd"] == pytest.approx(0.000095) and cc["requests"] == 2
    assert result["is_free"] is False and "Estimate" in cc["basis"]


def test_invariant7_free_baseline_never_shows_a_percentage():
    session, run = _executed()
    baseline = session.scalar(select(Model).where(Model.is_baseline.is_(True)))
    baseline.is_free = True
    session.add(PriceSnapshot(model_id=baseline.id, input_price_per_mtok=Decimal(0),
                              output_price_per_mtok=Decimal(0), source="free",
                              captured_at=session.get(PriceSnapshot, run.baseline_price_snapshot_id or 1).captured_at))
    session.commit()
    result = compare_baseline(session, run)
    assert result["is_free"] is True
    assert result["cost_comparison"]["percent_saving"] is None
    assert result["cost_comparison"]["selected_usd"] is not None  # dollars still shown


def test_free_priced_baseline_with_zero_cost_does_not_divide_by_zero():
    session, run = _executed()
    baseline = session.scalar(select(Model).where(Model.is_baseline.is_(True)))
    snap = session.scalar(select(PriceSnapshot).where(PriceSnapshot.model_id == baseline.id))
    snap.input_price_per_mtok = snap.output_price_per_mtok = Decimal(0)
    session.commit()
    cc = compare_baseline(session, run)["cost_comparison"]
    assert cc["baseline_usd"] == 0 and cc["percent_saving"] is None


def test_unknown_cost_gives_no_percentage():
    session, run = _setup(samples=("s0",))
    execute_run(session, ScriptedGateway(tokens=(None, None)), run)
    cc = compare_baseline(session, run)["cost_comparison"]
    assert cc["selected_usd"] is None and cc["baseline_usd"] is None
    assert cc["percent_saving"] is None and cc["unavailable_reason"]


def test_failed_attempt_with_unknown_cost_makes_the_total_unknown_not_zero():
    session, run = _setup(samples=("s0", "s1"))
    execute_run(session, ScriptedGateway({(FIRST, "s1"): "hard_failure"}, tokens=(1000, 100)), run)
    # hard_failure rows from the scripted gateway carry no tokens -> cost unknown, never zero
    cc = compare_baseline(session, run)["cost_comparison"]
    assert cc["selected_usd"] is None and cc["percent_saving"] is None


def test_invariant8_run_stores_baseline_and_snapshot_and_keeps_them_when_prices_change():
    session, run = _executed(samples=("s0",))
    first = compare_baseline(session, run)
    stored = (run.baseline_model_id, run.baseline_price_snapshot_id)
    assert all(v is not None for v in stored)
    baseline = session.scalar(select(Model).where(Model.is_baseline.is_(True)))
    from datetime import datetime, timezone
    session.add(PriceSnapshot(model_id=baseline.id, input_price_per_mtok=Decimal(9),
                              output_price_per_mtok=Decimal(9), source="later",
                              captured_at=datetime.now(timezone.utc)))
    session.commit()
    again = compare_baseline(session, run)
    assert again["price_snapshot_id"] == first["price_snapshot_id"]
    assert again["cost_comparison"] == first["cost_comparison"]
    assert (run.baseline_model_id, run.baseline_price_snapshot_id) == stored


def test_report_has_the_spec_shape_and_is_json_serializable():
    session, run = _executed(samples=("s0", "s1"))
    report = finalize_report(session, run)
    json.dumps(report)  # no Decimals or ORM objects
    assert set(report) >= {"run_id", "status", "outcome", "request", "selected_model_id", "decisions",
                           "executions", "retry", "baseline", "energy", "warnings", "infeasible_reasons"}
    assert report["run_id"] == f"run_{run.id}" and report["outcome"] == "completed"
    assert report["selected_model_id"] == f"m_{_model_id(session, FIRST)}"
    assert report["decisions"][0]["rank"] == 1
    assert [e["sample_index"] for e in report["executions"]] == [0, 1]
    assert report["energy"]["assumptions"] == {"factors": {"small": 1, "medium": 10, "large": 100}, "input_weight": 0.1}
    assert report["energy"]["sensitivity"]["medium_factor_range"] == [5, 20]
    assert report["infeasible_reasons"] is None and report["retry"] == {"used": False, "trigger": None, "model_id": None}
    assert run.report == report  # stored for later explanation


def test_invariant6_every_serialized_quality_has_case_count_and_label():
    session, run = _executed()
    report = finalize_report(session, run)
    for block in [*report["decisions"], report["baseline"]]:
        if block["quality_score"] is not None:
            assert block["cases_scored"] and block["evidence_label"] in {"cached", "live"}
        else:
            assert block["cases_scored"] is None and block["evidence_label"] is None


def test_invariant4_infeasible_report_lists_every_candidate_and_reason():
    session, run = _setup()
    from decimal import Decimal as D
    run.min_quality = D(1)
    session.commit()
    select_candidates(session, run)
    execute_run(session, ScriptedGateway(), run)
    events = []
    report = finalize_report(session, run, emit=lambda s, m, p: events.append(s))
    assert report["outcome"] == "infeasible" and report["selected_model_id"] is None
    assert report["executions"] == []
    reasons = report["infeasible_reasons"]
    assert len(reasons) == session.query(Model).filter(Model.enabled.is_(True)).count()
    assert all(r for r in reasons.values())
    assert report["baseline"]["model_id"] and report["baseline"]["cost_comparison"]["selected_usd"] is None
    assert events == ["compare_baseline", "explain"]  # infeasible still emits both
    assert "not relaxed" in report["explanation"]


def test_retry_warnings_and_cost_mismatch_are_reported():
    session, run = _summarization_run()
    run.max_latency_ms = 100
    session.commit()
    execute_run(session, ScriptedGateway({(FIRST, "s1"): "unavailable_rate_limit"}, reported_cost=Decimal("0.5")), run)
    check_outputs(session, JudgeGateway(["0"]), run)
    report = finalize_report(session, run)
    assert report["retry"] == {"used": True, "trigger": "unavailable_rate_limit",
                               "model_id": f"m_{_model_id(session, SECOND)}"}
    kinds = {w["kind"] for w in report["warnings"]}
    assert {"low_judge_score", "latency_above_max", "cost_mismatch"} <= kinds
    assert "single Retry" in report["explanation"] and report["outcome"] == "completed"


def test_explanation_for_free_baseline_never_mentions_a_percentage():
    session, run = _executed()
    baseline = session.scalar(select(Model).where(Model.is_baseline.is_(True)))
    baseline.is_free = True
    session.commit()
    report = finalize_report(session, run)
    assert report["baseline"]["cost_comparison"]["percent_saving"] is None
    assert "%" not in report["explanation"] and "Baseline is free" in report["explanation"]


def test_failed_run_explanation_names_the_failure_not_a_ranking():
    session, run = _setup()
    gateway = ScriptedGateway({(FIRST, "s0"): "unavailable_rate_limit", (SECOND, "s0"): "unavailable_call_error"})
    execute_run(session, gateway, run)
    report = finalize_report(session, run)
    text = report["explanation"]
    assert report["outcome"] == "failed"
    assert "ranked first" not in text and "None" not in text
    assert "Sample 1 failed" in text and "rate limited" in text
    assert "single Retry" in text and "timed out" in text
    assert "0 of 3 samples completed" in text and "not relaxed" in text


def test_failed_run_without_a_second_candidate_says_no_retry_was_possible():
    session, run = _setup(with_second=False)
    execute_run(session, ScriptedGateway({(FIRST, "s1"): "hard_failure"}), run)
    text = finalize_report(session, run)["explanation"]
    assert "No Retry was possible" in text and "1 of 3 samples completed" in text


def test_failed_run_that_never_executed_has_a_plain_explanation():
    session, run = _setup()
    run.outcome = "failed"  # as run_pipeline_safely leaves a Run that crashed early
    session.commit()
    report = finalize_report(session, run)
    assert report["selected_model_id"] is None
    assert "failed before any sample ran" in report["explanation"]
    assert "None" not in report["explanation"]
