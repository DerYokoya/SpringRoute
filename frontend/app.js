/* SpringRoute frontend — plain JS, no build step.
 *
 * URL params:
 *   ?run=run_N   load a real run from the API
 *   ?api=URL     override API base (default: same origin when served over
 *                http(s), e.g. /ui on the backend; localhost:8000 from file://)
 *   ?new=1       show the setup form (&model=m_N pre-selects one model,
 *                &from=run_N pre-fills limits and preference from an earlier run)
 *   ?evidence=1  show stored benchmark evidence per task type and model
 *   ?demo=KIND   preview a state without a backend: infeasible, failed,
 *                retry, empty, running, lost
 *   no params    shows a demo report matching the greenhouse-floor design
 */

"use strict";

const params = new URLSearchParams(location.search);
const API = params.get("api") ||
  (location.protocol.startsWith("http") ? "" : "http://localhost:8000");
const RUN_ID = params.get("run") || null;

const $ = (sel, el = document) => el.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
));

/* ---------- formatting ---------- */

const PREF_LABEL = {
  cost_first: "cheapest first",
  latency_first: "fastest first",
  energy_first: "lowest energy first",
};
const PREF_NOUN = { cost_first: "cost", latency_first: "speed", energy_first: "energy" };
const PREF_PICK = { cost_first: "price", latency_first: "speed", energy_first: "energy" };
const SIZE_LABEL = { small: "Small", medium: "Medium", large: "Large" };

function fmtMoney(v) {
  if (v === null || v === undefined) return "—";
  const s = Number(v).toFixed(8).replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
  return "$" + s;
}
function fmtQuality(q) {
  if (q === null || q === undefined) return "—";
  return Number(q).toFixed(Number(q) >= 0.9995 ? 2 : 3);
}
function fmtSecs(ms) {
  if (ms === null || ms === undefined) return "—";
  const s = ms / 1000;
  const txt = s === Math.round(s) ? String(Math.round(s)) : (s < 10 ? s.toFixed(1) : String(Math.round(s)));
  return txt + " s";
}
function fmtClock(iso) {
  if (!iso) return "";
  return new Date(iso).toTimeString().slice(0, 8);
}
function ordinal(n) {
  return n + (n === 1 ? "st" : n === 2 ? "nd" : n === 3 ? "rd" : "th");
}
function shortName(name) {
  return String(name || "").replace(/\s+(Instruct|it|Chat)$/i, "");
}

/* ---------- API access: timeouts and readable errors (T20) ---------- */

const API_TIMEOUT_MS = 15000;

class ApiError extends Error {
  constructor(kind, message, extra = {}) {
    super(message);
    this.kind = kind;                   // "timeout" | "network" | "http"
    this.status = extra.status ?? null;
    this.code = extra.code ?? null;     // error envelope code, e.g. "rate_limited"
    this.details = extra.details ?? null;
  }
}

async function apiFetch(path, opts = {}, timeoutMs = API_TIMEOUT_MS) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const res = await fetch(API + path, { ...opts, signal: ctl.signal });
    let body = null;
    try { body = await res.json(); } catch (e) { if (e && e.name === "AbortError") throw e; }
    if (!res.ok) {
      const env = (body && body.error) || {};
      throw new ApiError("http", env.message || `The server answered HTTP ${res.status}.`,
        { status: res.status, code: env.code, details: env.details });
    }
    return body;
  } catch (e) {
    if (e instanceof ApiError) throw e;
    if (e && e.name === "AbortError") throw new ApiError("timeout", "The server took too long to answer.");
    throw new ApiError("network", "Could not reach the server.");
  } finally {
    clearTimeout(timer);
  }
}

function friendlyApiError(err) {
  if (err.kind === "timeout") {
    return { title: "The server is not answering.", text: `No reply within ${API_TIMEOUT_MS / 1000} s. It may be busy or still starting. Try again in a moment.` };
  }
  if (err.kind === "network") {
    return { title: "Cannot reach the API.", text: `Nothing answered at ${API}. Start the backend (uvicorn) or pass ?api=… in the URL.` };
  }
  switch (err.code) {
    case "rate_limited":
      return { title: "Too many runs.", text: "This demo limits how many runs one visitor can start per hour. Wait a while, then try again." };
    case "task_unsupported":
      return { title: "That task type is not supported yet.", text: err.message };
    case "internal":
      return { title: "Something went wrong on the server.", text: "Your run was not started. Try again; if it keeps happening, the server log has the details." };
    case "not_found":
      return { title: "Not found.", text: err.message };
    default:
      return { title: `Request failed (HTTP ${err.status ?? "?"}).`, text: err.message };
  }
}

/* ---------- notices, empty states, wiring ---------- */

function noticeHtml({ tone = "bad", title = "", text = "", actions = [] }) {
  const btns = actions.map((a) =>
    `<button type="button" class="btn${a.primary ? " primary" : ""}" data-act="${esc(a.id)}">${esc(a.label)}</button>`).join("");
  return `<div class="banner ${tone}" role="${tone === "bad" ? "alert" : "status"}">${title ? `<b>${esc(title)}</b> ` : ""}${esc(text)}${btns ? `<div class="banner-actions">${btns}</div>` : ""}</div>`;
}

function emptyStateHtml({ title, text, actions = [] }) {
  const btns = actions.map((a) =>
    `<button type="button" class="btn${a.primary ? " primary" : ""}" data-act="${esc(a.id)}">${esc(a.label)}</button>`).join("");
  return `<div class="empty-state"><p class="p-head">${esc(title)}</p><p class="p-desc">${esc(text)}</p>${btns ? `<div class="banner-actions">${btns}</div>` : ""}</div>`;
}

function wire(root, handlers) {
  for (const el of root.querySelectorAll("[data-act]")) {
    const fn = handlers[el.dataset.act];
    if (fn) el.onclick = fn;
  }
}

/* What each non-success execution outcome means, in plain words. */
const FAIL_CAUSE = {
  unavailable_rate_limit: { tile: "Rate limited", text: "the provider rate limited the request (HTTP 429)" },
  unavailable_call_error: { tile: "No answer", text: "the provider timed out or returned an error" },
  hard_failure: { tile: "Bad output", text: "the model rejected the request or returned no usable text" },
};
function failCause(outcome) {
  return FAIL_CAUSE[outcome] || { tile: "Failed", text: "the call failed" };
}

/* ---------- lookups ---------- */

let MODELS = {};   // m_N -> /models row
let CASES = {};    // task_type -> benchmark case_count
let EVIDENCE = {}; // task_type -> model_id -> latest evidence row

async function loadLookups() {
  try {
    const [m, b] = await Promise.all([
      apiFetch("/models"),
      apiFetch("/benchmarks"),
    ]);
    for (const row of m.models || []) MODELS[row.id] = row;
    for (const t of b.task_types || []) {
      if (t.benchmark) CASES[t.name] = t.benchmark.case_count;
      const ev = {};
      for (const e of t.evidence || []) ev[e.model_id] = e;
      EVIDENCE[t.name] = ev;
    }
  } catch { /* lookups are decorative; report still renders */ }
}

function modelMeta(id) {
  const m = MODELS[id];
  if (!m) return { size: "", free: null, baseline: false };
  return {
    size: m.size_known === false ? "Size unknown" : (SIZE_LABEL[m.size_class] || ""),
    free: m.is_free,
    baseline: !!m.is_baseline,
  };
}

/* ---------- shared bits ---------- */

function caseCountFor(report) {
  return CASES[(report.request || {}).task_type] || null;
}

function limitsText(c) {
  const parts = [];
  if (c.min_quality != null) parts.push(`quality ${Number(c.min_quality).toFixed(2)} or better`);
  if (c.max_latency_ms != null) parts.push(`answers within ${fmtSecs(c.max_latency_ms)} (p95)`);
  if (c.max_cost_per_request != null) parts.push(`under ${fmtMoney(c.max_cost_per_request)} per request`);
  return parts.join(", ");
}

function setRunMeta(text, state) {
  $("#runMeta").innerHTML = `<span class="dot"></span>${esc(text)}`;
  $("#runMeta").className = "run-meta " + (state || "");
}

function reasonText(reason, decision, report) {
  const c = (report.request || {}).constraints || {};
  switch (reason) {
    case "quality_below_min":
      return `Quality ${fmtQuality(decision.quality_score)} below your ${Number(c.min_quality).toFixed(2)}`;
    case "cost_above_max":
      return `Too pricey: ~${fmtMoney(decision.estimated_cost_per_request)} vs ${fmtMoney(c.max_cost_per_request)} limit`;
    case "latency_above_max":
      return `Too slow: p95 of ${fmtSecs(decision.p95_latency_ms)}, limit ${fmtSecs(c.max_latency_ms)}`;
    case "missing_evidence":
      return `No evidence${decision.cases_scored != null ? `: ${decision.cases_scored} cases scored` : ""}`;
    case "price_unknown": return "Price unknown";
    case "not_allow_listed": return "Not in your allow-list";
    case "task_unsupported": return "Task unsupported";
    case "energy_index_unavailable": return "No energy index (size unknown)";
    default: return reason;
  }
}

function reasonShort(reason, report) {
  const c = (report.request || {}).constraints || {};
  switch (reason) {
    case "quality_below_min": return "below your quality limit";
    case "cost_above_max": return `over your ${fmtMoney(c.max_cost_per_request)} cost limit`;
    case "latency_above_max": return `over the ${fmtSecs(c.max_latency_ms)} latency limit`;
    case "missing_evidence": return "has no evidence";
    case "price_unknown": return "has no price data";
    case "not_allow_listed": return "not in your allow-list";
    case "task_unsupported": return "does not support this task";
    case "energy_index_unavailable": return "has no energy index";
    default: return reason;
  }
}

function joinNames(names) {
  if (names.length <= 1) return names.join("");
  return names.slice(0, -1).join(", ") + " and " + names[names.length - 1];
}

function attrsParts(d) {
  const meta = modelMeta(d.model_id);
  const parts = [];
  if (meta.size) parts.push(meta.size);
  if (meta.free !== null && meta.free !== undefined) parts.push(meta.free ? "free" : "paid");
  return parts;
}

function prunedSummary(decisions, report) {
  // group ineligible models by their first exclusion reason for the live panel
  const groups = new Map();
  for (const d of decisions) {
    const reason = (d.exclusion_reasons || ["excluded"])[0];
    if (!groups.has(reason)) groups.set(reason, []);
    groups.get(reason).push(d.display_name || d.model_id);
  }
  return [...groups.entries()]
    .map(([reason, names]) => `${joinNames(names)} ${reasonShort(reason, report)}`)
    .join(". ") + ".";
}

