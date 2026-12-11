from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from .config import DATABASE_URL


def make_engine(url: str = DATABASE_URL):
    return create_engine(url, future=True)


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def ensure_schema(target_engine=engine) -> None:
    from .models import Base

    Base.metadata.create_all(target_engine)
    case_result_columns = {
        column["name"] for column in inspect(target_engine).get_columns("case_results")
    }
    if "judge_model_id" not in case_result_columns:
        with target_engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE case_results "
                    "ADD COLUMN judge_model_id INTEGER REFERENCES models(id)"
                )
            )
