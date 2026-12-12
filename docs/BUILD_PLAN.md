# SpringRoute: build plan, demo and submission prep

Companion to `CONTEXT.md` (glossary and decisions) and `SPEC.md` (product, architecture, schema, API, invariants). Terms follow `CONTEXT.md`. **Single hackathon: Agent Stack 48, Dec 11-13 2026, Track 1 (Specialized AI Agent).**

## 0. Status

| Item | Status |
|---|---|
| Glossary and decisions | **Done** (`CONTEXT.md`) |
| Database schema, API contracts, invariants, architecture | **Done** (`SPEC.md`). Do not redesign. |
| Open design items (samples and Retry, check scope, step names, quality scale, MVP task types) | **Resolved**, see section 1 |
| Model registry and price snapshots | **Done:** seven enabled Candidates, one free judge-only model, and a paid size-known Baseline |
| Priority list, task breakdown | Sections 2-3 |
| Demo script, submission prep | Sections 4-5 |

### Confirmed from the event page

- **Platform:** NativelyAI Labs. Track 01, Specialized AI Agents. One shared prize pool for both tracks.
- **Build window:** Dec 11 17:00 CET to Dec 13 17:00 CET = **Dec 11 11:00 ET to Dec 13 11:00 ET** (CET is 6 hours ahead of Quebec in December).
- **Rule:** "All project building must take place during the official 48-hour build window." See 5.2.
- **Required to submit:** title and description, working agent, track, technology and category tags, technical architecture explanation, **public GitHub repo**, demo or application URL, **recorded demo video**, cover image and presentation materials.

### Still unverified (need you)

1. **Hackathon Rule Book** (linked on the event page, not pasted): video length and hosting, whether pre-event planning documents are allowed, team size, AI-tool disclosure wording. Paste it or ask in the Discord Q&A (Dec 11 18:00 CET = 12:00 ET).
2. **Per-minute OpenRouter limits** remain provider-dependent; `/key` reports the daily quota. T2 verified all eight registry IDs against `/models`. The paid model IDs and prices are from the captured `models.json` response. A Meta-routed request and a retried Gemma request both returned the requested provider. The Meta response included prompt/completion tokens, provider-reported cost and cost details. The benchmark retry still hit provider-side 429s, despite 20/1000 free-model requests used.

## 1. Decisions locked

| # | Item | Decision | Why |
|---|---|---|---|
| 1 | Samples and Retry | Selected model runs all samples. **One Retry per Run.** On a trigger, the failed sample and all not-yet-run samples move to the next-ranked feasible Candidate; completed samples keep their results. Report shows both models. | Matches "at most one fallback"; per-sample retry would break the single-Retry invariant. |
| 2 | Post-execution check scope | Judge **every** sample while the judge model is free; switch to one representative sample if it is paid. | At 5-10 samples the extra cost is small; the result is only a Warning. |
| 3 | Step names | Keep the eight steps in `SPEC.md` section 2 as the UI names for the responsibilities. | Done. |
| 4 | Min quality scale | 0-1 internally, shown as a percentage. | Example "90%". |
| 5 | MVP task types | Seed only task types that have a Benchmark. Others return `task_unsupported`. | ADR 0001. |
| 6 | Model-size cutoffs | Small <15B; medium 15-100B inclusive; large >100B. | Use disclosed dense parameter counts; use active parameters for a mixture-of-experts model only when published. |
| 7 | Baseline | Nous Hermes 4 405B, paid and size-known. | Enables meaningful dollar and percentage comparisons and a large-model Energy index. |

## 2. Priority list

| Tier | Feature | Notes |
|---|---|---|
| **P0 (MVP; demo fails without these)** | Registry with 6-8 models, one Baseline, one price snapshot | One gateway: OpenRouter |
| | Two task types with Benchmarks: **classification** (exact match) and **summarization** (one fixed rubric judge) | Summarization is the demo scenario |
| | Benchmark runner (resumable, rate-limit aware) and `evidence_summaries` | Run it early; it is the slowest dependency |
| | Filter + rank with exclusion reasons, including infeasible outcome | Invariants 4, 5 |
| | Real execution of all samples, tokens, latency, computed cost | |
| | Single Retry with trigger recorded | Invariants 2, 3 |
| | Post-execution judge as Warning only | |
| | Baseline comparison in dollars | Invariant 7 |
| | Energy index with sensitivity line | ADR 0003 |
| | Report endpoint + SSE stream + UI (setup, steps, report) | |
| | Offline mode with saved results, labelled | Demo insurance |
| | Invariant tests (the 8 in `SPEC.md`) | Reliability criterion |
| **P1 (should have)** | Extraction and constrained QA Benchmarks | |
| | Model picker allow-list UI | |
| | Latency-first and cost-first preferences in the UI (logic is trivial, keep it in P0 backend) | |
| | Trade-off chart (quality vs cost, Recharts) | |
| | Run history + CSV export | |
| **P2 (optional)** | MCP server (`list_models`, `optimize_workload`, `get_run_report`) | Only if the core path is stable |
| | Public-demo rate limiter beyond a simple per-IP cap | |

