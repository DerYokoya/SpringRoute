from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .config import DATABASE_URL


def make_engine(url: str = DATABASE_URL):
    return create_engine(url, future=True)


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