function caseGridHtml(decision, report) {
  const total = caseCountFor(report) || decision.cases_scored || 30;
  const filled = decision.quality_score != null
    ? Math.round(Number(decision.quality_score) * total)
    : 0;
  let cells = "";
  for (let i = 0; i < total; i++) cells += `<i class="${i < filled ? "on" : ""}"></i>`;
  return cells;
}

function metricsHtml(d, report, isSelected, selExec) {
  const c = (report.request || {}).constraints || {};
  const p95 = d.p95_latency_ms;
  let value, label = "p95";
  if (isSelected && selExec && selExec.length > 1) {
    const lat = selExec.map((e) => e.latency_ms).filter((v) => v != null);
    value = fmtSecs(lat.length ? Math.max(...lat) : p95);
    label = "slowest of " + selExec.length;
  } else if (c.max_latency_ms != null && p95 != null && p95 <= c.max_latency_ms) {
    value = "Under " + fmtSecs(c.max_latency_ms);
  } else {
    value = fmtSecs(p95);
  }
  return `
    <div class="metrics">
      <div class="metric"><div class="value">${fmtMoney(d.estimated_cost_per_request)}</div><div class="label">per request</div></div>
      <div class="metric"><div class="value">${fmtQuality(d.quality_score)}</div><div class="label">quality</div></div>
      <div class="metric"><div class="value">${value}</div><div class="label">${label}</div></div>
    </div>`;
}

function execNoteText(report, selected, executions) {
  const selExec = executions.filter((e) => e.model_id === selected.model_id && e.attempt === 1);
  const judged = executions.filter((e) => e.judge_score != null);
  const warns = (report.warnings || []).length;
  const retry = report.retry || {};
  if (!selExec.length) return "No samples were executed for this model.";
  const ok = selExec.filter((e) => e.outcome === "success").length;
  let note = ok === selExec.length && !retry.used && !warns
    ? `All ${selExec.length} samples answered with no retry and no warnings.`
    : `${ok} of ${selExec.length} samples answered${retry.used ? " (one retry used)" : ""}${warns ? `, ${warns} warning${warns > 1 ? "s" : ""}` : ""}.`;
  if (judged.length === 1) {
    note += ` A judge spot check on sample ${judged[0].sample_index + 1} scored ${fmtQuality(judged[0].judge_score)}; the other ${selExec.length - 1} weren’t judged.`;
  } else if (judged.length > 1) {
    note += ` ${judged.length} samples were judge-scored.`;
  }
  return note;
}

/* Per-sample input/output cards for a finished run. Shows the latest attempt
 * per sample, whichever model produced it (Retry moves later samples on). */
function sampleOutputsHtml(report, nSamples) {
  const req = report.request || {};
  let template = req.workload_template || "";
  let inputs = req.sample_inputs || [];
  if (!inputs.length) {
    try {
      const saved = JSON.parse(sessionStorage.getItem(REQ_KEY(report.run_id)) || "null");
      if (saved) {
        template = template || saved.workload_template || "";
        inputs = saved.sample_inputs || [];
      }
    } catch { /* prefill data is best-effort */ }
  }
  const bySample = new Map();
  for (const e of report.executions || []) {
    const cur = bySample.get(e.sample_index);
    if (!cur || e.attempt > cur.attempt) bySample.set(e.sample_index, e);
  }
  const cards = [];
  for (let i = 0; i < nSamples; i++) {
    const e = bySample.get(i);
    if (!e) continue;
    const sample = inputs[i] || "";
    const prompt = template
      ? (template.includes("{{input}}")
        ? template.split("{{input}}").join(sample)
        : template + "\n" + sample)
      : sample;
    const meta = [nameFromReport(report, e.model_id)];
    if (e.attempt > 1) meta.push(`attempt ${e.attempt}`);
    meta.push(fmtSecs(e.latency_ms));
    if (e.computed_cost != null) meta.push(fmtMoney(e.computed_cost));
    if (e.judge_score != null) meta.push(`judge ${fmtQuality(e.judge_score)}`);
    const warnBits = [];
    if (e.warning) warnBits.push(e.warning);
    for (const v of e.constraint_violations || []) {
      warnBits.push(`Observed value breached the cap (${WARN_KIND_TEXT[v] || v}).`);
    }
    if (e.cost_check === "mismatch") {
      warnBits.push("Computed cost differs from the provider-reported cost.");
    }
    const out = e.outcome === "success" && e.output
      ? e.output
      : `${failCause(e.outcome).tile}: ${failCause(e.outcome).text}.`;
    cards.push(`
      <div class="card so-card">
        <div class="so-head"><span class="so-num">Sample ${i + 1}</span><span class="so-meta">${esc(meta.join(" · "))}</span></div>
        ${prompt ? `<div class="so-block"><div class="so-label">Input</div><div class="so-text so-in">${esc(prompt)}</div></div>` : ""}
        <div class="so-block"><div class="so-label">Output</div><div class="so-text">${esc(out)}</div></div>
        ${warnBits.length ? `<div class="so-warn">${warnBits.map((w) => esc(w)).join(" · ")}</div>` : ""}
      </div>`);
  }
  return cards.length ? `<div class="section-title">Sample outputs</div>${cards.join("")}` : "";
}

function energyNoteHtml(report, selected, baseDecision) {
  const energy = report.energy || {};
  if (selected.energy_index == null && !(baseDecision && baseDecision.energy_index != null)) return "";
  const sens = energy.sensitivity
    ? `<span class="sensitivity">Sensitivity: ranking ${energy.sensitivity.ranking_changes ? "changes" : "holds"} if the medium size factor moves across ${(energy.sensitivity.medium_factor_range || []).join("–")}.</span>`
    : "";
  return `
    <p class="energy-note">
      Energy index ${selected.energy_index != null ? Math.round(selected.energy_index).toLocaleString() : "n/a"},
      against ${baseDecision && baseDecision.energy_index != null ? Math.round(baseDecision.energy_index).toLocaleString() : "n/a"} for the baseline.
      It’s a relative figure from model size and tokens, not kWh or CO₂.${sens}
    </p>`;
}

function pickNote(d, report, live) {
  const meta = modelMeta(d.model_id);
  const descParts = [];
  if (meta.size) descParts.push(meta.size);
  if (meta.free !== null && meta.free !== undefined) descParts.push(meta.free ? "free" : "paid");
  const desc = descParts.join(", ");
  const pref = (report.request || {}).preference || "cost_first";

  if (live) {
    const at = live && live.time ? ` at ${live.time}` : "";
    return `Picked on ${PREF_PICK[pref] || "rank"}${at}: ${fmtMoney(d.estimated_cost_per_request)} per request` +
      `${d.quality_score != null ? `, quality ${fmtQuality(d.quality_score)} over ${d.cases_scored ?? "?"} cases` : ""}.`;
  }
  const why = pref === "cost_first" ? "Cheapest to clear both limits"
    : pref === "latency_first" ? "Fastest to clear your limits"
    : "Lowest energy index among feasible candidates";
  return `Picked. ${why}.${desc ? " " + desc[0].toUpperCase() + desc.slice(1) + "." : ""}`;
}

function runnerNote(d, selected, report) {
  const base = report.baseline || {};
  const notes = [];
  if (base.model_id === d.model_id && base.cost_comparison) {
    const cc = base.cost_comparison;
    if (cc.selected_usd != null && cc.baseline_usd != null) {
      notes.push(`For these ${cc.requests ?? ""} requests: ${fmtMoney(cc.baseline_usd)}, against ${fmtMoney(cc.selected_usd)} on ${selected ? shortName(selected.display_name || selected.model_id) : "the selected model"}.`);
    }
    if (cc.basis) notes.push(cc.basis);
    return notes.join(" ");
  }
  if (selected && selected.estimated_cost_per_request > 0
      && d.estimated_cost_per_request != null && selected.estimated_cost_per_request != null) {
    const diff = d.estimated_cost_per_request - selected.estimated_cost_per_request;
    if (diff > 0 && diff < 0.0005) {
      notes.push(`Close call: ${fmtMoney(diff)} more per request. Take it if quality matters more than price.`);
    }
  }
  if (d.quality_score != null && selected && selected.quality_score != null && d.quality_score > selected.quality_score) {
    notes.push(`Higher quality (${fmtQuality(d.quality_score)} vs ${fmtQuality(selected.quality_score)}).`);
  }
  return notes.join(" ");
}

function runnerSub(d, report) {
  const meta = modelMeta(d.model_id);
  const pref = (report.request || {}).preference || "cost_first";
  const parts = [];
  if (d.rank) parts.push(ordinal(d.rank) + " by " + (PREF_NOUN[pref] || "rank"));
  const attrs = [meta.size, meta.free === true ? "free" : meta.free === false ? "paid" : ""].filter(Boolean).join(", ");
  let s = parts.join(". ") + (parts.length ? ". " : "");
  if ((report.baseline || {}).model_id === d.model_id) s += "Your baseline. ";
  if (attrs) s += attrs + ".";
  return s.trim();
}

function copySummary(report) {
  const lines = [];
  lines.push(`SpringRoute ${report.run_id} — ${(report.request || {}).task_type}, ${report.outcome}`);
  lines.push(explanationText(report));
  for (const d of report.decisions || []) {
    lines.push(`- ${d.display_name || d.model_id}: ${d.eligible ? "rank " + d.rank : "excluded (" + (d.exclusion_reasons || []).join(", ") + ")"}, quality ${fmtQuality(d.quality_score)}, p95 ${fmtSecs(d.p95_latency_ms)}, ~${fmtMoney(d.estimated_cost_per_request)}/req`);
  }
  navigator.clipboard?.writeText(lines.join("\n")).then(() => {
    const b = $("#copyBtn");
    if (b) { b.textContent = "Copied"; setTimeout(() => (b.textContent = "Copy summary"), 1500); }
  });
}

/* ---------- trade-off chart: quality vs estimated cost (P1) ---------- */

