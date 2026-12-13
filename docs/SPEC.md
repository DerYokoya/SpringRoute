# SpringRoute: product, architecture, schema and API spec

Planning document. No code or SQL. Terms and decisions follow `CONTEXT.md`. Build order, tasks, demo and submission are in `BUILD_PLAN.md`.

**One-liner:** An energy- and cost-aware AI workload optimization agent that selects and configures the smallest suitable model for a task while respecting quality, latency, and budget requirements.

## 1. Product

### Problem and target user

AI applications often default to large, expensive models even when a smaller model may perform a particular task adequately. Developers need a way to compare model options against their kind of workload rather than relying on generic rankings or price alone.

**Primary user:** developers building applications that send text workloads to hosted LLMs.

**Initial scope:** text-only classification, summarization, information extraction and constrained question answering. Only task types that have a Benchmark are supported (ADR 0001).

### Core experience

1. **Define the workload.** Task type and template, 5-10 sample inputs, hard constraints (minimum benchmark quality, maximum cost per request, maximum latency), and a Preference (cost, latency or energy).
2. **Evaluate candidates.** The agent analyzes the task, loads stored Evidence, filters on hard constraints and task support, ranks survivors by the Preference, and records why.
3. **Execute and check.** The Selected model runs the real samples. Latency and token usage are observed, cost is computed from tokens and the Price snapshot, and a sanity check scores each output (Warning only).
4. **Explain.** The report shows the Selected model, every Candidate considered with exclusion reasons, benchmark quality with case counts and evidence label, tokens, cost, observed latency, the Energy index with assumptions and sensitivity, constraint status, Baseline comparison and any Retry cause.

If no Candidate satisfies the hard constraints, the Run is infeasible and says so with every reason. Constraints are never silently relaxed.

### Scope

**Must have:** workload submission; small model registry with pricing metadata; user-defined constraints; benchmark dataset and task-specific scoring; candidate filtering and comparison; execution through one gateway (OpenRouter); measured latency and tokens; cost from a Price snapshot; transparent Energy index labelled as an estimate; decision report; handling of unavailable models, timeouts, malformed outputs and unmet constraints.

**Should have:** cost-first, latency-first and energy-first preferences; Baseline comparison; run history; JSON/CSV export; optional MCP server (only if the core path is stable).

**Out of scope:** training or fine-tuning; operating GPU infrastructure; claiming measured electricity or carbon for a remote API call; supporting every provider; image, video, audio or multimodal tasks; a generalized autonomous-agent platform; team billing; Kubernetes, Kafka or other infrastructure without a concrete need.

### UX principles

- Foreground the agent's decision process, not a generic analytics dashboard.
- Separate hard constraints from soft preferences.
- Make selection explainable and the model output inspectable.
- Distinguish measured values from estimates; avoid false precision in energy figures.
- Say "benchmark quality for this task type," never "quality on your data."
- Show infeasibility plainly; provide loading, timeout and failure states.

## 2. Agent workflow and architecture

Selection is evidence-based filtering and ranking, not an if/else router: the agent analyzes the task, loads stored evidence, evaluates candidates, executes, checks the result, may fall back once, and explains. Hard constraints are never traded away by the ranking. Start with transparent filter-and-sort; OR-Tools is not needed.

```mermaid
flowchart TB
    subgraph UI["React + TypeScript frontend"]
        A1["Workload setup + model picker"]
        A2["Live agent steps (SSE)"]
        A3["Report: decisions, run, baseline, energy"]
    end

    subgraph API["FastAPI: 5 endpoints + /health"]
        B1["POST /runs"]
        B2["GET /runs/id/stream"]
        B3["GET /runs/id"]
        B4["GET /models"]
        B5["GET /benchmarks"]
    end

    subgraph AGENT["Agent runtime (Python)"]
        C1["analyze_workload\n(task analyzer)"]
        C2["load_evidence\n(registry + benchmark tools)"]
        C3["filter_candidates\n(constraint evaluator)"]
        C4["rank_candidates\n(optimizer)"]
        C5["execute\n(execution tool, max 1 Retry)"]
        C6["check_output\n(result evaluator, warning only)"]
        C7["compare_baseline + explain\n(decision explainer)"]
        C1 --> C2 --> C3 --> C4 --> C5 --> C6 --> C7
        C5 -. "hard failure / unavailable" .-> C5
    end

    subgraph OFFLINE["Offline job (ADR 0002)"]
        D1["Benchmark runner\nresumable, rate-limit aware"]
        D2["Summary builder"]
        D1 --> D2
    end

    DB[("PostgreSQL\nmodels, price_snapshots,\nbenchmarks, case_results,\nevidence_summaries, runs,\ndecisions, executions, events")]
    GW["OpenRouter gateway"]
    SAVED["Saved results (plain files)\noffline fallback"]

    UI --> API
    B1 --> AGENT
    AGENT -->|"run_events"| DB
    B2 -->|"replays run_events"| DB
    B3 --> DB
    B4 --> DB
    B5 --> DB
    C2 --> DB
    C3 --> DB
    C5 --> GW
    C6 --> GW
    D1 --> GW
    D2 --> DB
    DB -. "export" .-> SAVED
    API -. "offline mode" .-> SAVED
```

