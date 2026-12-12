import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///springroute.db")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
OFFLINE = os.environ.get("OFFLINE", "0") == "1"
RUNS_PER_HOUR = int(os.environ.get("RUNS_PER_HOUR", "30"))  # public demo limiter; 0 disables