function tradeoffChartHtml(report) {
  const pts = (report.decisions || []).filter(
    (d) => d.quality_score != null && d.estimated_cost_per_request != null
  );
  if (pts.length < 2) return "";

  const W = 660, H = 340, PL = 54, PR = 18, PT = 14, PB = 42;
  const iw = W - PL - PR, ih = H - PT - PB;
  // x in micro-dollars per request so tiny costs spread across the axis
  const xs = pts.map((d) => d.estimated_cost_per_request * 1e6);
  const xMax = Math.max(...xs) * 1.06 || 1;
  const X = (v) => PL + (v / xMax) * iw;
  const Y = (q) => PT + (1 - Math.min(Math.max(q, 0), 1.02) / 1.02) * ih;

  const fmtTick = (v) => (v === 0 ? "0" : v >= 100 ? String(Math.round(v)) : v >= 10 ? v.toFixed(0) : v.toFixed(1));
  let grid = "";
  for (let q = 0; q <= 1.001; q += 0.25) {
    const y = Y(q);
    grid += `<line x1="${PL}" y1="${y}" x2="${W - PR}" y2="${y}" stroke="#e3e6e3"/>` +
      `<text x="${PL - 8}" y="${y + 4}" font-size="10" fill="#8a9096" text-anchor="end">${q.toFixed(2)}</text>`;
  }
  const nTicks = 5;
  for (let i = 0; i <= nTicks; i++) {
    const v = (xMax / nTicks) * i;
    const x = X(v);
    grid += `<line x1="${x}" y1="${PT}" x2="${x}" y2="${H - PB}" stroke="#eef0ee"/>` +
      `<text x="${x}" y="${H - PB + 16}" font-size="10" fill="#8a9096" text-anchor="middle">${fmtTick(v)}</text>`;
  }

  const baseId = (report.baseline || {}).model_id;
  const dots = pts.map((d) => {
    const cx = X(d.estimated_cost_per_request * 1e6);
    const cy = Y(d.quality_score);
    const isSel = d.rank === 1 && d.eligible;
    const isBase = d.model_id === baseId;
    const name = esc(shortName(d.display_name || d.model_id));
    let shape;
    if (isBase) {
      shape = `<rect x="${cx - 5}" y="${cy - 5}" width="10" height="10" transform="rotate(45 ${cx} ${cy})" fill="${isSel ? "#00e878" : "#fff"}" stroke="#10192c" stroke-width="2"/>`;
    } else {
      shape = `<circle cx="${cx}" cy="${cy}" r="${isSel ? 7 : 5.5}" fill="${d.eligible ? "#10192c" : "#fff"}" stroke="#10192c" stroke-width="${isSel ? 3 : 1.5}"/>`;
    }
    const label = (isSel || isBase)
      ? `<text x="${cx + 9}" y="${cy - 8}" font-size="10.5" font-weight="${isSel ? 700 : 400}" fill="#15191f">${name}${isSel ? " (selected)" : " (baseline)"}</text>` : "";
    return `<g><title>${name}: quality ${fmtQuality(d.quality_score)}, ~${fmtMoney(d.estimated_cost_per_request)}/req${d.eligible ? "" : " (excluded)"}</title>${shape}${label}</g>`;
  }).join("");

  return `
    <section class="card chart-card" style="margin-top:26px">
      <h2 class="exec-title">Quality vs cost</h2>
      <p class="rc-sub">Benchmark quality against estimated cost per request for every evaluated candidate. Filled = eligible, hollow = excluded, square = baseline.</p>
      <svg viewBox="0 0 ${W} ${H}" class="tradeoff" role="img" aria-label="Scatter plot of benchmark quality versus estimated cost per request">
        ${grid}${dots}
        <text x="${PL + iw / 2}" y="${H - 8}" font-size="10.5" fill="#555b61" text-anchor="middle">estimated cost per request (10⁻⁶ USD)</text>
        <text x="14" y="${PT + ih / 2}" font-size="10.5" fill="#555b61" text-anchor="middle" transform="rotate(-90 14 ${PT + ih / 2})">benchmark quality</text>
      </svg>
    </section>`;
}

/* ---------- run history + CSV export (P1) ---------- */

const OUTCOME_LABEL = {
  completed: "Completed",
  infeasible: "Infeasible",
  failed: "Failed",
};

async function showHistory() {
  setRunMeta("run history", "");
  $("#app").innerHTML = `<div class="loading">Loading runs…</div>`;
  let runs;
  try {
    runs = (await apiFetch("/runs?limit=100")).runs || [];
  } catch (err) {
    const fe = friendlyApiError(err);
    $("#app").innerHTML = noticeHtml({
      tone: "bad", title: fe.title, text: fe.text,
      actions: [{ id: "reload", label: "Try again", primary: true }, { id: "newRun", label: "New run" }],
    });
    wire($("#app"), {
      reload: () => location.reload(),
      newRun: () => { location.search = "?new=1"; },
    });
    return;
  }

  let html = `
    <div class="title-row">
      <div>
        <h1 class="page-title">Run history</h1>
        <p class="subtitle">Every run this server has evaluated, newest first.</p>
      </div>
      <div class="actions"><button class="btn" id="evBtn">Evidence</button><button class="btn primary" id="newRunBtn">New run</button></div>
    </div>`;

  if (!runs.length) {
    html += emptyStateHtml({
      title: "No runs yet",
      text: "Runs appear here after the agent evaluates candidates and executes the selected model.",
      actions: [{ id: "newRun", label: "New run", primary: true }],
    });
  } else {
    const rows = runs.map((r) => {
      const outcome = r.outcome
        ? `<span class="hist-outcome ${esc(r.outcome)}">${OUTCOME_LABEL[r.outcome] || esc(r.outcome)}</span>`
        : `<span class="hist-outcome running">${esc(cap(r.status || "queued"))}</span>`;
      const lim = limitsText(r.constraints || {});
      return `<tr data-run="${esc(r.run_id)}" tabindex="0">
        <td class="hist-id">${esc(r.run_id)}</td>
        <td>${esc(r.task_type || "—")}</td>
        <td>${outcome}</td>
        <td>${esc(r.selected_model || "—")}</td>
        <td>${r.sample_count ?? "—"}</td>
        <td class="hist-lim">${esc(lim || "—")}</td>
      </tr>`;
    }).join("");
    html += `
      <section class="card hist-card" style="margin-top:26px;padding:0;overflow:hidden">
        <table class="hist-table">
          <thead><tr><th>Run</th><th>Task</th><th>Outcome</th><th>Selected model</th><th>Samples</th><th>Limits</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </section>`;
  }

  $("#app").innerHTML = html;
  const newBtn = $("#newRunBtn");
  if (newBtn) newBtn.onclick = () => { location.search = "?new=1"; };
  const evBtn = $("#evBtn");
  if (evBtn) evBtn.onclick = () => { location.search = "?evidence=1"; };
  for (const tr of $("#app").querySelectorAll("tr[data-run]")) {
    tr.onclick = () => { location.search = "?run=" + encodeURIComponent(tr.dataset.run); };
    tr.onkeydown = (ev) => { if (ev.key === "Enter") tr.onclick(); };
  }
  wire($("#app"), { newRun: () => { location.search = "?new=1"; } });
}

async function downloadCsv(runId, btn) {
  const label = btn.textContent;
  btn.disabled = true;
  try {
    const res = await fetch(`${API}/runs/${encodeURIComponent(runId)}?format=csv`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const blob = await res.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${runId}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
    btn.textContent = "Downloaded";
  } catch {
    btn.textContent = "Export failed — retry";
  }
  setTimeout(() => { btn.disabled = false; btn.textContent = label; }, 2000);
}

/* ---------- benchmark evidence ---------- */

const SCORER_LABEL = {
  exact_match: "Exact match",
  field_f1: "Field F1",
  judge_rubric: "Rubric judge",
};
const EVIDENCE_LABEL = {
  live: "Live run",
  spot_checked: "Spot-checked",
};

async function showEvidence() {
  setRunMeta("benchmark evidence", "");
  $("#app").innerHTML = `<div class="loading">Loading benchmark evidence…</div>`;
  let payload;
  try {
    payload = await apiFetch("/benchmarks");
  } catch (err) {
    const fe = friendlyApiError(err);
    $("#app").innerHTML = noticeHtml({
      tone: "bad", title: fe.title, text: fe.text,
      actions: [{ id: "reload", label: "Try again", primary: true }, { id: "newRun", label: "New run" }],
    });
    wire($("#app"), {
      reload: () => location.reload(),
      newRun: () => { location.search = "?new=1"; },
    });
    return;
  }
  await loadLookups();

  const tasks = payload.task_types || [];
  let html = `
    <div class="title-row">
      <div>
        <h1 class="page-title">Benchmark evidence</h1>
        <p class="subtitle">What the agent decides on: stored benchmark results per model and task type. Generated offline by real model calls — never re-run during a live run.</p>
      </div>
      <div class="actions">
        <button class="btn" id="histBtn">History</button>
        <button class="btn primary" id="newRunBtn">New run</button>
      </div>
    </div>`;

  if (!tasks.length) {
    html += emptyStateHtml({
      title: "No benchmarks yet",
      text: "Run the benchmark job on the server to generate evidence, then reload this page.",
      actions: [{ id: "reload", label: "Reload", primary: true }],
    });
  }

  for (const t of tasks) {
    const scorer = SCORER_LABEL[t.scorer_kind] || t.scorer_kind || "—";
    const bm = t.benchmark;
    const head = `
      <div class="rc-head">
        <div>
          <h2>${esc(t.name)}</h2>
          <p class="rc-sub">${esc(scorer)}${bm ? ` · ${bm.case_count} cases · benchmark v${bm.version}` : " · no benchmark yet"}</p>
        </div>
      </div>`;
    const rows = (t.evidence || [])
      .slice()
      .sort((a, b) => ((b.quality_score ?? -1) - (a.quality_score ?? -1))
        || ((b.cases_scored ?? 0) - (a.cases_scored ?? 0)));
    if (!bm || !rows.length) {
      const note = !bm
        ? "This task type has no benchmark, so it cannot be used for runs yet."
        : "The benchmark exists but no evaluation evidence has been stored yet.";
      html += `<section class="card" style="margin-top:18px;padding:16px 18px">${head}<p class="case-note">${note}</p></section>`;
      continue;
    }
    const body = rows.map((e) => {
      const m = MODELS[e.model_id] || {};
      const name = m.display_name || e.model_id;
      const base = m.is_baseline ? ` <span class="ev-badge other">baseline</span>` : "";
      const label = e.evidence_label || "";
      const lblCls = EVIDENCE_LABEL[label] ? label : "other";
      const lblText = EVIDENCE_LABEL[label] || label || "—";
      const when = e.computed_at ? new Date(e.computed_at).toLocaleString() : "—";
      return `<tr>
        <td class="hist-id">${esc(name)}${base}</td>
        <td>${e.quality_score != null ? fmtQuality(e.quality_score) : "—"}</td>
        <td>${e.cases_scored ?? "—"}</td>
        <td><span class="ev-badge ${lblCls}">${esc(lblText)}</span></td>
        <td class="hist-lim">${esc(when)}</td>
      </tr>`;
    }).join("");
    html += `
      <section class="card hist-card" style="margin-top:18px">
        <div style="padding:14px 16px 0">${head}</div>
        <table class="hist-table" style="margin-top:8px">
          <thead><tr><th>Model</th><th>Quality</th><th>Cases scored</th><th>Evidence</th><th>Computed</th></tr></thead>
          <tbody>${body}</tbody>
        </table>
      </section>`;
  }

  $("#app").innerHTML = html;
  const histBtn = $("#histBtn");
  if (histBtn) histBtn.onclick = () => { location.search = "?history=1"; };
  const newBtn = $("#newRunBtn");
  if (newBtn) newBtn.onclick = () => { location.search = "?new=1"; };
  wire($("#app"), {
    reload: () => location.reload(),
    newRun: () => { location.search = "?new=1"; },
  });
}

/* ---------- failure, infeasible and notice helpers (T20) ---------- */

const cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);

