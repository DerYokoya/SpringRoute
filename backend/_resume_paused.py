"""Resume paused evaluation runs against the local SQLite database."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "springroute.db"
)

from sqlalchemy import select

from app.benchmark_runner import run_evaluation
from app.config import OPENROUTER_API_KEY
from app.db import SessionLocal, ensure_schema, engine
from app.models import EvaluationRun
from app.openrouter import OpenRouterClient

MAX_PASSES = 30
PASS_DELAY_SECONDS = 120


def main() -> None:
    if not OPENROUTER_API_KEY:
        raise SystemExit("OPENROUTER_API_KEY is not set")
    ensure_schema(engine)
    with SessionLocal() as session, OpenRouterClient(OPENROUTER_API_KEY) as gateway:
        quota = gateway.get_free_model_quota()
        print(
            f"free-model quota: {quota.used}/{quota.limit} used, {quota.remaining} remaining",
            flush=True,
        )
        for pass_index in range(1, MAX_PASSES + 1):
            paused = list(
                session.scalars(
                    select(EvaluationRun)
                    .where(EvaluationRun.status == "paused")
                    .order_by(EvaluationRun.id)
                )
            )
            if not paused:
                print("No paused runs remain.", flush=True)
                return
            print(f"--- pass {pass_index}: resuming {[r.id for r in paused]} ---", flush=True)
            for run in paused:
                result = run_evaluation(
                    session,
                    gateway,
                    run.id,
                    max_attempts_per_case=4,
                    backoff_seconds=20,
                )
                print(
                    f"run={result.id} status={result.status} "
                    f"cases={result.cases_scored}/{result.cases_planned}",
                    flush=True,
                )
            time.sleep(PASS_DELAY_SECONDS)


if __name__ == "__main__":
    main()
