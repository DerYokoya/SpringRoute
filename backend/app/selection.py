from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import (
    Benchmark,
    EvidenceSummary,
    Model,
    PriceSnapshot,
    Run,
    RunCandidateDecision,
    TaskType,
)
from .registry import latest_price_snapshot

PREFERENCES = {"cost_first", "latency_first", "energy_first"}
SIZE_FACTORS = {
    "small": Decimal(1),
    "medium": Decimal(10),
    "large": Decimal(100),
}
MEDIUM_FACTOR_RANGE = (5, 20)
_MILLION = Decimal(1_000_000)
_INPUT_WEIGHT = Decimal("0.1")


@dataclass(frozen=True)
class CandidateInput:
    model: Model
    evidence: EvidenceSummary | None
    price_snapshot: PriceSnapshot | None


@dataclass(frozen=True)
class CandidateDecision:
    model: Model
    price_snapshot: PriceSnapshot | None
    eligible: bool
    exclusion_reasons: tuple[str, ...]
    quality_score: Decimal | None
    cases_scored: int | None
    p95_latency_ms: int | None
    estimated_cost_per_request: Decimal | None
    energy_index: Decimal | None
    mean_input_tokens: Decimal | None
    mean_output_tokens: Decimal | None
    evidence_label: str | None
    rank: int | None = None

    def __post_init__(self) -> None:
        # Invariant 6: a Quality score never exists without its case count and label.
        if self.quality_score is not None and (
            self.cases_scored is None or self.evidence_label is None
        ):
            raise ValueError(
                f"Quality score for {self.model.openrouter_id} requires "
                "cases_scored and evidence_label"
            )


def _estimated_cost(
    evidence: EvidenceSummary | None,
    price: PriceSnapshot | None,
) -> Decimal | None:
    if (
        evidence is None
        or evidence.mean_input_tokens is None
        or evidence.mean_output_tokens is None
        or price is None
        or price.input_price_per_mtok is None
        or price.output_price_per_mtok is None
    ):
        return None
    return (
        price.input_price_per_mtok * evidence.mean_input_tokens
        + price.output_price_per_mtok * evidence.mean_output_tokens
    ) / _MILLION


def _energy_index(
    model: Model,
    evidence: EvidenceSummary | None,
    *,
    medium_factor: Decimal = SIZE_FACTORS["medium"],
) -> Decimal | None:
    if (
        not model.size_known
        or evidence is None
        or evidence.mean_input_tokens is None
        or evidence.mean_output_tokens is None
    ):
        return None
    factor = (
        medium_factor
        if model.size_class == "medium"
        else SIZE_FACTORS.get(model.size_class)
    )
    if factor is None:
        return None
    return factor * (
        evidence.mean_output_tokens + _INPUT_WEIGHT * evidence.mean_input_tokens
    )


def _decision_energy_index(
    decision: CandidateDecision,
    medium_factor: Decimal,
) -> Decimal | None:
    if (
        not decision.model.size_known
        or decision.mean_input_tokens is None
        or decision.mean_output_tokens is None
    ):
        return None
    factor = (
        medium_factor
        if decision.model.size_class == "medium"
        else SIZE_FACTORS.get(decision.model.size_class)
    )
    if factor is None:
        return None
    return factor * (
        decision.mean_output_tokens + _INPUT_WEIGHT * decision.mean_input_tokens
    )


