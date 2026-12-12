"""Registry seed (T4), including the selected paid Baseline.
Ids and prices are sourced from OpenRouter's model list (see verify_ids).
LFM3-1.7B: prompts/outputs may be retained and used for training, so only
synthetic data may be sent to it."""
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .invariants import check_single_baseline
from .models import Model, PriceSnapshot

TASKS = ["classification", "summarization", "extraction", "constrained_qa"]
SOURCE = "OpenRouter /api/v1/models, captured 2026-12-11"

SEED = [
    dict(openrouter_id="recursive/flint-v1.1:free", display_name="Recursive: Flint 1.1",
         maker="Recursive", size_class="small", active_parameters_b=Decimal("2.5"),
         size_known=True, context_window=262_144, is_free=True, is_baseline=False,
         input_price_per_mtok=Decimal(0), output_price_per_mtok=Decimal(0)),
    dict(openrouter_id="meta/muse-ember-1.1:free", display_name="Meta: Muse Ember 1.1",
         maker="Meta", size_class=None, active_parameters_b=None,
         size_known=False, context_window=1_048_576, is_free=True, is_baseline=False,
         input_price_per_mtok=Decimal(0), output_price_per_mtok=Decimal(0)),
    dict(openrouter_id="liquid/lfm-3-1.7b:free", display_name="LiquidAI: LFM3-1.7B",
         maker="LiquidAI", size_class="small", active_parameters_b=Decimal("1.7"),
         size_known=True, context_window=262_144, is_free=True, is_baseline=False,
         input_price_per_mtok=Decimal(0), output_price_per_mtok=Decimal(0)),
    dict(openrouter_id="meta-llama/llama-3.1-8b-instruct",
         display_name="Meta: Llama 3.1 8B Instruct", maker="Meta",
         size_class="small", active_parameters_b=Decimal("8"), size_known=True,
         context_window=131_072, is_free=False, is_baseline=False,
         input_price_per_mtok=Decimal("0.05"), output_price_per_mtok=Decimal("0.08")),
    dict(openrouter_id="mistralai/mistral-small-3.2-24b-instruct",
         display_name="Mistral: Mistral Small 3.2 24B", maker="Mistral AI",
         size_class="medium", active_parameters_b=Decimal("24"), size_known=True,
         context_window=131_072, is_free=False, is_baseline=False,
         input_price_per_mtok=Decimal("0.075"), output_price_per_mtok=Decimal("0.20")),
    dict(openrouter_id="meta-llama/llama-3.3-70b-instruct",
         display_name="Meta: Llama 3.3 70B Instruct", maker="Meta",
         size_class="medium", active_parameters_b=Decimal("70"), size_known=True,
         context_window=131_072, is_free=False, is_baseline=False,
         input_price_per_mtok=Decimal("0.59"), output_price_per_mtok=Decimal("0.79")),
    dict(openrouter_id="nousresearch/hermes-4-405b",
         display_name="Nous: Hermes 4 405B", maker="Nous Research",
         size_class="large", active_parameters_b=Decimal("405"), size_known=True,
         context_window=131_072, is_free=False, is_baseline=True,
         input_price_per_mtok=Decimal("1.00"), output_price_per_mtok=Decimal("3.00")),
]

JUDGE_SEED = dict(
    openrouter_id="google/gemma-4-31b-it",
    display_name="Google: Gemma 4 31B (judge only)",
    maker="Google",
    size_class="medium",
    active_parameters_b=Decimal("30.7"),
    size_known=True,
    context_window=262_144,
    is_free=False,
    is_baseline=False,
    input_price_per_mtok=Decimal("0.20"),
    output_price_per_mtok=Decimal("0.40"),
)


def latest_price_snapshot(session: Session, model_id: int) -> PriceSnapshot | None:
    """Newest append-only price row for one model. captured_at wins, then id."""
    return session.scalar(
        select(PriceSnapshot)
        .where(PriceSnapshot.model_id == model_id)
        .order_by(PriceSnapshot.captured_at.desc(), PriceSnapshot.id.desc())
        .limit(1)
    )


def seed_registry(session: Session) -> None:
    now = datetime.now(timezone.utc)
    rows = [(row, TASKS, True) for row in SEED]
    rows.append((JUDGE_SEED, ["summarization"], False))

    for existing_baseline in session.scalars(
        select(Model).where(Model.is_baseline.is_(True))
    ):
        existing_baseline.is_baseline = False
    session.flush()

    for row, supported_task_types, enabled in rows:
        input_price = row["input_price_per_mtok"]
        output_price = row["output_price_per_mtok"]
        model_values = {
            key: value
            for key, value in row.items()
            if key not in {"input_price_per_mtok", "output_price_per_mtok"}
        }
        m = session.scalar(
            select(Model).where(Model.openrouter_id == row["openrouter_id"])
        )
        if m is None:
            m = Model(
                enabled=enabled,
                supported_task_types=supported_task_types,
                **model_values,
            )
        else:
            for key, value in model_values.items():
                setattr(m, key, value)
            m.enabled = enabled
            m.supported_task_types = supported_task_types
        session.add(m)
        session.flush()

        latest_snapshot = latest_price_snapshot(session, m.id)
        if (
            latest_snapshot is None
            or latest_snapshot.input_price_per_mtok != input_price
            or latest_snapshot.output_price_per_mtok != output_price
            or latest_snapshot.source != SOURCE
        ):
            session.add(
                PriceSnapshot(
                    model_id=m.id,
                    input_price_per_mtok=input_price,
                    output_price_per_mtok=output_price,
                    source=SOURCE,
                    captured_at=now,
                )
            )
    session.commit()
    check_single_baseline(session)


def verify_ids(session: Session, openrouter_model_ids: set[str]) -> list[str]:
    """Return registry ids missing from OpenRouter's /models list."""
    return [i for i in session.scalars(select(Model.openrouter_id)) if i not in openrouter_model_ids]
