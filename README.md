# SpringRoute

**The smallest hosted LLM that meets your limits — picked, run, and explained.**

SpringRoute is an agent that takes a workload (a prompt template plus 5–10 sample
inputs), a set of hard constraints (minimum benchmark quality, maximum cost per
request, maximum latency), and a ranking preference. It filters the model
registry against stored benchmark evidence, ranks only the survivors, executes
the real samples on the winner, sanity-checks the outputs, and produces a report
comparing cost against a fixed baseline. If no model satisfies every constraint,
it says **infeasible** and shows exactly why — it never relaxes your limits.

- **Live demo:** https://springroute.onrender.com/ui
- **API docs:** the FastAPI app exposes `/health`, `/models`, `/benchmarks`,
  `/runs`, `/runs/{id}`, `/runs/{id}/stream` (SSE), and `/runs/{id}?format=csv`.

![SpringRoute report view](screenshots/04-selected-model-results.png)

## What it does

1. **Analyze the workload** — task type, template, samples, constraints.
2. **Load stored evidence** — benchmark quality, p95 latency, token means, and
   price snapshots. Nothing is re-benchmarked live.
3. **Filter** — every candidate gets explicit exclusion reasons
   (`quality_below_min`, `cost_above_max`, `latency_above_max`,
   `missing_evidence`, `price_unknown`, `not_allow_listed`, `task_unsupported`,
   `energy_index_unavailable`).
4. **Rank** — survivors are ordered by your preference: `cost_first`,
   `latency_first`, or `energy_first`. The preference only orders models that
   already passed every hard constraint.
5. **Execute** — the selected model runs all samples for real; tokens, latency,
   and computed cost are recorded. One Retry per run moves remaining samples to
   the next-ranked feasible candidate on failure.
6. **Check** — observed cost/latency breaches are recorded as warnings; a rubric
   judge flags weak outputs. Warnings never change the outcome.
7. **Compare** — cost is compared in dollars against the configured Baseline
   (Nous Hermes 4 405B, paid and size-known).
8. **Explain** — a plain-language report: decision, runner-ups, pruned
   candidates with reasons, energy index with sensitivity.

### Honest by design

- **Quality means benchmark quality** for the task type, measured on synthetic
  cases — not a claim about your data.
- **Energy is a relative index** (model size factor × token proxy), labelled as
  such, with a sensitivity check. It is not kWh or CO₂.
- **Benchmark data is synthetic** — authored for this project, not sampled from
  user data; a subset is flagged `spot_checked`.
- **Prices come from OpenRouter's `/api/v1/models`**, snapshotted on
  2026-12-11 and stored append-only (`price_snapshots`).
- **Baseline cost comparison is in dollars.** Percentage savings are shown only
  when the baseline is paid; while it is free, amounts are shown without a
  percentage (invariant 7).

## Task types

| Task type | Scorer | Cases |
|---|---|---|
| `classification` | exact match | 30 |
| `summarization` | rubric judge (Gemma 4 31B, judge-only) | 30 |
| `extraction` | per-field token F1 | 23 |
| `constrained_qa` | exact match | 22 |

A task type only becomes usable once it has a benchmark **and** stored evidence
evaluation runs. See "Running benchmarks" below.

## Architecture

```mermaid
flowchart TB
    subgraph Client["Browser"]
        UI["/ui — plain HTML/CSS/JS, no build step"]
    end

    subgraph API["FastAPI — single process"]
        R1["POST /runs"]
        R2["GET /runs/{id} · ?format=csv"]
        R3["GET /runs/{id}/stream — SSE"]
        R4["GET /runs · /models · /benchmarks · /health"]
    end

    subgraph Pipeline["Run pipeline — one background thread per run"]
        S1["analyze_workload"] --> S2["load_evidence"] --> S3["filter_candidates"] --> S4["rank_candidates"] --> S5["execute"] --> S6["check_output"] --> S7["compare_baseline"] --> S8["explain"]
    end

    DB[("Postgres (prod) / SQLite (dev)<br/>models · price_snapshots · benchmarks<br/>evidence_summaries · runs · decisions<br/>executions · run_events")]
    GW["OpenRouter gateway"]
    BR["benchmark_runner.py<br/>offline job — resumable, rate-limit aware"]

    UI --> API
    R1 --> Pipeline
    Pipeline -->|"run_events"| DB
    R3 -->|"replays run_events"| DB
    R2 --> DB
    R4 --> DB
    S2 --> DB
    S3 --> DB
    S5 --> GW
    S6 --> GW
    BR --> GW
    BR --> DB
```

