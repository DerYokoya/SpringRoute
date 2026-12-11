from sqlalchemy import Column, DateTime, Integer, MetaData, Table, create_engine, inspect

from app.db import ensure_schema


def test_ensure_schema_adds_judge_model_to_existing_case_results():
    engine = create_engine("sqlite://")
    legacy_metadata = MetaData()
    Table("models", legacy_metadata, Column("id", Integer, primary_key=True))
    Table(
        "case_results",
        legacy_metadata,
        Column("id", Integer, primary_key=True),
        Column("created_at", DateTime),
        Column("evaluation_run_id", Integer),
        Column("case_id", Integer),
        Column("attempt_number", Integer),
    )
    legacy_metadata.create_all(engine)

    ensure_schema(engine)

    columns = {column["name"] for column in inspect(engine).get_columns("case_results")}
    assert "judge_model_id" in columns