**Cut order if behind:** MCP, then P1 UI extras, then extra task types. Never cut: benchmark evidence, real execution, the report.

## 3. Task breakdown

Hours are from kickoff (hour 0 = Dec 11 11:00 ET). `[P0]` = MVP.

| # | Task | Depends on | Hours | Tier |
|---|---|---|---|---|
| T1 | Repo, env, secrets handling, `.gitignore`, `.env.example`, CI-free skeleton | - | 0-1 | P0 |
| T2 | **Done 2026-12-11:** verify all eight IDs against `/models`; check `/key`; observe live usage/cost fields; confirm Meta and Google AI Studio routing responses | - | 0-2 | P0 |
| T3 | Create DB from `SPEC.md` (migrations) and seed task types | T1 | 1-3 | P0 |
| T4 | **Done:** seed seven Candidates, one judge-only model, OpenRouter price snapshots, and Hermes 4 405B as the single Baseline | T2, T3 | 3-5 | P0 |
| T5 | **Implemented:** timed gateway, four outcome mapping, provider/token/latency/cost recording | T2 | 3-6 | P0 |
| T6 | **Seeded:** thirty synthetic classification cases, with more hard and ambiguous items, `origin_note`, and six spot-check flags. An older smaller benchmark is left in place and a new version is appended | T3 | 5-8 | P0 |
| T7 | **Seeded:** thirty synthetic summarization cases, fixed rubric, paid Gemma 4 31B registered as the judge-only model | T3 | 6-9 | P0 |
| T8 | **Implemented:** exact-match and rubric-judge scorers; normalized 0-4 judge score | T5 | 8-11 | P0 |
| T9 | **Implemented:** resumable runner with bounded exponential backoff, unavailable outcomes, provider pin request, persisted candidate/judge metrics and evidence summaries | T5, T8 | 9-14 | P0 |
| T10 | **Done for current benchmarks:** all 14 evaluation runs on v2 (30 cases per run across seven enabled Candidates and two task types) scored 30/30. Legacy v1 run 3 is done (5/5); legacy v1 summarization runs 4-6 remain paused because the free Gemma judge returns provider HTTP 429. Keep these records; v1 is superseded and selection uses the latest benchmark. | T9 | 12-16 (runs while you build the rest) | P0 |
| T11 | **Implemented:** filter with all exclusion reasons; rank for 3 preferences; persist decisions, Energy index and sensitivity | T4, T10 | 14-20 | P0 |
| T12 | Invariant tests 1, 2, 4, 5, 6 | T11 | 18-21 | P0 |
| T13 | Execution: all samples, Retry logic, cost computed and cross-checked with reported cost | T5, T11 | 20-27 | P0 |
| T14 | Post-execution judge (Warning only); `constraint_violations` | T13 | 25-28 | P0 |
| T15 | Baseline comparison (dollars; no percentage while free); report builder | T13 | 27-33 | P0 |
| T16 | `run_events` writer and SSE endpoint; `POST /runs`, `GET /runs/{id}`, `/models`, `/benchmarks`, `/health` | T11 | 24-31 | P0 |
| T17 | Invariant tests 3, 7, 8 | T15 | 31-33 | P0 |
| T18 | Frontend: setup form and picker, live steps view, report view | T16 | 33-39 | P0 |
| T19 | Offline export and `OFFLINE=1` mode with banner; rehearse it | T15, T16 | 36-40 | P0 |
| T20 | Error and empty states (timeout, rate limit, infeasible), validation messages | T18 | 39-42 | P0 |
| T21 | Deploy; smoke test the public URL | T18 | 40-43 | P0 |
| T22 | Chart, history, CSV, extra task types | T18 | 39-43 | P1 |
| T23 | MCP server | core stable | 43-46 | P2 |
| T24 | README, screenshots, record video, the project page, submit with buffer | T21 | 43-48 (start earlier; see 5.1) | P0 |

Pre-build calls to make before T1 (hour 0): the unverified items in section 0.

## 4. Demo script (90 seconds)

