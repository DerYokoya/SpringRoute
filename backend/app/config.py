import os

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///springroute.db")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
OFFLINE = os.environ.get("OFFLINE", "0") == "1"
