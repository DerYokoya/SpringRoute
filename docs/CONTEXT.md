# SpringRoute: glossary and decisions

An agent that picks the smallest hosted LLM that satisfies a developer's quality, cost, and latency constraints for a kind of text traffic, executes it, and explains the trade-off.

This file holds the shared vocabulary and the architectural decisions. Companions: `SPEC.md` (product, architecture, schema, API, invariants) and `BUILD_PLAN.md` (priorities, tasks, demo, submission). Terms in the other files follow this one.

# Part 1: Language

## Request side

**Workload**:
A task template plus a small set (about 5-10) of sample inputs that represent a developer's kind of traffic. The unit of selection is the Workload, not a single request.
_Avoid_: Job, request, batch, prompt

**Hard constraint**:
A user-set limit (minimum quality, maximum cost per request, maximum latency) that a candidate must satisfy to be eligible. Never relaxed automatically.
_Avoid_: Requirement, threshold, cap (as a generic term)

**Preference**:
A soft optimization mode (cost-first, latency-first, energy-first) used only to rank candidates that already satisfy every hard constraint.
_Avoid_: Objective, weight, priority

## Candidates and evidence

**Candidate**:
A registered model considered for a Workload.
_Avoid_: Option, contender

**Benchmark**:
A fixed, versioned set of cases for one task type, with references or a rubric, used to score Candidates reproducibly.
_Avoid_: Test set, eval set

**Evidence**:
Stored Benchmark results for a Candidate, retrieved by default; fresh evaluation runs only to fill a gap. Always labelled cached or live, with the case count shown next to every Quality score.
_Avoid_: Cache, history

**Price snapshot**:
A Candidate's per-token input and output prices as read from OpenRouter's own model list, stored with source and timestamp and recorded on every Run. Third-party price sites are never used as a source.
_Avoid_: Pricing table, rate card

**Quality score**:
A Candidate's score on the Benchmark for the Workload's task type. It is not a measure of quality on the user's own data.
_Avoid_: Accuracy, confidence, intelligence

**Energy index**:
A relative indicator, `size_factor x (output_tokens + 0.1 x input_tokens)`, with size factors small = 1, medium = 10, large = 100. Model classes use disclosed parameter counts: small is under 15B, medium is 15-100B inclusive, and large is over 100B. For MoE models, use active parameters only when published; otherwise size is unknown. Only the small-to-large factor gap is research-backed; the medium factor and input weight are stated assumptions. Candidates with undisclosed size have no index and are excluded from energy-first ranking. Never expressed in kWh or CO2, never presented as measured.
_Avoid_: Energy usage, carbon, footprint, kWh

## Decision and execution

**Run**:
One end-to-end handling of a Workload: evaluate Candidates, select, execute, check, report.
_Avoid_: Job, session, request

**Selected model**:
The feasible Candidate ranked first under the Preference.
_Avoid_: Winner, chosen model

**Hard failure**:
An execution outcome that is unusable regardless of score: malformed or empty output, schema violation, truncation, or timeout. One of two triggers for a Retry (the other is Unavailable).
_Avoid_: Error, bad output

**Warning**:
A low judge score on the user's sample output. Shown in the report but never triggers a Retry.
_Avoid_: Soft failure, low quality

**Unavailable**:
The execution-time outcome when the Selected model cannot be reached: a rate limit or a call error, recorded and displayed as two distinct causes. Consumes the single Retry; never affects the Quality score.
_Avoid_: Down, outage

**Retry**:
At most one fallback to the next-ranked feasible Candidate after a Hard failure or an Unavailable outcome. The report states which one triggered it. Its cost and latency count toward the same hard constraints.
_Avoid_: Escalation, reconsideration

**Infeasible**:
The outcome when no Candidate satisfies every hard constraint. Reported with evidence; constraints are never relaxed without explicit user approval.
_Avoid_: Failure, error, no result

**Baseline**:
The single configured model every Run is compared against, shown on screen every time. Initially a free-tier model; a paid model may replace it by configuration. While the Baseline is free, cost is compared as dollar amounts only, never as a percentage saving.
_Avoid_: Reference model, default model

## Model picker

**Allow-list**:
The subset of registry models a user ticks in the model picker, restricting which Candidates a Run may consider.
_Avoid_: Filter, selection

**Auto**:
The default picker state: every available registry model is a Candidate and the agent chooses.
_Avoid_: Default mode, all models

# Part 2: Decisions

## ADR 0001: Quality score is benchmark quality for the task type, not quality on the user's data

A developer's real input has no reference answer, so we cannot score a Candidate against ground truth on their own samples. The Quality score therefore comes from our fixed, versioned Benchmark for the Workload's task type (deterministic scorers for classification, extraction and constrained QA; one rubric-based judge for summarization). The user's samples are only sanity-checked after execution, and a low judge score there is a Warning, never a Retry trigger.

**Considered options**
- Ask users for labels on their own samples: rejected, too much friction and still noisy at 5-10 samples.
- Judge every candidate output on the user's samples: rejected, costly, biased, and a single noisy score could override stronger benchmark evidence.

**Consequences**
The UI must say "benchmark quality for this task type," never "quality on your data." Task types without a Benchmark are rejected as unsupported rather than mapped to a nearby one.

## ADR 0002: Benchmark Evidence is precomputed and stored, not run live per request

Benchmarking every Candidate on every Run would cost money and blow the latency constraint before the Selected model is even called. Evidence (quality, p95 latency, token usage, with region, timestamp and serving host) is computed ahead of time by a resumable, rate-limit-aware runner and retrieved by the agent; fresh evaluation runs only fill gaps such as a newly added model. The latency constraint applies to the Selected model's call, not the agent pipeline. Benchmark calls request the intended provider with `provider.order` and record the provider actually returned. Live smoke tests confirmed Meta for `meta/muse-ember-1.1:free` and Google AI Studio for the Gemma judge after a prior 429. Live runs let the gateway choose and record the provider.

**Consequences**
Free-tier rate limits make some Candidates' benchmarks smaller; the case count is displayed next to every Quality score so unequal evidence is never compared as equal. The same stored Evidence doubles as the offline demo fallback.

## ADR 0003: Energy is reported as a relative index, never as kWh or CO2

Published inference-energy measurements agree that model size dominates (roughly two orders of magnitude between small and 70B-plus models) but disagree by an order of magnitude on absolute figures, because hardware, precision and batching dominate and a gateway user cannot observe them. We therefore expose only `size_factor x (output_tokens + 0.1 x input_tokens)` with factors 1 / 10 / 100, list every assumption in the report, and add a sensitivity line showing whether the ranking changes if the medium factor were 5-20. Models with undisclosed size get no index and are excluded from energy-first ranking; they are never given a default.

**Considered options**
Showing estimated Wh or CO2 per request was rejected as false precision that a gateway user cannot back up.