function nameFromReport(report, id) {
  const d = (report.decisions || []).find((x) => x.model_id === id);
  return shortName((d && d.display_name) || id || "the next model");
}

function sampleTilesHtml(executions, samples, { running = true } = {}) {
  const bySample = new Map();
  for (const e of executions) {
    const cur = bySample.get(e.sample_index);
    if (!cur || e.attempt > cur.attempt) bySample.set(e.sample_index, e);
  }
  const doneCount = new Set(executions.map((e) => e.sample_index)).size;
  let tiles = "";
  for (let i = 0; i < Math.max(samples, 5); i++) {
    const e = bySample.get(i);
    let cls = "waiting", val = running ? "Waiting" : "Not run", extra = "";
    if (e) {
      if (e.outcome === "success") { cls = "done"; val = fmtSecs(e.latency_ms); }
      else { cls = "failed"; val = failCause(e.outcome).tile; }
    } else if (running && i === doneCount && samples > 0) {
      cls = "running"; val = "Running";
      extra = `<span class="s-bars"><i></i><i></i></span>`;
    }
    tiles += `<div class="sample ${cls}"><span class="s-num">${i + 1}</span>${extra}<span class="s-val">${esc(val)}</span></div>`;
  }
  return tiles;
}

/* Plain-language account of a failed run, built only from what the report holds. */
function failureSummary(report) {
  const executions = report.executions || [];
  const n = report.sample_count || 0;
  const bad = executions.filter((e) => e.outcome !== "success");
  const okCount = new Set(executions.filter((e) => e.outcome === "success").map((e) => e.sample_index)).size;
  if (!executions.length) {
    return { title: "Run failed.", text: "The agent stopped before any sample ran, so there is no output. This is usually a one-off server problem; starting the run again normally fixes it." };
  }
  if (!bad.length) {
    return { title: "Run failed.", text: `All ${okCount} samples answered, but the run stopped before the report was complete. Run it again to get a full report.` };
  }
  const first = bad[0];
  const retry = report.retry || {};
  let text = `Sample ${first.sample_index + 1} failed on ${nameFromReport(report, first.model_id)}: ${failCause(first.outcome).text}.`;
  const second = retry.used ? bad.find((e) => e.attempt === 2) : null;
  if (second) {
    text += ` The single retry on ${nameFromReport(report, second.model_id)} failed too: ${failCause(second.outcome).text}.`;
  } else if (!retry.used) {
    text += " No retry was possible because no other candidate passed your limits.";
  }
  text += ` ${okCount} of ${n || "?"} samples completed. Your limits were not relaxed to find another model.`;
  if (bad.some((e) => e.outcome === "unavailable_rate_limit")) {
    text += " Free models share tight provider limits; wait a minute, or run again with paid models only.";
  }
  return { title: "Run failed.", text };
}

function explanationText(report) {
  if (report.outcome === "failed") {
    const f = failureSummary(report);
    return `${f.title} ${f.text}`;
  }
  return report.explanation || "";
}

/* Per-limit breakdown for an infeasible run, with the closest miss on each. */
function infeasibleDetailHtml(report) {
  const decisions = report.decisions || [];
  const c = (report.request || {}).constraints || {};
  const total = decisions.length;
  const withReason = (r) => decisions.filter((d) => (d.exclusion_reasons || []).includes(r));
  const closest = (list, key, dir) =>
    list.filter((d) => d[key] != null).sort((a, b) => dir * (a[key] - b[key]))[0];
  const nm = (d) => shortName(d.display_name || d.model_id);
  const rows = [];

  const q = withReason("quality_below_min");
  if (q.length) {
    const b = closest(q, "quality_score", -1);
    rows.push(["Quality", `${q.length} of ${total} scored below your ${Number(c.min_quality).toFixed(2)}.${b ? ` Closest: ${nm(b)} at ${fmtQuality(b.quality_score)}.` : ""}`]);
  }
  const co = withReason("cost_above_max");
  if (co.length) {
    const b = closest(co, "estimated_cost_per_request", 1);
    rows.push(["Cost", `${co.length} of ${total} cost more than your ${fmtMoney(c.max_cost_per_request)} per request.${b ? ` Cheapest of those: ${nm(b)} at about ${fmtMoney(b.estimated_cost_per_request)}.` : ""}`]);
  }
  const la = withReason("latency_above_max");
  if (la.length) {
    const b = closest(la, "p95_latency_ms", 1);
    rows.push(["Latency", `${la.length} of ${total} were slower than your ${fmtSecs(c.max_latency_ms)} p95 limit.${b ? ` Fastest of those: ${nm(b)} at ${fmtSecs(b.p95_latency_ms)}.` : ""}`]);
  }
  const ev = withReason("missing_evidence");
  if (ev.length) rows.push(["Evidence", `${ev.length} have no benchmark scores for this task type, so the agent cannot show they meet your limits.`]);
  const pr = withReason("price_unknown");
  if (pr.length) rows.push(["Price", `${pr.length} have no price data, so their cost cannot be checked.`]);
  const al = withReason("not_allow_listed");
  if (al.length) rows.push(["Allow-list", `${al.length} are outside your allow-list.`]);
  const tu = withReason("task_unsupported");
  if (tu.length) rows.push(["Task", `${tu.length} do not support this task type.`]);
  const en = withReason("energy_index_unavailable");
  if (en.length) rows.push(["Energy", `${en.length} have no energy index, which energy-first ranking needs.`]);

  if (!rows.length) return "";
  return `
    <section class="card blockers-card" style="margin-top:26px">
      <h2 class="exec-title">What blocked each limit</h2>
      <ul class="blockers">${rows.map(([k, t]) => `<li><b>${esc(k)}</b> ${esc(t)}</li>`).join("")}</ul>
      <p class="exec-note">The agent never loosens a limit for you. Change one yourself and run again. A model that is closest on one limit can still miss another.</p>
    </section>`;
}

const WARN_KIND_TEXT = {
  low_judge_score: "the output check scored the answer low",
  check_unavailable: "the output check could not run",
  cost_mismatch: "the computed cost differs from the provider-reported cost",
  latency_above_max: "this call was slower than your latency limit",
  cost_above_max: "this call cost more than your cost limit",
};

/* Retry and warning notices for a finished run. Neither changes the outcome. */
function noticesHtml(report) {
  const out = [];
  const retry = report.retry || {};
  if (retry.used) {
    const second = (report.executions || []).find((e) => e.attempt === 2);
    out.push(noticeHtml({
      tone: "warn",
      title: "One retry used.",
      text: `${cap(failCause(retry.trigger).text)}, so the agent made its one allowed retry.${second ? ` Sample ${second.sample_index + 1} onward ran on ${nameFromReport(report, retry.model_id)}.` : ""}`,
    }));
  }
  const warns = report.warnings || [];
  if (warns.length) {
    const shown = warns.slice(0, 3).map((w) => `Sample ${w.sample_index + 1}: ${WARN_KIND_TEXT[w.kind] || w.message}.`);
    const more = warns.length > 3 ? ` And ${warns.length - 3} more.` : "";
    out.push(noticeHtml({
      tone: "warn",
      title: `${warns.length} warning${warns.length > 1 ? "s" : ""}.`,
      text: `${shown.join(" ")}${more} Warnings never change the outcome.`,
    }));
  }
  return out.join("");
}

/* ---------- finished report ---------- */