Pre-stage: one Run already completed in the history, one infeasible Run ready to show, offline mode tested. Have the real run started within the first 20 seconds so the SSE stream is moving on screen.

| Time | Say | Show |
|---|---|---|
| 0:00-0:10 **Problem** | "Most apps send every request to a big model because nobody has time to check whether a small one would do. Cost, latency and energy all pay for that habit." | Title card, then the setup screen |
| 0:10-0:25 **User provides** | "I paste a summarization template and five real support conversations, then set three hard limits: minimum benchmark quality, a maximum cost per request, and a five-second latency cap. My preference is energy-first." | Fill the form, press Run |
| 0:25-0:55 **Behind the scenes** | "The agent doesn't re-benchmark anything live. It loads stored benchmark evidence, with the case count next to every score, then filters. Each rejected model gets a reason: quality below minimum, over the cost cap, no price data. Only survivors are ranked, and the preference only orders models that already passed every hard constraint." | Live step stream; exclusion list with reasons; case counts visible |
| 0:55-1:15 **What it produces** | "The selected model runs the real samples. Here are the outputs, token counts, cost from the stored price snapshot, and observed latency. A separate check flags weak output as a warning. Against our paid, size-known baseline, we show both dollar amounts and percentage savings." | Report: output, metrics, constraint status, baseline comparison |
| 1:15-1:30 **Why it's interesting** | "It never relaxes your limits. Ask for the impossible and it says infeasible and shows why. Energy is a labelled relative index with a sensitivity check, not a fake kWh figure. And quality means benchmark quality for this task type, not a claim about your data." | Flash the infeasible Run with its reasons list; then the energy caveat line |

About 235 words at a natural pace; if you overrun, cut the second sentence of 0:25-0:55.

**Reserve version (2-5 minutes, if the video must be longer):** problem hook (15 s), set constraints (30 s), agent evaluation and rejection reasons (45 s), decision (30 s), real execution with output, usage, cost and latency (45 s), comparison against the fixed Baseline including quality (45 s), energy transparency and limits (20 s), close (15 s). Have a deterministic fallback of saved results ready, clearly distinguished from live execution.

## 5. Submission prep

### 5.1 Deadlines and time

| Event | CET | ET (Quebec) |
|---|---|---|
| Kickoff, build starts | Dec 11 17:00 | Dec 11 11:00 |
| Live Q&A on Discord | Dec 11 18:00 | Dec 11 12:00 |
| **Submissions close** | **Dec 13 17:00** | **Dec 13 11:00** |

Internal targets (ET): video recorded and uploaded by **Dec 13 03:00**; project page complete by **Dec 13 07:00**; hard stop for code changes **Dec 13 06:00**. That leaves a 4-hour buffer for upload or platform problems. The page says submissions are completed through your project page, so create the draft page early on Dec 12.

### 5.2 Eligibility and reuse

- One hackathon only, so cross-event reuse is moot.
- **Build-window rule:** all building must happen from Dec 11 11:00 ET onward. **Do not write code, generate benchmark cases or run benchmarks before kickoff.** The design docs (`CONTEXT.md`, `SPEC.md`, this plan) are planning, which is usually fine, but confirm in the Rule Book or on Discord, and say in your submission that they pre-date kickoff.
- Treat T1-T3 as hour 0 of the window. Benchmark case generation (T6, T7) counts as building.
- Sponsor tools (Sandcovery, Wellknown, Native.Builder, BoxLite) are optional. SpringRoute does not need them; do not add integrations only to chase a sponsor prize.
- Special track Human+Tech Week: SpringRoute is not a natural fit (it targets developers, not the four listed human-agency areas). Do not force it.

### 5.3 Video requirements

The page requires a recorded demo video but gives no length, hosting or format. Check the Rule Book. Until then: record the 90-second script, keep a 2-3 minute version in reserve, upload publicly, and test playback in a private window.

### 5.4 Project page text (placeholders)