### Component map

| Responsibility | Pipeline step(s) | Module |
|---|---|---|
| Task analyzer | `analyze_workload` | `agent/analyze.py` |
| Model registry tool + Benchmark tool | `load_evidence` | `agent/evidence.py` |
| Constraint evaluator | `filter_candidates` | `backend/app/selection.py` |
| Optimizer | `rank_candidates` | `backend/app/selection.py` |
| Execution tool | `execute` | `agent/execute.py` |
| Result evaluator | `check_output` | `agent/check.py` |
| Decision explainer | `compare_baseline`, `explain` | `agent/report.py` |

Pipeline steps, fixed so the UI reads as a workflow: `analyze_workload, load_evidence, filter_candidates, rank_candidates, execute, check_output, compare_baseline, explain`.

### Key flows

- **Decision path** touches only the database (stored Evidence); no benchmark calls (ADR 0002).
- **Only `execute` and `check_output`** call the gateway at run time. The latency constraint applies to the Selected model's call only.
- **Streaming:** the agent writes `run_events`; the SSE endpoint replays them, so a refresh or a late client sees the same steps.
- **Samples and Retry:** the Selected model runs all samples. There is one Retry per Run (not per sample). On a trigger, the failed sample and all not-yet-run samples move to the next-ranked feasible Candidate; completed samples keep their results. The report shows both models.
- **Infeasible Run:** skips `execute` and `check_output`, still emits `compare_baseline` (if possible) and `explain`.
- **Post-execution check:** judge every sample while the judge model is free; switch to one representative sample if it becomes paid. The result is only a Warning.
- **Min quality scale:** 0-1 internally, shown as a percentage.

## 3. Measurement method

**Quality.** Task-specific scoring on the Benchmark: exact match (classification), field-level F1 (extraction), exact match or rubric (constrained QA), one fixed rubric judge (summarization). A model's self-reported confidence is never a quality score. For the LLM judge: same evaluator and prompt for every Candidate, blind to candidate identity, fixed rubric, judge model outside the Candidate pool, scores treated as estimates. Report the method and case count. Evaluation failures are made visible, never disguised as low scores.

**Cost.** Computed from recorded input/output tokens x the Price snapshot. The cost OpenRouter reports is stored beside it as a cross-check. If exact usage is unavailable, label the value as estimated.

**Latency.** Wall-clock time from request to completed response. Filtering uses p95 from stored Evidence; the observed latency is recorded per execution. Report measurement context (host, region, time), since latency varies with provider load and network.

**Energy.** Remote API responses do not reveal electricity used. Token count is not a measurement. SpringRoute shows only the relative Energy index defined in `CONTEXT.md`, keeps it separate from measured latency and billed cost, and never claims measured electricity or carbon (ADR 0003).

## 4. Schema

Target store is PostgreSQL; use only portable column kinds (text, integer, decimal, boolean, timestamp, JSON) so the saved-results fallback can ship as plain files.

### Conventions

- Every table has a primary key `id` and `created_at`.
- **Null means unknown, never zero.** A free model has price 0 and `is_free = true`; an unknown price is null and removes the model from cost-based filtering.
- Costs are always computed from tokens x Price snapshot. The cost OpenRouter reports is stored beside it as a cross-check.
- Anything displayed as a measurement is stored with its source, timestamp and sample size.
- Provider credentials stay in server-side secrets, never in frontend code or database fields.