function renderReport(report) {
  const req = report.request || {};
  const decisions = report.decisions || [];
  const eligible = decisions.filter((d) => d.eligible).sort((a, b) => (a.rank || 99) - (b.rank || 99));
  const ineligible = decisions.filter((d) => !d.eligible);
  const selected = eligible.find((d) => d.rank === 1) ||
    decisions.find((d) => d.model_id === report.selected_model_id) || eligible[0];
  const executions = report.executions || [];
  const nSamples = report.sample_count
    || (executions.length ? Math.max(...executions.map((e) => e.sample_index)) + 1 : 0);
  const outcome = report.outcome;
  const done = report.status === "done";

  setRunMeta(`${report.run_id}, ${req.task_type || "task"}, ${done ? "finished" : report.status}`, done ? "done" : "running");

  if (!done) return renderLive(report);

  const lim = limitsText(req.constraints || {});
  let html = "";

  if (outcome === "infeasible") {
    html += noticeHtml({
      tone: "bad",
      title: "Infeasible.",
      text: report.explanation || "No candidate satisfied every hard constraint, so nothing was run.",
      actions: [{ id: "editRun", label: "Edit limits and run again", primary: true }, { id: "newRun", label: "New run" }],
    });
  } else if (outcome === "failed") {
    const f = failureSummary(report);
    html += noticeHtml({
      tone: "bad",
      title: f.title,
      text: f.text,
      actions: [{ id: "editRun", label: "Run again", primary: true }, { id: "newRun", label: "New run" }],
    });
  }

  html += `
    <div class="title-row">
      <div>
        <h1 class="page-title">${decisions.length} models on your ${nSamples} sample chats</h1>
        <p class="subtitle">Grown from your limits${lim ? ": " + esc(lim) : ""}${PREF_LABEL[req.preference] ? ", " + PREF_LABEL[req.preference] : ""}.</p>
      </div>
      <div class="actions">
        <button class="btn" id="csvBtn">Export CSV</button>
        <button class="btn" id="histBtn">History</button>
        <button class="btn" id="evBtn">Evidence</button>
        <button class="btn" id="copyBtn">Copy summary</button>
        <button class="btn primary" id="newRunBtn">New run</button>
      </div>
    </div>`;

  if (!decisions.length) {
    html += emptyStateHtml({
      title: "No candidates were evaluated",
      text: "The registry returned no models for this run, so there is nothing to compare. Check that models are enabled and seeded on the server, then start a new run.",
      actions: [{ id: "newRun", label: "New run", primary: true }],
    });
    $("#app").innerHTML = html;
    wire($("#app"), { newRun: () => { location.search = "?new=1"; } });
    return;
  }

  if (outcome === "failed" && executions.length) {
    const firstModel = nameFromReport(report, executions[0].model_id);
    html += `
      <section class="card exec-card failed-card" style="margin-top:26px">
        <h2 class="exec-title">${esc(firstModel)}</h2>
        <p class="rc-sub">Sample results when the run stopped. “Not run” samples were never sent.</p>
        <div class="samples">${sampleTilesHtml(executions, nSamples, { running: false })}</div>
      </section>`;
  }

  if (outcome === "completed") html += noticesHtml(report);

  if (selected && outcome === "completed") {
    const selExec = executions.filter((e) => e.model_id === selected.model_id && e.attempt === 1);
    const totalCases = caseCountFor(report) || selected.cases_scored || 30;
    const baseDecision = decisions.find((d) => d.model_id === (report.baseline || {}).model_id);

    const qualityNote = selected.quality_score != null
      ? `${selected.cases_scored ?? "?"} of ${totalCases} cases scored; hollow means partial credit. This is the ${esc(req.task_type || "task")} benchmark, not a score on your own chats.`
      : "No benchmark evidence for this task type.";

    html += `
      <section class="card result-card picked" style="margin-top:26px">
        <div class="rc-head">
          <div>
            <h2>${esc(selected.display_name || selected.model_id)}</h2>
            <p class="rc-sub">${esc(pickNote(selected, report))}</p>
          </div>
        </div>
        <div class="rc-body">
          <div>
            <div class="case-grid">${caseGridHtml(selected, report)}</div>
            <p class="case-note">${qualityNote}</p>
          </div>
          <div>
            ${metricsHtml(selected, report, true, selExec)}
            <p class="exec-note">${esc(execNoteText(report, selected, executions))}</p>
          </div>
        </div>
        <div class="rc-foot">
          <button class="btn use" id="useBtn">Use ${esc(shortName(selected.display_name || selected.model_id))}</button>
          ${energyNoteHtml(report, selected, baseDecision)}
        </div>
      </section>`;
  } else if (outcome === "infeasible") {
    html += infeasibleDetailHtml(report);
  } else if (outcome === "completed") {
    html += emptyStateHtml({
      title: "No model was selected",
      text: "The run is marked complete but no candidate is recorded as selected. The candidate list below still shows what was evaluated.",
    });
  }

  if (outcome !== "infeasible" && executions.length) {
    html += sampleOutputsHtml(report, nSamples);
  }

  // runner-ups
  const runners = eligible.filter((d) => d !== selected);
  if (runners.length) {
    for (const d of runners) {
      const note = runnerNote(d, selected, report);
      html += `
        <section class="card result-card">
          <div class="runner-head">
            <div>
              <h3>${esc(d.display_name || d.model_id)}</h3>
              <p class="rc-sub">${esc(runnerSub(d, report))}</p>
            </div>
            ${metricsHtml(d, report, false, null)}
          </div>
          ${note ? `<p class="runner-note">${esc(note)}</p>` : ""}
        </section>`;
    }
  }

  html += tradeoffChartHtml(report);

  // pruned
  if (ineligible.length) {
    html += `<div class="section-title">${ineligible.length} pruned</div>`;
    for (const d of ineligible) {
      const reasons = (d.exclusion_reasons || []).map((r) => reasonText(r, d, report)).join("; ");
      const attrs = [...attrsParts(d)];
      if (d.quality_score != null) attrs.push("quality " + fmtQuality(d.quality_score));
      else {
        const total = caseCountFor(report);
        attrs.push(`${d.cases_scored ?? 0} of ${total ?? "?"} cases`);
      }
      html += `
        <div class="pruned-card">
          <div>
            <div class="name">${esc(d.display_name || d.model_id)}</div>
            <div class="attrs">${esc(attrs.join(", "))}</div>
          </div>
          <div class="reason">${esc(reasons)}</div>
        </div>`;
    }
  }

  if (report.explanation && outcome === "completed") {
    html += `<p class="explanation">${esc(report.explanation)}</p>`;
  }

  $("#app").innerHTML = html;
  const csvBtn = $("#csvBtn");
  if (csvBtn) csvBtn.onclick = () => downloadCsv(report.run_id, csvBtn);
  const histBtn = $("#histBtn");
  if (histBtn) histBtn.onclick = () => { location.search = "?history=1"; };
  const evBtn = $("#evBtn");
  if (evBtn) evBtn.onclick = () => { location.search = "?evidence=1"; };
  const copyBtn = $("#copyBtn");
  if (copyBtn) copyBtn.onclick = () => copySummary(report);
  const newBtn = $("#newRunBtn");
  if (newBtn) newBtn.onclick = () => { location.search = "?new=1"; };
  const useBtn = $("#useBtn");
  if (useBtn && selected) useBtn.onclick = () => { location.search = "?new=1&model=" + encodeURIComponent(selected.model_id); };
  wire($("#app"), {
    newRun: () => { location.search = "?new=1"; },
    editRun: () => { location.search = "?new=1&from=" + encodeURIComponent(report.run_id); },
  });
}

/* ---------- live (running) view ---------- */

const LIVE = { startedAt: Date.now(), pollFailures: 0 };
const STALLED_AFTER_MS = 120000;
const QUEUED_AFTER_MS = 20000;

function latestLineHtml(m) {
  return `<b>${m.step === "error" ? "Error" : "Latest"}${m.time ? ", " + esc(m.time) : ""}:</b> ${esc(m.text)}`;
}

function liveNoticesHtml(report) {
  const out = [];
  const waited = Date.now() - LIVE.startedAt;
  if (LIVE.pollFailures >= 2) {
    out.push(noticeHtml({
      tone: "warn",
      title: "Lost contact with the server.",
      text: "Retrying every few seconds. The run keeps going on the server, so nothing is lost.",
    }));
  }
  if (report.status === "queued" && waited > QUEUED_AFTER_MS) {
    out.push(noticeHtml({
      tone: "warn",
      title: "Still queued.",
      text: "The server has not started this run yet. If it stays here, the server may be restarting or in offline mode, where live runs are switched off.",
    }));
  } else if (waited > STALLED_AFTER_MS) {
    out.push(noticeHtml({
      tone: "warn",
      title: "Taking longer than usual.",
      text: "Slow or rate-limited providers can delay a run. It stops on its own after a failure, and this link shows the result whenever you come back.",
    }));
  }
  const retry = report.retry || {};
  if (retry.used) {
    out.push(noticeHtml({
      tone: "warn",
      title: "Retrying.",
      text: `${cap(failCause(retry.trigger).text)}. The remaining samples moved to ${nameFromReport(report, retry.model_id)}, the one retry this run is allowed.`,
    }));
  }
  return out.join("");
}

function renderLive(report, latestMsg) {
  const req = report.request || {};
  const c = req.constraints || {};
  const decisions = report.decisions || [];
  const eligible = decisions.filter((d) => d.eligible).sort((a, b) => (a.rank || 99) - (b.rank || 99));
  const ineligible = decisions.filter((d) => !d.eligible);
  const selected = decisions.find((d) => d.model_id === report.selected_model_id) || eligible[0];
  const executions = report.executions || [];
  const samples = report.sample_count
    || (executions.length ? Math.max(...executions.map((e) => e.sample_index)) + 1 : 0);
  const doneCount = new Set(executions.map((e) => e.sample_index)).size;

  setRunMeta(`${report.run_id}, ${req.task_type || "run"}, in progress`, "running");

  const lim = limitsText(c);
  const runningModel = selected ? shortName(selected.display_name || selected.model_id) : "candidates";

  const tiles = sampleTilesHtml(executions, samples);

  const others = eligible.filter((d) => d !== selected);

  const queued = report.status === "queued";
  let html = `
    <h1 class="page-title">${queued ? "Queued: " : ""}Running your ${samples || "sample"} sample chats on ${esc(runningModel)}</h1>
    <p class="subtitle">${queued ? "Waiting for the server to start this run." : `${doneCount} of ${samples || "?"} answered. Next: check the output, compare with your baseline, write the report.`}</p>
    <p class="limits-line">Your limits${lim ? ": " + esc(lim) : ""}${PREF_LABEL[req.preference] ? ", " + PREF_LABEL[req.preference] : ""}.</p>
    ${liveNoticesHtml(report)}

    <section class="card exec-card">
      <h2 class="exec-title">${esc(selected ? (selected.display_name || selected.model_id) : "Evaluating candidates…")}</h2>
      <p class="rc-sub" style="margin-top:4px">${selected ? esc(pickNote(selected, report, latestMsg)) : "The agent is filtering candidates against your hard constraints."}</p>
      <div class="samples">${tiles}</div>
      ${latestMsg ? `<p class="latest-line${latestMsg.step === "error" ? " err" : ""}">${latestLineHtml(latestMsg)}</p>` : ""}
    </section>`;

  for (const d of others) {
    const isBase = (report.baseline || {}).model_id === d.model_id;
    html += `
      <section class="mini-card${isBase ? " baseline" : ""}">
        <div class="name">${esc(d.display_name || d.model_id)}</div>
        <div class="sub">${esc(runnerSub(d, report))}</div>
      </section>`;
  }

  if (ineligible.length) {
    const totalModels = decisions.length;
    html += `
      <div class="section-title">${ineligible.length} of ${totalModels || "?"} models pruned</div>
      <div class="pruned-panel">
        <p class="p-head">${ineligible.length} of ${totalModels || "?"} models pruned</p>
        <p class="p-desc">${esc(prunedSummary(ineligible, report))}</p>
      </div>`;
  }

  $("#app").innerHTML = html;
}

/* ---------- data loading ---------- */