```
Title: SpringRoute: the smallest model that meets your limits
Tagline: An agent that picks the smallest hosted LLM satisfying your quality, cost and latency constraints, runs it, and explains the trade-off.
Track: Specialized AI Agents (Track 01)
Tags: [llm, agents, model-selection, benchmarking, cost-optimization, fastapi, react]
Cover image: [1200x630 or per platform spec; use screenshot 4 or 6]

## Inspiration
[1-2 sentences: apps default to large models; no tool checks a model against a constraint set.]

## What it does
[Workload in -> candidates filtered with reasons -> smallest feasible model chosen -> executed -> checked -> report with Baseline comparison. Honest infeasible outcome. Energy as a relative index.]

## How we built it
[Agent pipeline (8 steps), stored benchmark evidence (N cases per task type, case counts shown), OpenRouter gateway, PostgreSQL, FastAPI + SSE, React + TypeScript. Link the decisions in CONTEXT.md.]

## Challenges
[Quality without ground truth on user data (ADR 0001); free-tier rate limits and unequal evidence (ADR 0002); energy cannot be measured (ADR 0003).]

## Accomplishments
[Real execution; invariants tested: N tests; offline fallback; ...]

## What we learned
[...]

## What's next
[More task types, MCP server, paid Baseline, ...]

## Built with
[Python, FastAPI, PostgreSQL, React, TypeScript, Recharts, OpenRouter, <hosting>]

## Try it out
[Live URL] [GitHub URL] [Video URL]

## Disclosures
[AI tools used to build; external services; benchmark data is synthetic ("generated by construction", X% hand-checked); energy is an estimate; prices from OpenRouter on <date>.]
```

### 5.5 Screenshots to capture (in this order)

1. Workload setup with constraints and the model picker
2. Live agent steps mid-stream
3. Candidate table with exclusion reasons and case counts
4. Selected model, output, tokens, cost, latency, constraint status
5. Baseline comparison (dollars only)
6. Energy index panel with the sensitivity line and assumptions
7. Infeasible run with every reason listed
8. Offline-mode banner (shows the fallback is labelled)
9. Optional: architecture diagram export from `SPEC.md`

### 5.6 Repository and README checklist

- [ ] Repository is **public** and opens in a private browser window
- [ ] README: one-line pitch, screenshot, live link, video link, quick start (copy-paste commands), `.env.example`, architecture diagram, how to run benchmarks, how to run tests, how to run in offline mode
- [ ] README states: Quality score = benchmark quality for the task type; benchmark data is synthetic with its hand-check share; Energy index is relative and not measured; price source and capture date; Baseline name and that cost is compared in dollars while it is free
- [ ] `CONTEXT.md`, `SPEC.md` and `BUILD_PLAN.md` committed
- [ ] No keys or secrets in code or git history (`git log -p | grep -i key`, plus a secret scanner)
- [ ] Licence file present
- [ ] Fresh-clone test: clone to a new folder and follow the README
- [ ] Tagged release or commit hash recorded for the submission
- [ ] AI tools and third-party services disclosed, as the event rules require
- [ ] Baseline comparison, benchmark methodology and Price snapshot source and timestamp documented
- [ ] Demo fallback (offline mode) tested

### 5.7 Final-day checklist

- [ ] Deadline converted to ET and written down
- [ ] Public URL works from a phone and a private window
- [ ] Offline mode tested with the network off
- [ ] Video uploaded, public, plays without sign-in
- [ ] Project page: track selected, links tested, screenshots uploaded, team members added
- [ ] Submitted, confirmation email or "Submitted" status checked

## 6. Registry candidates from the OpenRouter free list (as of Dec 10, 2026)

Source: the OpenRouter free-models page. It is sorted newest-first and may not show every free model. Prices are all $0; context windows and descriptions are as shown there. Confirm sizes before setting `size_class`.

| Model (free) | Usable as Candidate? | Notes |
|---|---|---|
| Meta: Muse Ember 1.1 | **Yes** | Text generator, 1.05M context. Page does not state size, so set `size_known = false`. Good test for invariant 5. |
| Recursive: Flint 1.1 | **Yes** | Mixture-of-experts, about 2.5B active / 39.8B total. Set `active_parameters_b = 2.5`, size class small. 262K context. |
| LiquidAI: LFM3-1.7B | **Yes** | 1.7B, small, 262K context. **Prompts and outputs may be retained and used to train Liquid models**, so never send private samples; use synthetic data only and say so. |
| Recursive: Flint Latest | **No** | Alias that redirects to the latest Flint. Breaks reproducibility. Use the pinned version. |
| ScaleDown: Toolcall | **No** | Returns only a tool call, never text. Not a summarization, extraction or QA model. |
| Perplexity: Decider V1.3 / Flash V1.3 / Flash Latest; Ant Digital: LingDT Decision Fast 1.0 | **No for MVP** | They return probabilities for named questions, not generated text, so they don't fit the prompt-in, text-out pipeline or token-based cost and Energy index. A possible post-MVP "classification adapter". |
| Fish Audio S3 Pro, HeyGen Voice Turbo, NVIDIA Nemotron embed and rerank models | **No** | Speech, embedding and rerank are out of scope (text tasks only). |

### Consequences for the design

