"""One-off: copy every table from the local SQLite DB into Postgres (Supabase).

Run from backend/ with the target URL in PGTARGET:

    PGTARGET='postgresql+psycopg://postgres.REF:PASS@HOST:5432/postgres' \
        ../.venv/Scripts/python _migrate_to_postgres.py [sqlite_path]

The target is wiped first (it should only hold fresh seed data), then all
rows are copied preserving primary keys, and serial sequences are resynced.
"""

import os
import sys

from sqlalchemy import create_engine, delete, insert, select, text

from app.models import Base

SRC = sys.argv[1] if len(sys.argv) > 1 else "sqlite:///springroute.db"
DST = os.environ["PGTARGET"]

src = create_engine(SRC)
dst = create_engine(DST)

tables = Base.metadata.sorted_tables

with src.connect() as s, dst.begin() as d:
    for table in reversed(tables):
        d.execute(delete(table))
    for table in tables:
        rows = [dict(row) for row in s.execute(select(table)).mappings()]
        if rows:
            d.execute(insert(table), rows)
        print(f"{table.name}: {len(rows)} rows")
    for table in tables:
        if "id" in table.c:
            d.execute(text(
                f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM {table.name}), 1))"
            ))
print("done")