async function fetchReport(id) {
  return apiFetch(`/runs/${encodeURIComponent(id)}`);
}

function showRunLoadError(id, err) {
  let n;
  if (err.status === 404) {
    n = {
      title: "Run not found.",
      text: `There is no run called ${id}. The link may be mistyped, or the server's database was reset since it was created.`,
      actions: [{ id: "newRun", label: "New run", primary: true }],
    };
  } else {
    const f = friendlyApiError(err);
    n = {
      title: f.title,
      text: f.text,
      actions: [{ id: "reload", label: "Try again", primary: true }, { id: "newRun", label: "New run" }],
    };
  }
  $("#app").innerHTML = noticeHtml({ tone: "bad", ...n });
  wire($("#app"), {
    newRun: () => { location.search = "?new=1"; },
    reload: () => location.reload(),
  });
  setRunMeta(id, "failed");
}

async function loadRun(id) {
  await loadLookups();
  LIVE.startedAt = Date.now();
  LIVE.pollFailures = 0;
  let report;
  try {
    report = await fetchReport(id);
  } catch (err) {
    showRunLoadError(id, err);
    return;
  }
  if (report.status === "done") {
    renderReport(report);
    return;
  }
  let latest = null;
  let lastReport = report;
  tailStream(id, (msg) => {
    latest = msg;
    const el = $(".latest-line");
    if (el) {
      el.className = "latest-line" + (msg.step === "error" ? " err" : "");
      el.innerHTML = latestLineHtml(msg);
    } else renderLive(lastReport, msg);
  });
  const poll = async () => {
    try {
      const rep = await fetchReport(id);
      LIVE.pollFailures = 0;
      if (rep.status === "done") { renderReport(rep); return; }
      lastReport = rep;
      renderLive(rep, latest);
      setTimeout(poll, 2500);
    } catch (err) {
      if (err.status === 404) { showRunLoadError(id, err); return; }
      LIVE.pollFailures += 1;
      renderLive(lastReport, latest);
      setTimeout(poll, 4000);
    }
  };
  renderLive(report, latest);
  poll();
}

async function tailStream(id, onMsg) {
  try {
    const res = await fetch(`${API}/runs/${encodeURIComponent(id)}/stream`);
    if (!res.ok || !res.body) return;
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "", event = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
        for (const line of chunk.split("\n")) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          else if (line.startsWith("data:") && event === "step") {
            try {
              const d = JSON.parse(line.slice(5));
              onMsg({ text: d.message, time: fmtClock(d.timestamp), step: d.step });
            } catch {}
          }
        }
        event = "";
      }
    }
  } catch { /* stream is best-effort; polling still updates */ }
}

/* ---------- setup form ---------- */

// Server field paths (error.details.field) -> form control names.
const SERVER_FIELD = {
  task_type: "task_type",
  workload_template: "workload_template",
  sample_inputs: "samples",
  "constraints.min_quality": "min_quality",
  "constraints.max_cost_per_request": "max_cost",
  "constraints.max_latency_ms": "max_latency",
  preference: "preference",
  allow_list: "allow",
};
const AVAIL_LABEL = {
  rate_limited: "rate limited when tested",
  call_error: "errors when tested",
};
const AVAIL_TITLE = {
  rate_limited: "Recent benchmark calls to this model were rate limited, so its evidence may be thin.",
  call_error: "Recent benchmark calls to this model failed, so its evidence may be thin.",
};
const REQ_KEY = (runId) => "springroute:req:" + runId;

function rememberRequest(runId, payload) {
  try {
    sessionStorage.setItem(REQ_KEY(runId), JSON.stringify({
      workload_template: payload.workload_template,
      sample_inputs: payload.sample_inputs,
    }));
  } catch { /* storage can be unavailable; prefill then covers limits only */ }
}

async function loadPrefill(runId) {
  const out = {};
  try {
    const r = (await fetchReport(runId)).request || {};
    out.task_type = r.task_type;
    out.constraints = r.constraints || {};
    out.preference = r.preference;
    out.allow_list = r.allow_list;
    out.found = true;
  } catch { /* fall through: the form just opens blank */ }
  try {
    const saved = JSON.parse(sessionStorage.getItem(REQ_KEY(runId)) || "null");
    if (saved) {
      out.workload_template = saved.workload_template;
      out.sample_inputs = saved.sample_inputs;
    }
  } catch { /* ignore */ }
  return out;
}

function setupFieldEl(f, name) {
  return f.querySelector(`[data-field="${name}"]`);
}
function clearFieldError(f, name) {
  const box = f.querySelector(`[data-error-for="${name}"]`);
  if (box) { box.textContent = ""; box.classList.add("hidden"); }
  const el = setupFieldEl(f, name);
  if (el) el.removeAttribute("aria-invalid");
}
function setFieldError(f, name, msg) {
  const box = f.querySelector(`[data-error-for="${name}"]`);
  if (box) { box.textContent = msg; box.classList.remove("hidden"); }
  const el = setupFieldEl(f, name);
  if (el) el.setAttribute("aria-invalid", "true");
}
function clearAllFieldErrors(f) {
  for (const box of f.querySelectorAll("[data-error-for]")) clearFieldError(f, box.dataset.errorFor);
}

function parseSamples(text) {
  return text.split("\n").map((s) => s.trim()).filter(Boolean);
}

/* Reads the form. Returns { payload, errors } where errors maps control name -> message. */
function readSetupForm(f, models) {
  const errors = {};
  const samples = parseSamples(f.elements.samples.value);

  if (!f.elements.task_type.value) errors.task_type = "Pick a task type.";
  if (!f.elements.workload_template.value.trim()) {
    errors.workload_template = "Write the prompt to run on each sample. Put {{input}} where the sample goes.";
  }
  if (samples.length < 5) {
    errors.samples = `Add at least 5 sample inputs, one per line. You have ${samples.length}.`;
  } else if (samples.length > 10) {
    errors.samples = `Use at most 10 sample inputs. You have ${samples.length}; remove ${samples.length - 10}.`;
  }

  const readNum = (el, label, check) => {
    if (el.validity && el.validity.badInput) { errors[el.name] = `${label} must be a number.`; return null; }
    if (el.value.trim() === "") return null;
    const v = Number(el.value);
    const msg = Number.isFinite(v) ? check(v) : "must be a number.";
    if (msg) { errors[el.name] = msg.startsWith("must") ? `${label} ${msg}` : msg; return null; }
    return v;
  };
  const min_quality = readNum(f.elements.min_quality, "Min quality", (v) =>
    v < 0 || v > 1
      ? (v > 1 && v <= 100 ? "That looks like a percentage. Type 0.80 for 80%." : "Enter a value from 0 to 1, for example 0.80 for 80%.")
      : null);
  const max_cost_per_request = readNum(f.elements.max_cost, "Max cost", (v) =>
    v < 0 ? "Enter 0 or more, in dollars per request, for example 0.0005." : null);
  const max_latency_ms = readNum(f.elements.max_latency, "Max latency", (v) =>
    v < 0 || !Number.isInteger(v) ? "Enter whole milliseconds, 0 or more, for example 5000." : null);

  const allow = [...f.querySelectorAll('input[name="allow"]:checked')].map((i) => i.value);
  if (!allow.length) errors.allow = "Pick at least one model. With none ticked, the agent has nothing to choose from.";

  return {
    errors,
    payload: {
      task_type: f.elements.task_type.value,
      workload_template: f.elements.workload_template.value,
      sample_inputs: samples,
      constraints: { min_quality, max_cost_per_request, max_latency_ms },
      preference: f.elements.preference.value,
      allow_list: allow.length === models.length ? null : allow,
    },
  };
}

