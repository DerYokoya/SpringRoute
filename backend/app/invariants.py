from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Model


def check_single_baseline(session: Session) -> None:
    """Invariant 1: exactly one enabled model has is_baseline = true."""
    n = session.scalar(
        select(func.count()).select_from(Model).where(Model.is_baseline.is_(True), Model.enabled.is_(True))
    )
    if n != 1:
        raise AssertionError(f"expected exactly 1 enabled baseline, found {n}")
