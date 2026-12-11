import json
from pathlib import Path

data = json.loads(Path(r"C:\Users\doryv\Downloads\Hackathons\AgentStack48\SpringRoute\models.json").read_text(encoding="utf-8"))
wanted = {
    "meta/muse-ember-1.1:free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-31b-it",
    "nousresearch/hermes-4-405b",
}
for model in data["data"]:
    if model["id"] in wanted or "gemma-4-31b" in model["id"] or "muse-ember" in model["id"]:
        pricing = model.get("pricing") or {}
        print("=" * 60)
        print(model["id"])
        print("name:", model.get("name"))
        print("description:", (model.get("description") or "")[:500])
        print("supported_parameters:", model.get("supported_parameters"))
        print("default_parameters:", model.get("default_parameters"))
        print("top_provider:", model.get("top_provider"))
        print("pricing prompt/completion:", pricing.get("prompt"), pricing.get("completion"))
        print("architecture:", model.get("architecture"))