def filter_candidates(
    candidates: Sequence[CandidateInput],
    *,
    task_name: str,
    min_quality: Decimal | None,
    max_cost_per_request: Decimal | None,
    max_latency_ms: int | None,
    preference: str,
    allow_list: Sequence[str] | None,
) -> list[CandidateDecision]:
    if preference not in PREFERENCES:
        raise ValueError(f"Unsupported preference: {preference}")

    cost_required = max_cost_per_request is not None or preference == "cost_first"
    latency_required = max_latency_ms is not None or preference == "latency_first"
    decisions: list[CandidateDecision] = []

    for candidate in candidates:
        model = candidate.model
        evidence = candidate.evidence
        cost = _estimated_cost(evidence, candidate.price_snapshot)
        energy = _energy_index(model, evidence)
        quality = evidence.quality_score if evidence is not None else None
        cases_scored = evidence.cases_scored if evidence is not None else None
        latency = evidence.p95_latency_ms if evidence is not None else None
        reasons: list[str] = []

        if task_name not in model.supported_task_types:
            reasons.append("task_unsupported")
        # The API accepts both public m_N ids (what the UI sends) and raw
        # OpenRouter ids (what the benchmark tooling and tests use).
        if allow_list is not None and (
            model.openrouter_id not in allow_list
            and f"m_{model.id}" not in allow_list
        ):
            reasons.append("not_allow_listed")
        if (
            evidence is None
            or evidence.quality_score is None
            or evidence.cases_scored <= 0
            or (latency_required and evidence.p95_latency_ms is None)
        ):
            reasons.append("missing_evidence")
        if min_quality is not None and quality is not None and quality < min_quality:
            reasons.append("quality_below_min")
        if cost_required and cost is None:
            reasons.append("price_unknown")
        if (
            max_cost_per_request is not None
            and cost is not None
            and cost > max_cost_per_request
        ):
            reasons.append("cost_above_max")
        if (
            max_latency_ms is not None
            and latency is not None
            and latency > max_latency_ms
        ):
            reasons.append("latency_above_max")
        if preference == "energy_first" and energy is None:
            reasons.append("energy_index_unavailable")

        decisions.append(
            CandidateDecision(
                model=model,
                price_snapshot=candidate.price_snapshot,
                eligible=not reasons,
                exclusion_reasons=tuple(reasons),
                quality_score=quality,
                cases_scored=cases_scored,
                p95_latency_ms=latency,
                estimated_cost_per_request=cost,
                energy_index=energy,
                mean_input_tokens=(
                    evidence.mean_input_tokens if evidence is not None else None
                ),
                mean_output_tokens=(
                    evidence.mean_output_tokens if evidence is not None else None
                ),
                evidence_label=(
                    evidence.evidence_label if evidence is not None else None
                ),
            )
        )
    return decisions


def _ranking_key(
    decision: CandidateDecision,
    preference: str,
    *,
    medium_factor: Decimal = SIZE_FACTORS["medium"],
) -> tuple[Decimal | int, Decimal, int, str]:
    if preference == "cost_first":
        metric = decision.estimated_cost_per_request
    elif preference == "latency_first":
        metric = decision.p95_latency_ms
    else:
        metric = _decision_energy_index(decision, medium_factor)
    if metric is None or decision.quality_score is None or decision.cases_scored is None:
        raise ValueError(f"Eligible candidate {decision.model.openrouter_id} lacks ranking evidence")
    return (
        metric,
        -decision.quality_score,
        -decision.cases_scored,
        decision.model.openrouter_id,
    )


def rank_candidates(
    decisions: Sequence[CandidateDecision], preference: str
) -> list[CandidateDecision]:
    if preference not in PREFERENCES:
        raise ValueError(f"Unsupported preference: {preference}")
    eligible = [decision for decision in decisions if decision.eligible]
    excluded = [decision for decision in decisions if not decision.eligible]
    eligible.sort(key=lambda decision: _ranking_key(decision, preference))
    return [
        *(replace(decision, rank=index) for index, decision in enumerate(eligible, 1)),
        *(replace(decision, rank=None) for decision in excluded),
    ]


def infeasible_reasons(
    decisions: Sequence[CandidateDecision],
) -> dict[str, list[str]] | None:
    """Invariant 4: no eligible candidate means infeasible, never a relaxed pick.

    Returns None when at least one candidate is eligible; otherwise every
    candidate id mapped to every one of its exclusion reasons.
    """
    if any(decision.eligible for decision in decisions):
        return None
    return {
        decision.model.openrouter_id: list(decision.exclusion_reasons)
        for decision in decisions
    }