### Registry

**models** (one row per registry model; adding a model is an insert, no code change)

| Field | Notes |
|---|---|
| openrouter_id | Gateway model identifier |
| display_name, maker | For the picker |
| size_class | small (<15B), medium (15-100B inclusive), large (>100B); use disclosed active parameters for MoE models, otherwise unknown |
| active_parameters_b | Nullable. Disclosed parameter count; for mixture-of-experts, use active parameters only when published |
| size_known | False means no Energy index and excluded from energy-first ranking |
| is_free | Free-tier variant flag |
| context_window | Tokens |
| supported_task_types | List of task type names |
| enabled | Hidden from Candidate picker when false; judge-only models remain registered for benchmark use |
| is_baseline | Exactly one row true (see invariants) |

**price_snapshots** (append-only)

| Field | Notes |
|---|---|
| model_id | |
| input_price_per_mtok, output_price_per_mtok | Nullable; read only from OpenRouter's own model list |
| source, captured_at | Source name and timestamp. Rows are never updated. Cost and picker reads use the latest row per model, ordered by captured_at and then id |

### Benchmarks and Evidence

**task_types**: name (classification, extraction, constrained_qa, summarization), scorer_kind (exact_match, field_f1, judge_rubric), description.

**benchmarks** (versioned; a new version never edits an old one)

| Field | Notes |
|---|---|
| task_type_id, version | |
| case_count | Planned size |
| rubric_text, judge_model_id | Summarization only; references a registered judge-only model (`enabled=false`) outside the Candidate pool |
| origin_note | Records that cases are generated by construction and a share hand-checked |

**benchmark_cases**: benchmark_id, input, reference (nullable for judge-scored), difficulty_tag (easy, hard, ambiguous, long, noisy), spot_checked (boolean).

**evaluation_runs** (one model on one benchmark in one session)

| Field | Notes |
|---|---|
| model_id, benchmark_id | |
| pinned_host | Provider endpoint tag requested with `provider.order` during benchmarking |
| region, started_at, finished_at | Measurement context |
| cases_planned, cases_scored | Drives the displayed case count |
| status | queued, running, paused, done |

**case_results** (one row per attempted call)

| Field | Notes |
|---|---|
| evaluation_run_id, case_id, attempt_number | Unique per candidate attempt; unavailable attempts remain for resume/audit |
| outcome | scored, hard_failure, unavailable_rate_limit, unavailable_call_error |
| score | Null unless outcome is scored |
| output | Raw model output |
| input_tokens, output_tokens, latency_ms | |
| computed_cost, provider_reported_cost | Cross-check pair |
| served_host | Provider reported by OpenRouter for the candidate call |
| judge_output, judge_model_id, judge_input_tokens, judge_output_tokens, judge_latency_ms | Persisted judge call response, actual registered judge model, and usage |
| judge_computed_cost, judge_provider_reported_cost, judge_served_host | Judge cost cross-check and actual serving provider |
| error_detail | Short text for unavailable and failure rows |

Rows with an unavailable outcome are re-queued by the runner and never enter a Quality score. Hard failures do count against the model.

**evidence_summaries** (derived from case_results; rebuilt, never hand-edited)

| Field | Notes |
|---|---|
| model_id, benchmark_id | |
| quality_score, cases_scored | The pair is always displayed together |
| p95_latency_ms | Filtering statistic for the latency constraint |
| mean_input_tokens, mean_output_tokens | Used to estimate cost and Energy index |
| evidence_label | cached or live |
| computed_at | |

Optional indexes: `run_events (run_id, sequence)` and `case_results (evaluation_run_id, outcome)`.

### Runs

**runs**

| Field | Notes |
|---|---|
| task_type_id, workload_template, sample_inputs | 5-10 samples |
| min_quality, max_cost_per_request, max_latency_ms | Hard constraints; each nullable if not set |
| preference | cost_first, latency_first, energy_first |
| allow_list | Null means Auto |
| baseline_model_id, baseline_price_snapshot_id | Recorded so the comparison is reproducible |
| status | queued, running, done |
| outcome | completed, infeasible, failed |
| selected_model_id | Null when infeasible |
| retry_used, retry_trigger | trigger is hard_failure, unavailable_rate_limit or unavailable_call_error |
| energy_assumptions | Factors, input weight, and the sensitivity result |
| report | Final structured report |