Key modules: `pipeline.py` (the 8 steps above), `selection.py` (filter + rank +
energy index, stored evidence only), `execution.py` (real samples + single
Retry), `check_output.py` (warnings only), `report.py` (report + baseline
comparison), `benchmark_runner.py` + `benchmarks.py` + `scoring.py` (offline
evidence), `registry.py` (models + price snapshots).

Runs are stored rows; `GET /runs/{id}` rebuilds the same report at any time
(invariant 8). The live view replays `run_events` over SSE and polls the report
as a fallback.

## Quick start

```bash
python -m venv .venv
.venv/Scripts/pip install -r backend/requirements.txt   # Windows
# or: .venv/bin/pip install -r backend/requirements.txt  # macOS/Linux

cp .env.example .env   # then set OPENROUTER_API_KEY
cd backend
../.venv/Scripts/python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000/ui — the UI defaults to the same origin, so no
configuration is needed.

### Environment variables

| Variable | Default | Notes |
|---|---|---|
| `OPENROUTER_API_KEY` | — | Required for live runs and benchmarks |
| `DATABASE_URL` | `sqlite:///springroute.db` | Production uses Postgres, e.g. `postgresql+psycopg://…` |
| `OFFLINE` | `0` | `1` serves saved results only; live runs are refused |
| `RUNS_PER_HOUR` | `30` | Per-IP run limiter; `0` disables |

## Running benchmarks

Benchmark evidence is what selection decides on, so it must be generated with
real model calls (resumable — safe to interrupt and re-run):

```bash
cd backend
set -a; source ../.env; set +a        # bash
# PowerShell: $env:OPENROUTER_API_KEY="..."
../.venv/Scripts/python -m app.benchmark_runner
```

It creates `evaluation_runs` for every enabled model × benchmarked task type,
scores each case (exact match, field F1, or the paid rubric judge for
summarization), and rebuilds `evidence_summaries`. Models already `done` are
skipped, so re-running only fills gaps.

## Tests

```bash
cd backend
../.venv/Scripts/python -m pytest tests -q
```

The suite covers the eight selection/report invariants from `docs/SPEC.md`,
the API error envelope, SSE streaming, the benchmark runner's resume behavior,
and the new scorers.

## Offline mode

Set `OFFLINE=1` and restart. `/health` reports `"offline": true`, the UI shows
an offline banner, `POST /runs` returns `"offline": true` without starting a
pipeline, and previously completed runs remain viewable. Use it as demo
insurance or for a fully offline tour of saved results.

## Deployment

The repo ships a `Dockerfile` and `render.yaml` (Render Blueprint). The service
needs `OPENROUTER_API_KEY` and a persistent `DATABASE_URL` — SQLite inside the
container is wiped on redeploy, which would lose all benchmark evidence. Any
Postgres works (Supabase recommended: use the **Session pooler** string with
the scheme changed to `postgresql+psycopg://`).

## Screenshots

| | |
|---|---|
| ![Workload setup](screenshots/01-workload-setup.png) | ![Live steps](screenshots/02-running-view-demo.png) |
| Workload setup with constraints and model picker | Live agent steps mid-stream |
| ![Candidate table](screenshots/03-candidates-exclusions-cases.png) | ![Report](screenshots/04-selected-model-results.png) |
| Candidates with exclusion reasons and case counts | Selected model, output, cost, latency |
| ![Baseline comparison](screenshots/05-baseline-dollar-comparison.png) | ![Energy index](screenshots/06-energy-sensitivity-note.png) |
| Baseline dollar comparison | Energy index + sensitivity |
| ![Infeasible run](screenshots/07-infeasible-all-reasons.png) | ![Offline banner](screenshots/08-offline-mode-banner.png) |
| Infeasible run with every reason | Offline-mode banner |

## Docs

- `docs/CONTEXT.md` — glossary and design decisions (ADRs)
- `docs/SPEC.md` — product spec, schema, API contracts, invariants
- `docs/BUILD_PLAN.md` — build plan, demo script, submission notes

## Disclosures

- Benchmark cases are **synthetic**, authored for this project; flagged
  `spot_checked` cases were human-reviewed.
- The Energy index is a **relative estimate** (size factor × token proxy), not
  measured energy.
- Prices are from OpenRouter's `/api/v1/models`, captured 2026-12-11.
- The Baseline (Nous Hermes 4 405B) is paid and size-known; cost is compared in
  dollars while it remains free of percentage claims only where applicable.
- Live runs send your sample inputs to the selected hosted model via
  OpenRouter. The LiquidAI free model may retain prompts for training — only
  synthetic data should be sent to it.

## License

MIT — see [LICENSE](LICENSE).