async function showSetup() {
  setRunMeta("new run", "");
  $("#app").innerHTML = `<div class="loading">Loading models…</div>`;
  let models = [], taskTypes = [];
  try {
    const [m, b] = await Promise.all([apiFetch("/models"), apiFetch("/benchmarks")]);
    models = (m.models || []).filter((x) => x.enabled);
    taskTypes = (b.task_types || []).filter((t) => t.supported).map((t) => t.name);
    for (const t of b.task_types || []) {
      const ev = {};
      for (const e of t.evidence || []) ev[e.model_id] = e;
      EVIDENCE[t.name] = ev;
    }
  } catch (err) {
    const fe = friendlyApiError(err);
    $("#app").innerHTML = noticeHtml({
      tone: "bad", title: fe.title, text: fe.text,
      actions: [{ id: "reload", label: "Try again", primary: true }],
    });
    wire($("#app"), { reload: () => location.reload() });
    return;
  }

  if (!models.length || !taskTypes.length) {
    $("#app").innerHTML = `
      <h1 class="page-title">New run</h1>
      ${emptyStateHtml({
        title: !models.length ? "No models are available" : "No task types are available",
        text: !models.length
          ? "The registry has no enabled models, so the agent has nothing to choose from. Seed or enable models on the server, then reload."
          : "No task type has a benchmark yet, so there is no stored evidence to decide with. Run the benchmarks on the server, then reload.",
        actions: [{ id: "reload", label: "Reload", primary: true }],
      })}`;
    wire($("#app"), { reload: () => location.reload() });
    return;
  }

  const fromId = params.get("from");
  const prefill = fromId ? await loadPrefill(fromId) : null;
  const preset = params.get("model");
  const checkedIds = prefill && prefill.found
    ? (prefill.allow_list ? new Set(prefill.allow_list) : null)
    : (preset ? new Set([preset]) : null);

  const taskOptions = taskTypes.map((t) => `<option value="${esc(t)}">${esc(t)}</option>`).join("");
  const modelChecks = models.map((m) => {
    const av = m.availability && AVAIL_LABEL[m.availability.state];
    const meta = [SIZE_LABEL[m.size_class] || (m.size_known === false ? "Size unknown" : ""), m.is_free ? "free" : "paid", av]
      .filter(Boolean).join(" · ");
    const title = av ? ` title="${esc(AVAIL_TITLE[m.availability.state])}"` : "";
    return `
    <label data-mid="${esc(m.id)}" data-base="${esc(meta)}"${title}><input type="checkbox" name="allow" value="${esc(m.id)}" ${!checkedIds || checkedIds.has(m.id) ? "checked" : ""}>
      ${esc(m.display_name)}<span class="meta">${esc(meta)}</span>
    </label>`;
  }).join("");

  const err = (name) => `<span class="field-error hidden" id="err-${name}" data-error-for="${name}"></span>`;

  $("#app").innerHTML = `
    <h1 class="page-title">New run</h1>
    <p class="subtitle">Define a workload, set hard limits, and let the agent pick the smallest suitable model.</p>
    <div class="actions" style="padding-top:0;margin:10px 0 0"><button class="btn" id="histBtn">History</button><button class="btn" id="evBtn">Evidence</button></div>
    ${prefill ? `<p class="field-hint" style="margin-top:14px">${prefill.found
      ? `Pre-filled from ${esc(fromId)}. Change a limit and run again.${prefill.sample_inputs ? "" : " Its sample inputs were not kept in this browser, so paste them again."}`
      : `Could not load ${esc(fromId)} to pre-fill the form.`}</p>` : ""}
    <form class="setup card" id="runForm" novalidate style="margin-top:24px;padding:22px 24px">
      <label>Task type
        <select name="task_type" data-field="task_type" aria-describedby="err-task_type">${taskOptions}</select>
        ${err("task_type")}
      </label>
      <label>Workload template
        <textarea name="workload_template" data-field="workload_template" aria-describedby="err-workload_template hint-template" placeholder="Summarize this support conversation in 3 bullet points:&#10;{{input}}">Summarize this support conversation in 3 bullet points:
{{input}}</textarea>
        <span class="field-hint hint-slot" id="hint-template"></span>
        ${err("workload_template")}
      </label>
      <label>Sample inputs (one per line, 5–10)
        <textarea name="samples" data-field="samples" aria-describedby="err-samples hint-samples" placeholder="Paste 5–10 sample inputs, one per line"></textarea>
        <span class="field-hint" id="hint-samples">0 samples. Need 5–10.</span>
        ${err("samples")}
      </label>
      <div class="constraint-grid">
        <label>Min quality (0–1)<input type="number" name="min_quality" data-field="min_quality" aria-describedby="err-min_quality" min="0" max="1" step="0.01" placeholder="0.80">${err("min_quality")}</label>
        <label>Max cost / request ($)<input type="number" name="max_cost" data-field="max_cost" aria-describedby="err-max_cost" min="0" step="0.0001" placeholder="0.0005">${err("max_cost")}</label>
        <label>Max latency (ms)<input type="number" name="max_latency" data-field="max_latency" aria-describedby="err-max_latency hint-latency" min="0" step="100" placeholder="5000">
          <span class="field-hint hint-slot" id="hint-latency"></span>${err("max_latency")}</label>
      </div>
      <label>Preference
        <select name="preference" data-field="preference">
          <option value="cost_first">Cost first</option>
          <option value="latency_first">Latency first</option>
          <option value="energy_first">Energy first</option>
        </select>
        ${err("preference")}
      </label>
      <div class="field-group">
        <span class="legend" id="allow-legend">Allow-list</span>
        <div class="allow-tools">
          <button type="button" class="btn allow-tool" data-allow="all">All</button>
          <button type="button" class="btn allow-tool" data-allow="none">None</button>
        </div>
        <div class="model-picks" data-field="allow" role="group" aria-labelledby="allow-legend" aria-describedby="err-allow">${modelChecks}</div>
        ${err("allow")}
      </div>
      <div class="form-error hidden" id="formError" role="alert"></div>
      <div><button class="btn primary" type="submit" id="runBtn" style="padding:10px 22px">Run</button></div>
    </form>`;

  const f = $("#runForm");
  const histBtn = $("#histBtn");
  if (histBtn) histBtn.onclick = () => { location.search = "?history=1"; };
  const evBtn = $("#evBtn");
  if (evBtn) evBtn.onclick = () => { location.search = "?evidence=1"; };
  if (prefill && prefill.found) {
    if (prefill.task_type && taskTypes.includes(prefill.task_type)) f.elements.task_type.value = prefill.task_type;
    const k = prefill.constraints || {};
    if (k.min_quality != null) f.elements.min_quality.value = k.min_quality;
    if (k.max_cost_per_request != null) f.elements.max_cost.value = k.max_cost_per_request;
    if (k.max_latency_ms != null) f.elements.max_latency.value = k.max_latency_ms;
    if (prefill.preference) f.elements.preference.value = prefill.preference;
    if (prefill.workload_template) f.elements.workload_template.value = prefill.workload_template;
    if (prefill.sample_inputs) f.elements.samples.value = prefill.sample_inputs.join("\n");
  }

  const formError = $("#formError");
  const showFormError = (title, text) => {
    formError.innerHTML = `<b>${esc(title)}</b> ${esc(text || "")}`;
    formError.classList.remove("hidden");
  };
  const hideFormError = () => formError.classList.add("hidden");

  // Live hints: sample count, missing {{input}}, milliseconds vs seconds.
  const updateHints = () => {
    const n = parseSamples(f.elements.samples.value).length;
    $("#hint-samples").textContent = `${n} sample${n === 1 ? "" : "s"}. ${n >= 5 && n <= 10 ? "Good." : "Need 5–10."}`;
    const t = $("#hint-template");
    t.textContent = f.elements.workload_template.value.trim() && !f.elements.workload_template.value.includes("{{input}}")
      ? "No {{input}} placeholder: each sample will be added on a new line after your template."
      : "";
    const lat = $("#hint-latency");
    const ms = Number(f.elements.max_latency.value);
    lat.textContent = f.elements.max_latency.value !== "" && Number.isFinite(ms) && ms > 0 && ms < 100
      ? `That is ${ms} ms. Latency is in milliseconds: 5000 is 5 s.`
      : "";
  };
  updateHints();
  f.addEventListener("input", (ev) => {
    if (ev.target.name) clearFieldError(f, ev.target.name);
    hideFormError();
    updateHints();
  });
  f.addEventListener("change", (ev) => {
    if (ev.target.name) clearFieldError(f, ev.target.name);
    refreshAllow();
  });

  // Allow-list toolbar + live count and per-task benchmark quality.
  const allowBox = f.querySelector(".model-picks");
  const allowLegend = $("#allow-legend");
  function refreshAllow() {
    const boxes = [...allowBox.querySelectorAll('input[name="allow"]')];
    const n = boxes.filter((b) => b.checked).length;
    allowLegend.textContent = `Allow-list — ${n} of ${boxes.length} ticked${n === boxes.length ? " (Auto)" : ""}`;
    const ev = EVIDENCE[f.elements.task_type.value] || {};
    for (const label of allowBox.querySelectorAll("label[data-mid]")) {
      const e = ev[label.dataset.mid];
      const bench = e && e.quality_score != null
        ? `bench ${fmtQuality(e.quality_score)}`
        : "no bench evidence";
      label.querySelector(".meta").textContent = `${label.dataset.base} · ${bench}`;
    }
  }
  for (const btn of f.querySelectorAll("[data-allow]")) {
    btn.onclick = () => {
      const on = btn.dataset.allow === "all";
      for (const b of allowBox.querySelectorAll('input[name="allow"]')) b.checked = on;
      refreshAllow();
      clearFieldError(f, "allow");
      hideFormError();
    };
  }
  refreshAllow();

  const runBtn = $("#runBtn");
  const setBusy = (busy) => {
    runBtn.disabled = busy;
    runBtn.textContent = busy ? "Starting…" : "Run";
  };

  f.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (runBtn.disabled) return;
    clearAllFieldErrors(f);
    hideFormError();

    const { payload, errors } = readSetupForm(f, models);
    const names = Object.keys(errors);
    if (names.length) {
      for (const name of names) setFieldError(f, name, errors[name]);
      showFormError(names.length === 1 ? "One thing to fix." : `${names.length} things to fix.`, "The highlighted fields need attention before the run can start.");
      const first = setupFieldEl(f, names[0]);
      if (first) (first.matches("input, textarea, select") ? first : first.querySelector("input"))?.focus();
      return;
    }

    setBusy(true);
    try {
      const data = await apiFetch("/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }, 20000);
      if (data.offline) {
        showFormError("Live runs are switched off.", "This server is in offline mode and only serves saved results. Nothing was started.");
        setBusy(false);
        return;
      }
      rememberRequest(data.run_id, payload);
      location.search = "?run=" + encodeURIComponent(data.run_id);
    } catch (e) {
      setBusy(false);
      if (!(e instanceof ApiError)) { showFormError("Something went wrong.", e.message); return; }
      const raw = e.details && e.details.field ? String(e.details.field) : "";
      const key = raw.startsWith("constraints.") ? raw.split(".").slice(0, 2).join(".") : raw.split(".")[0];
      const field = SERVER_FIELD[key] || null;
      if ((e.code === "validation_error" || e.code === "task_unsupported") && (field || e.code === "task_unsupported")) {
        setFieldError(f, field || "task_type", e.message.replace(/^[\w.]+:\s/, ""));
        showFormError("The server rejected the request.", "Fix the highlighted field and try again.");
        return;
      }
      const fe = friendlyApiError(e);
      showFormError(fe.title, fe.text);
    }
  });
}

/* ---------- demo data (mirrors the PDF / spec) ---------- */

