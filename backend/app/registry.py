"""Registry seed (T4), free-only first pass. Flint 1.1 is the single Baseline.
Ids are as supplied by the developer and MUST be checked against OpenRouter's
own model list (see verify_ids). LFM3-1.7B: prompts/outputs may be retained and
used for training, so only synthetic data may be sent to it."""
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .invariants import check_single_baseline
from .models import Model, PriceSnapshot

TASKS = ["classification", "summarization"]
SOURCE = "openrouter free-models page (manual entry; confirm via API)"

SEED = [
    dict(openrouter_id="recursive/flint-v1.1:free", display_name="Recursive: Flint 1.1",
         maker="Recursive", size_class="small", active_parameters_b=Decimal("2.5"),
         size_known=True, context_window=262_000, is_baseline=True),
    dict(openrouter_id="meta/muse-ember-1.1:free", display_name="Meta: Muse Ember 1.1",
         maker="Meta", size_class=None, active_parameters_b=None,
         size_known=False, context_window=1_050_000, is_baseline=False),
    dict(openrouter_id="liquid/lfm-3-1.7b:free", display_name="LiquidAI: LFM3-1.7B",
         maker="LiquidAI", size_class="small", active_parameters_b=Decimal("1.7"),
         size_known=True, context_window=262_000, is_baseline=False),
]


def seed_registry(session: Session) -> None:
    now = datetime.now(timezone.utc)
    have = set(session.scalars(select(Model.openrouter_id)))
    for row in SEED:
        if row["openrouter_id"] in have:
            continue
        m = Model(is_free=True, enabled=True, supported_task_types=TASKS, **row)
        session.add(m)
        session.flush()
        session.add(PriceSnapshot(model_id=m.id, input_price_per_mtok=Decimal(0),
                                  output_price_per_mtok=Decimal(0), source=SOURCE, captured_at=now))
    session.commit()
    check_single_baseline(session)


def verify_ids(session: Session, openrouter_model_ids: set[str]) -> list[str]:
    """Return registry ids missing from OpenRouter's /models list."""
    return [i for i in session.scalars(select(Model.openrouter_id)) if i not in openrouter_model_ids]