def energy_sensitivity(
    decisions: Sequence[CandidateDecision],
) -> dict[str, object]:
    eligible = [
        decision
        for decision in decisions
        if decision.eligible and decision.energy_index is not None
    ]
    baseline = [
        decision.model.openrouter_id
        for decision in sorted(
            eligible,
            key=lambda decision: _ranking_key(decision, "energy_first"),
        )
    ]
    alternative_rankings = []
    for factor in MEDIUM_FACTOR_RANGE:
        alternative_rankings.append(
            [
                decision.model.openrouter_id
                for decision in sorted(
                    eligible,
                    key=lambda decision: _ranking_key(
                        decision,
                        "energy_first",
                        medium_factor=Decimal(factor),
                    ),
                )
            ]
        )
    return {
        "medium_factor_range": list(MEDIUM_FACTOR_RANGE),
        "ranking_changes": any(order != baseline for order in alternative_rankings),
    }


def select_candidates(
    session: Session,
    run: Run,
) -> list[RunCandidateDecision]:
    if run.id is None:
        raise ValueError("Run must be persisted before selecting candidates")
    task = session.get(TaskType, run.task_type_id)
    if task is None:
        raise ValueError(f"Run {run.id} references a missing task type")
    benchmark = session.scalar(
        select(Benchmark)
        .where(Benchmark.task_type_id == task.id)
        .order_by(Benchmark.version.desc(), Benchmark.id.desc())
        .limit(1)
    )
    if benchmark is None:
        raise ValueError(f"Task type {task.name} has no benchmark")

    evidence_by_model: dict[int, EvidenceSummary] = {}
    for evidence in session.scalars(
        select(EvidenceSummary)
        .where(EvidenceSummary.benchmark_id == benchmark.id)
        .order_by(EvidenceSummary.computed_at.desc(), EvidenceSummary.id.desc())
    ):
        evidence_by_model.setdefault(evidence.model_id, evidence)

    candidates = []
    for model in session.scalars(
        select(Model).where(Model.enabled.is_(True)).order_by(Model.id)
    ):
        candidates.append(
            CandidateInput(
                model=model,
                evidence=evidence_by_model.get(model.id),
                price_snapshot=latest_price_snapshot(session, model.id),
            )
        )

    filtered = filter_candidates(
        candidates,
        task_name=task.name,
        min_quality=run.min_quality,
        max_cost_per_request=run.max_cost_per_request,
        max_latency_ms=run.max_latency_ms,
        preference=run.preference,
        allow_list=run.allow_list,
    )
    ranked = rank_candidates(filtered, run.preference)
    run.energy_assumptions = {
        "formula": "size_factor * (mean_output_tokens + 0.1 * mean_input_tokens)",
        "size_factors": {name: int(value) for name, value in SIZE_FACTORS.items()},
        "input_weight": float(_INPUT_WEIGHT),
        "medium_factor_sensitivity": energy_sensitivity(ranked),
        "unit": "relative index, not kWh or CO2",
    }

    existing = {
        row.model_id: row
        for row in session.scalars(
            select(RunCandidateDecision).where(RunCandidateDecision.run_id == run.id)
        )
    }
    persisted: list[RunCandidateDecision] = []
    for decision in ranked:
        row = existing.get(decision.model.id)
        if row is None:
            row = RunCandidateDecision(run_id=run.id, model_id=decision.model.id)
            session.add(row)
        row.price_snapshot_id = (
            decision.price_snapshot.id if decision.price_snapshot is not None else None
        )
        row.eligible = decision.eligible
        row.rank = decision.rank
        row.exclusion_reasons = list(decision.exclusion_reasons)
        row.quality_score = decision.quality_score
        row.cases_scored = decision.cases_scored
        row.p95_latency_ms = decision.p95_latency_ms
        row.estimated_cost_per_request = decision.estimated_cost_per_request
        row.energy_index = decision.energy_index
        row.evidence_label = decision.evidence_label
        persisted.append(row)
    session.flush()
    return persisted