const DEMO = {
  run_id: "run_42",
  status: "done",
  outcome: "completed",
  sample_count: 5,
  request: {
    task_type: "summarization",
    constraints: { min_quality: 0.9, max_cost_per_request: null, max_latency_ms: 5000 },
    preference: "cost_first",
    allow_list: null,
  },
  selected_model_id: "m_demo_llama",
  decisions: [
    { model_id: "m_demo_llama", display_name: "Llama 3.1 8B Instruct", eligible: true, rank: 1, exclusion_reasons: [], quality_score: 0.958, cases_scored: 30, evidence_label: "cached", p95_latency_ms: 1900, estimated_cost_per_request: 0.0000088, energy_index: 64, price_snapshot_id: "ps_1" },
    { model_id: "m_demo_mistral", display_name: "Mistral Small 3.2 24B", eligible: true, rank: 2, exclusion_reasons: [], quality_score: 1.0, cases_scored: 30, evidence_label: "cached", p95_latency_ms: 2400, estimated_cost_per_request: 0.0000151, energy_index: 620, price_snapshot_id: "ps_2" },
    { model_id: "m_demo_hermes", display_name: "Hermes 4 405B", eligible: true, rank: 3, exclusion_reasons: [], quality_score: 1.0, cases_scored: 30, evidence_label: "cached", p95_latency_ms: 2600, estimated_cost_per_request: 0.0002176, energy_index: 5186, price_snapshot_id: "ps_3" },
    { model_id: "m_demo_flint", display_name: "Recursive Flint 1.1", eligible: false, rank: null, exclusion_reasons: ["latency_above_max"], quality_score: 0.975, cases_scored: 30, evidence_label: "cached", p95_latency_ms: 77000, estimated_cost_per_request: 0, energy_index: 64, price_snapshot_id: "ps_4" },
    { model_id: "m_demo_muse", display_name: "Meta Muse Ember 1.1", eligible: false, rank: null, exclusion_reasons: ["latency_above_max"], quality_score: 1.0, cases_scored: 30, evidence_label: "cached", p95_latency_ms: 7400, estimated_cost_per_request: 0, energy_index: null, price_snapshot_id: "ps_5" },
    { model_id: "m_demo_llama33", display_name: "Meta Llama 3.3 70B Instruct", eligible: false, rank: null, exclusion_reasons: ["latency_above_max"], quality_score: 1.0, cases_scored: 30, evidence_label: "cached", p95_latency_ms: 9600, estimated_cost_per_request: 0.00029, energy_index: 700, price_snapshot_id: "ps_6" },
    { model_id: "m_demo_lfm", display_name: "LiquidAI LFM 1.7B", eligible: false, rank: null, exclusion_reasons: ["missing_evidence"], quality_score: null, cases_scored: 0, evidence_label: "cached", p95_latency_ms: null, estimated_cost_per_request: 0, energy_index: 64, price_snapshot_id: "ps_7" },
  ],
  executions: [
    { attempt: 1, model_id: "m_demo_llama", sample_index: 0, outcome: "success", output: "…", input_tokens: 612, output_tokens: 118, latency_ms: 1700, computed_cost: 0.0000436, provider_reported_cost: 0.0000436, cost_check: "match", served_host: "meta", judge_score: null, warning: null, constraint_violations: [] },
    { attempt: 1, model_id: "m_demo_llama", sample_index: 1, outcome: "success", output: "…", input_tokens: 590, output_tokens: 121, latency_ms: 1400, computed_cost: 0.0000422, provider_reported_cost: 0.0000422, cost_check: "match", served_host: "meta", judge_score: null, warning: null, constraint_violations: [] },
    { attempt: 1, model_id: "m_demo_llama", sample_index: 2, outcome: "success", output: "…", input_tokens: 612, output_tokens: 118, latency_ms: 1900, computed_cost: 0.0000436, provider_reported_cost: 0.0000436, cost_check: "match", served_host: "meta", judge_score: 1.0, warning: null, constraint_violations: [] },
    { attempt: 1, model_id: "m_demo_llama", sample_index: 3, outcome: "success", output: "…", input_tokens: 601, output_tokens: 110, latency_ms: 1600, computed_cost: 0.0000413, provider_reported_cost: 0.0000413, cost_check: "match", served_host: "meta", judge_score: null, warning: null, constraint_violations: [] },
    { attempt: 1, model_id: "m_demo_llama", sample_index: 4, outcome: "success", output: "…", input_tokens: 605, output_tokens: 115, latency_ms: 1800, computed_cost: 0.0000425, provider_reported_cost: 0.0000425, cost_check: "match", served_host: "meta", judge_score: null, warning: null, constraint_violations: [] },
  ],
  retry: { used: false, trigger: null, model_id: null },
  baseline: {
    model_id: "m_demo_hermes",
    display_name: "Hermes 4 405B",
    price_snapshot_id: "ps_3",
    is_free: false,
    cost_comparison: {
      selected_usd: 0.000044, baseline_usd: 0.001088,
      percent_saving: 95.96,
      per_request_selected_usd: 0.0000088, per_request_baseline_usd: 0.0002176,
      requests: 5,
      basis: "Estimate: the Selected model's recorded tokens priced at the Baseline's Price snapshot. The Baseline was not called.",
      unavailable_reason: null,
    },
    quality_score: 1.0, cases_scored: 30, evidence_label: "cached",
  },
  energy: {
    formula: "size_factor x (output_tokens + 0.1 x input_tokens)",
    assumptions: { factors: { small: 1, medium: 10, large: 100 }, input_weight: 0.1 },
    sensitivity: { medium_factor_range: [5, 20], ranking_changes: false },
    unit: "relative index, not kWh or CO2",
  },
  warnings: [],
  infeasible_reasons: null,
  explanation: "Llama 3.1 8B Instruct ranked first of 3 eligible candidates (4 excluded) on the cost_first preference. Cost $0.000044 against $0.001088 for the Baseline (95.96% saving). Quality is benchmark quality for this task type, not a claim about your data.",
};

const DEMO_MODELS = {
  m_demo_llama: { id: "m_demo_llama", display_name: "Llama 3.1 8B Instruct", size_class: "small", size_known: true, is_free: false, is_baseline: false },
  m_demo_mistral: { id: "m_demo_mistral", display_name: "Mistral Small 3.2 24B", size_class: "medium", size_known: true, is_free: false, is_baseline: false },
  m_demo_hermes: { id: "m_demo_hermes", display_name: "Hermes 4 405B", size_class: "large", size_known: true, is_free: false, is_baseline: true },
  m_demo_flint: { id: "m_demo_flint", display_name: "Recursive Flint 1.1", size_class: "small", size_known: true, is_free: true, is_baseline: false },
  m_demo_muse: { id: "m_demo_muse", display_name: "Meta Muse Ember 1.1", size_class: null, size_known: false, is_free: true, is_baseline: false },
  m_demo_llama33: { id: "m_demo_llama33", display_name: "Meta Llama 3.3 70B Instruct", size_class: "medium", size_known: true, is_free: false, is_baseline: false },
  m_demo_lfm: { id: "m_demo_lfm", display_name: "LiquidAI LFM 1.7B", size_class: "small", size_known: true, is_free: true, is_baseline: false },
};

/* ---------- demo states (?demo=KIND), no backend needed ---------- */

function demoReport(kind) {
  const base = JSON.parse(JSON.stringify(DEMO));
  const ex = (attempt, model_id, i, outcome, latency_ms = 1700) => ({
    ...base.executions[0], attempt, model_id, sample_index: i, outcome, latency_ms,
    output: outcome === "success" ? "…" : null,
  });
  const blank = (d, extra) => ({ ...d, eligible: false, rank: null, exclusion_reasons: [], ...extra });
  const bad = (id, name, q, p95, cost, reasons, cases = 30) => ({
    ...base.decisions[0], model_id: id, display_name: name, quality_score: q, cases_scored: cases,
    p95_latency_ms: p95, estimated_cost_per_request: cost, eligible: false, rank: null, exclusion_reasons: reasons,
  });
  switch (kind) {
    case "infeasible":
      base.outcome = "infeasible";
      base.selected_model_id = null;
      base.executions = [];
      base.baseline.cost_comparison = null;
      base.request.constraints = { min_quality: 0.99, max_cost_per_request: 0.00001, max_latency_ms: 2000 };
      base.decisions = [
        bad("m_demo_llama", "Llama 3.1 8B Instruct", 0.958, 1900, 0.0000088, ["quality_below_min"]),
        bad("m_demo_mistral", "Mistral Small 3.2 24B", 1.0, 2400, 0.0000151, ["cost_above_max", "latency_above_max"]),
        bad("m_demo_hermes", "Hermes 4 405B", 1.0, 2600, 0.0002176, ["cost_above_max", "latency_above_max"]),
        bad("m_demo_flint", "Recursive Flint 1.1", 0.975, 77000, 0, ["quality_below_min", "latency_above_max"]),
        bad("m_demo_muse", "Meta Muse Ember 1.1", 1.0, 7400, 0, ["latency_above_max"]),
        bad("m_demo_llama33", "Meta Llama 3.3 70B Instruct", 1.0, 9600, 0.00029, ["cost_above_max", "latency_above_max"]),
        bad("m_demo_lfm", "LiquidAI LFM 1.7B", null, null, 0, ["missing_evidence"], 0),
      ];
      base.explanation = "No candidate satisfied every hard constraint, so nothing was run. All 7 candidates were excluded; the limits were not relaxed.";
      return base;
    case "failed":
      base.outcome = "failed";
      base.executions = [
        ex(1, "m_demo_llama", 0, "success", 1700),
        ex(1, "m_demo_llama", 1, "success", 1400),
        ex(1, "m_demo_llama", 2, "unavailable_rate_limit", 600),
        ex(2, "m_demo_mistral", 2, "unavailable_call_error", 30000),
      ];
      base.retry = { used: true, trigger: "unavailable_rate_limit", model_id: "m_demo_mistral" };
      base.warnings = [];
      return base;
    case "retry":
      base.executions[2] = ex(1, "m_demo_llama", 2, "unavailable_rate_limit", 600);
      base.executions[3] = ex(2, "m_demo_mistral", 2, "success", 2100);
      base.executions[4] = ex(2, "m_demo_mistral", 3, "success", 2300);
      base.executions.push(ex(2, "m_demo_mistral", 4, "success", 2000));
      base.retry = { used: true, trigger: "unavailable_rate_limit", model_id: "m_demo_mistral" };
      base.warnings = [
        { kind: "low_judge_score", sample_index: 3, attempt: 2, model_id: "m_demo_mistral", message: "Judge scored this output 0.25." },
        { kind: "latency_above_max", sample_index: 3, attempt: 2, model_id: "m_demo_mistral", message: "Observed value breached the cap (latency_above_max)." },
      ];
      return base;
    case "empty":
      base.outcome = "failed";
      base.decisions = [];
      base.executions = [];
      base.selected_model_id = null;
      return base;
    case "running":
    case "lost":
      base.status = "running";
      base.outcome = null;
      base.executions = base.executions.slice(0, 2);
      if (kind === "lost") LIVE.pollFailures = 3;
      return base;
    default:
      return null;
  }
}

/* ---------- boot ---------- */

(async function boot() {
  const demo = params.get("demo");
  if (demo && !RUN_ID) {
    const rep = demoReport(demo);
    if (rep) {
      MODELS = DEMO_MODELS;
      CASES = { summarization: 30 };
      if (rep.status === "running") LIVE.startedAt = Date.now() - (demo === "lost" ? 150000 : 0);
      renderReport(rep);
      return;
    }
  }
  if (RUN_ID) {
    await loadRun(RUN_ID);
  } else if (params.get("history")) {
    await showHistory();
  } else if (params.get("evidence")) {
    await showEvidence();
  } else if (params.get("new") === "1") {
    await showSetup();
  } else {
    MODELS = DEMO_MODELS;
    CASES = { summarization: 30 };
    renderReport(DEMO);
  }
})();