1. The three free Candidates provide zero-price alternatives, but their provider-specific rate limits and the unknown size of Muse still constrain benchmark evidence.
2. The paid set adds one small and two medium dense models, plus a disclosed 405B large model. This makes cost and Energy ranking meaningful across model sizes.
3. **Baseline:** Nous Hermes 4 405B is the paid, size-known Baseline. The candidate price is `$1.00/$3.00` per million tokens, so dollar and percentage comparisons are available; invariant 7 only suppresses percentages when a Baseline is free.
4. **Demo infeasible case:** set a minimum quality above what any registered model scores, or restrict the allow-list to one weak model.
5. **Judge model for summarization** is registered as judge-only (`enabled=false`) so `benchmarks.judge_model_id` can reference it without exposing it in the Candidate picker. The judge is paid Gemma 4 31B, `google/gemma-4-31b-it`, at `$0.20/$0.40` per million tokens. The free Gemma route was returning 429s before any summarization case had a score, so the paid model replaces it without mixing judges. Every judged case stores its actual judge model ID and served host. Benchmark judge calls disable reasoning so the one-integer score is not consumed by thinking tokens.

### Selected paid models

The new Candidates are dense, open-weight models with a published parameter count, avoiding the total-versus-active parameter ambiguity for mixture-of-experts models. Prices below are per million input/output tokens from the captured OpenRouter `/api/v1/models` data (`models.json`, 2026-12-11).

| Model ID | Size | Class | Input / output | Context |
|---|---:|---|---:|---:|
| `meta-llama/llama-3.1-8b-instruct` | 8B | small | $0.05 / $0.08 | 131K |
| `mistralai/mistral-small-3.2-24b-instruct` | 24B | medium | $0.075 / $0.20 | 131K |
| `meta-llama/llama-3.3-70b-instruct` | 70B | medium | $0.59 / $0.79 | 131K |
| `nousresearch/hermes-4-405b` | 405B | large, Baseline | $1.00 / $3.00 | 131K |

Hermes 4's reasoning mode is optional; the gateway disables it for benchmark calls. Muse Ember requires reasoning and rejects requests that disable it. Muse and Flint benchmark calls therefore leave reasoning unspecified and use larger completion budgets (8192 and 4096 tokens) after empty, length-truncated responses. Empty text on a successful HTTP response remains a hard failure and counts against quality. `gpt-oss-120b` is excluded because reasoning is mandatory and its reasoning tokens bill as output. Qwen3-235B and other MoE models are excluded because their size class depends on whether total or active parameters are counted. Gemini 4 Neon, Qwen4 Max, and Claude Fable 5.2 have no disclosed parameter count in the captured data, so they would require `size_known = false` and provide no Energy index.

## 7. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Energy cannot be directly measured | Relative Energy index with disclosed assumptions and sensitivity; never presented as measurement |
| Quality scores are unreliable | Task-specific scoring on a fixed benchmark; case counts always shown |
| Pricing data is stale | Store source and timestamp; snapshot pricing per Run |
| Provider latency varies | Pin host in benchmarks, record host in live runs, disclose conditions |
| Agent looks like an if/else router | Task analysis, stored evidence, constraint evaluation, execution, post-execution check, single Retry |
| No model meets constraints | Report infeasibility with every reason; never relax |
| Too many integrations | Small registry, one gateway (OpenRouter) |
| Demo provider failure | Offline mode from saved results, clearly labelled |
| Scope expands | Text tasks only, one complete workflow, cut order in section 2 |

## 8. Judging criteria mapping

| Criterion | How SpringRoute addresses it |
|---|---|
| Practical utility | Helps developers select an appropriate model for real text workloads |
| Technical execution | Agent workflow, stored benchmark evidence, constraint filtering, real execution, measurement |
| Innovation | Workload-specific selection under hard quality constraints with transparent resource estimates |
| Reliability | Explicit constraints, tested invariants, failure handling, reproducible runs, honest reporting |
| Presentation | Visible agent decision followed by real execution and Baseline comparison |

## 9. Definition of done

A judge can:

1. Submit a real text workload with quality, cost and latency constraints.
2. See the agent analyze the task and evaluate candidate models.
3. Understand why candidates were rejected or selected.
4. Inspect benchmark evidence and the quality-evaluation method.
5. Watch the selected model execute the workload.
6. Inspect observed latency, token usage and calculated cost.
7. See the Energy index only with its method and caveats disclosed.
8. Compare the result against the Baseline.
9. See the agent report honestly when constraints are not met.

The defining feature is not simply routing a prompt to a cheap model. It is an agent that evaluates the workload, makes an evidence-based constrained decision, executes it, checks the result, and explains the trade-offs.