**run_candidate_decisions** (one row per Candidate considered; this is the "why" the report shows)

| Field | Notes |
|---|---|
| run_id, model_id, price_snapshot_id | |
| eligible, rank | Rank null when ineligible |
| exclusion_reasons | List, see below |
| quality_score, cases_scored, p95_latency_ms | Copied from Evidence at decision time |
| estimated_cost_per_request | Mean tokens x snapshot |
| energy_index | Null when size unknown |
| evidence_label | cached or live |

Exclusion reasons: `quality_below_min`, `cost_above_max`, `latency_above_max`, `missing_evidence`, `price_unknown`, `not_allow_listed`, `task_unsupported`, `energy_index_unavailable` (energy-first only).

**run_executions** (one row per call made for the Run, including the Retry)

| Field | Notes |
|---|---|
| run_id, attempt (1 or 2), model_id, sample_index | |
| outcome | success, hard_failure, unavailable_rate_limit, unavailable_call_error |
| output | |
| input_tokens, output_tokens, latency_ms | Observed |
| computed_cost, provider_reported_cost | Cross-check pair |
| served_host | |
| judge_score, warning | Sanity check only; a low score sets warning and nothing else |
| constraint_violations | Observed cost or latency above the cap, stored as a fact, not a Retry trigger |

**run_events** (replayable log behind the live stream): run_id, sequence, step, message, payload, timestamp.

## 5. Invariants (test these)

1. Exactly one enabled model has `is_baseline = true`.
2. An unavailable outcome never appears in any Quality score or counts as a wrong answer.
3. A Run uses at most one Retry; its cost and latency count toward the same constraints.
4. Hard constraints are never relaxed by the agent. No eligible Candidate means outcome infeasible, with every exclusion reason listed.
5. A model with null price is never cost-filtered as free; a null size gets no Energy index.
6. Every displayed Quality score is accompanied by its case count and evidence label.
7. While the Baseline is free, the report shows dollar amounts and never a percentage cost saving.
8. Each Run stores the Price snapshot, Baseline and energy assumptions it used, so it can be explained later.

## 6. Reliability and safeguards

- Validate constraints and request payloads.
- Handle provider errors, rate limits and timeouts; no unlimited automatic retries.
- Record provider and Price snapshot metadata used for each decision.
- Never silently relax hard constraints; never treat unavailable metrics as zero.
- Separate measurements from estimates.
- Preserve enough run metadata to reproduce a decision.
- Rate-limit public demo endpoints; keep provider secrets server-side.
- Never send private data to models whose terms allow training on prompts (see the registry notes in `BUILD_PLAN.md`); benchmark and demo data are synthetic.

## 7. API (five endpoints plus /health)

Base path `/`. JSON only, except the stream. Errors always use one envelope:

```json
{ "error": { "code": "validation_error", "message": "min_quality must be between 0 and 1", "details": {"field": "constraints.min_quality"} } }
```

Codes: `validation_error` (422), `task_unsupported` (422), `not_found` (404), `rate_limited` (429, public demo limiter), `internal` (500).

| Endpoint | Purpose |
|---|---|
| POST /runs | Submit task type, template, sample inputs, constraints, preference, optional allow-list. Returns the run id |
| GET /runs/{id}/stream | Server-sent events: one event per step, then a final done event |
| GET /runs/{id} | Final report: decisions, executions, Baseline comparison, Energy index with sensitivity line, warnings, Retry cause |
| GET /models | Registry for the picker: name, size class, price, free badge, availability (rate-limited and error shown separately) |
| GET /benchmarks | Supported task types, benchmark versions, case counts, evidence summary |

Additions not counted as API surface: `GET /health` for the deployment platform. Optional, P1: `GET /runs` (history list) and `?format=csv` on `GET /runs/{id}`.

Offline mode (`OFFLINE=1`) serves the same five responses from saved results, with a visible banner. Export `models`, `evidence_summaries`, `benchmarks` and 1-2 finished Runs to JSON files for this.

### POST /runs

Request:

```json
{
  "task_type": "summarization",
  "workload_template": "Summarize this support conversation in 3 bullet points:\n{{input}}",
  "sample_inputs": ["conversation 1 ...", "conversation 2 ...", "..."],
  "constraints": {
    "min_quality": 0.80,
    "max_cost_per_request": 0.0005,
    "max_latency_ms": 5000
  },
  "preference": "energy_first",
  "allow_list": null
}
```

Rules: 5-10 `sample_inputs`; each constraint nullable (unset = no limit); `preference` in `cost_first | latency_first | energy_first`; `allow_list` is `null` (Auto) or a list of model ids; an unsupported `task_type` is rejected, never mapped.

Response `201`:

```json
{ "run_id": "run_123", "status": "queued", "stream_url": "/runs/run_123/stream" }
```

### GET /runs/{id}/stream (server-sent events)

One `step` event per pipeline step, then `done`:

```
event: step
data: {"sequence": 3, "step": "filter_candidates", "message": "4 of 7 candidates excluded", "payload": {"excluded": [{"model_id": "m_2", "reasons": ["quality_below_min"]}]}, "timestamp": "2026-12-12T14:03:11Z"}

event: done
data: {"run_id": "run_123", "outcome": "completed"}
```

`outcome` is `completed | infeasible | failed`.

### GET /runs/{id}

```json
{
  "run_id": "run_123",
  "status": "done",
  "outcome": "completed",
  "request": { "task_type": "summarization", "workload_template": "Summarize: {{input}}", "sample_inputs": ["..."], "constraints": {}, "preference": "energy_first", "allow_list": null },
  "selected_model_id": "m_4",
  "decisions": [
    {
      "model_id": "m_4", "eligible": true, "rank": 1, "exclusion_reasons": [],
      "quality_score": 0.84, "cases_scored": 28, "evidence_label": "cached",
      "p95_latency_ms": 2100, "estimated_cost_per_request": 0.00021,
      "energy_index": 1840, "price_snapshot_id": "ps_9"
    }
  ],
  "executions": [
    {
      "attempt": 1, "model_id": "m_4", "sample_index": 0, "outcome": "success",
      "output": "...", "input_tokens": 410, "output_tokens": 96, "latency_ms": 1730,
      "computed_cost": 0.00019, "provider_reported_cost": 0.00019, "served_host": "...",
      "judge_score": 0.8, "warning": null, "constraint_violations": []
    }
  ],
  "retry": { "used": false, "trigger": null },
  "baseline": {
    "model_id": "m_7", "price_snapshot_id": "ps_7", "is_free": false,
    "cost_comparison": { "selected_usd": 0.00019, "baseline_usd": 0.000698, "percent_saving": 72.78 },
    "quality_score": 0.88, "cases_scored": 30
  },
  "energy": {
    "formula": "size_factor x (output_tokens + 0.1 x input_tokens)",
    "assumptions": { "factors": {"small": 1, "medium": 10, "large": 100}, "input_weight": 0.1 },
    "sensitivity": { "medium_factor_range": [5, 20], "ranking_changes": false }
  },
  "warnings": [],
  "infeasible_reasons": null
}
```

Notes: `percent_saving` is `null` while the Baseline is free (invariant 7); a paid Baseline allows the percentage comparison shown here. When `outcome` is `infeasible`, `selected_model_id` is null, `executions` is empty, and `infeasible_reasons` lists every Candidate with every exclusion reason (invariant 4). A Quality score is never serialized without `cases_scored` and `evidence_label` (invariant 6).

### GET /models

```json
{
  "models": [
    {
      "id": "m_4", "display_name": "...", "maker": "...", "size_class": "small",
      "size_known": true, "is_free": false, "context_window": 32768,
      "price": { "input_per_mtok": 0.05, "output_per_mtok": 0.2, "captured_at": "...", "source": "openrouter" },
      "supported_task_types": ["classification", "summarization"],
      "enabled": true, "is_baseline": false,
      "availability": { "state": "ok" }
    }
  ]
}
```

`availability.state` is `ok | rate_limited | call_error` (two distinct causes, never merged). Unknown price is `null`, never 0.

### GET /benchmarks

```json
{
  "task_types": [
    {
      "name": "summarization", "scorer_kind": "judge_rubric", "supported": true,
      "benchmark": { "version": 1, "case_count": 30, "origin_note": "generated by construction, N hand-checked" },
      "evidence": [ { "model_id": "m_4", "quality_score": 0.84, "cases_scored": 28, "evidence_label": "cached", "computed_at": "..." } ]
    }
  ]
}
```
