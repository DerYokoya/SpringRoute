/* SpringRoute frontend — plain JS, no build step.
 *
 * URL params:
 *   ?run=run_N   load a real run from the API (default API: http://localhost:8000)
 *   ?api=URL     override API base
 *   ?new=1       show the setup form (&model=m_N pre-selects one model)
 *   no params    shows a demo report matching the greenhouse-floor design
 */

"use strict";

const params = new URLSearchParams(location.search);
const API = params.get("api") || "http://localhost:8000";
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

/* ---------- lookups ---------- */

let MODELS = {};   // m_N -> /models row
let CASES = {};    // task_type -> benchmark case_count

async function loadLookups() {
  try {
    const [m, b] = await Promise.all([
      fetch(API + "/models").then((r) => r.json()),
      fetch(API + "/benchmarks").then((r) => r.json()),
    ]);
    for (const row of m.models || []) MODELS[row.id] = row;
    for (const t of b.task_types || []) {
      if (t.benchmark) CASES[t.name] = t.benchmark.case_count;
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
  lines.push(report.explanation || "");
  for (const d of report.decisions || []) {
    lines.push(`- ${d.display_name || d.model_id}: ${d.eligible ? "rank " + d.rank : "excluded (" + (d.exclusion_reasons || []).join(", ") + ")"}, quality ${fmtQuality(d.quality_score)}, p95 ${fmtSecs(d.p95_latency_ms)}, ~${fmtMoney(d.estimated_cost_per_request)}/req`);
  }
  navigator.clipboard?.writeText(lines.join("\n")).then(() => {
    const b = $("#copyBtn");
    if (b) { b.textContent = "Copied"; setTimeout(() => (b.textContent = "Copy summary"), 1500); }
  });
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
    html += `<div class="banner bad"><b>Infeasible.</b> ${esc(report.explanation || "No candidate satisfied every hard constraint.")}</div>`;
  } else if (outcome === "failed") {
    html += `<div class="banner bad"><b>Run failed.</b> ${esc(report.explanation || "")}</div>`;
  }

  html += `
    <div class="title-row">
      <div>
        <h1 class="page-title">${decisions.length} models on your ${nSamples} sample chats</h1>
        <p class="subtitle">Grown from your limits${lim ? ": " + esc(lim) : ""}${PREF_LABEL[req.preference] ? ", " + PREF_LABEL[req.preference] : ""}.</p>
      </div>
      <div class="actions">
        <button class="btn" id="copyBtn">Copy summary</button>
        <button class="btn primary" id="newRunBtn">New run</button>
      </div>
    </div>`;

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
    html += `<section class="card" style="margin-top:26px"><p class="exec-note" style="margin:0">${decisions.length} candidates were evaluated and all were excluded. The limits were not relaxed.</p></section>`;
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
  const copyBtn = $("#copyBtn");
  if (copyBtn) copyBtn.onclick = () => copySummary(report);
  const newBtn = $("#newRunBtn");
  if (newBtn) newBtn.onclick = () => { location.search = "?new=1"; };
  const useBtn = $("#useBtn");
  if (useBtn && selected) useBtn.onclick = () => { location.search = "?new=1&model=" + encodeURIComponent(selected.model_id); };
}

/* ---------- live (running) view ---------- */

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

  const bySample = new Map();
  for (const e of executions) {
    const cur = bySample.get(e.sample_index);
    if (!cur || e.attempt > cur.attempt) bySample.set(e.sample_index, e);
  }
  let tiles = "";
  for (let i = 0; i < Math.max(samples, 5); i++) {
    const e = bySample.get(i);
    let cls = "waiting", val = "Waiting", extra = "";
    if (e) {
      if (e.outcome === "success") { cls = "done"; val = fmtSecs(e.latency_ms); }
      else if (e.outcome && e.outcome.startsWith("unavailable")) { cls = "failed"; val = "Unavailable"; }
      else { cls = "failed"; val = "Failed"; }
    } else if (i === doneCount && samples > 0) {
      cls = "running"; val = "Running";
      extra = `<span class="s-bars"><i></i><i></i></span>`;
    }
    tiles += `<div class="sample ${cls}"><span class="s-num">${i + 1}</span>${extra}<span class="s-val">${esc(val)}</span></div>`;
  }

  const others = eligible.filter((d) => d !== selected);

  let html = `
    <h1 class="page-title">Running your ${samples || "sample"} sample chats on ${esc(runningModel)}</h1>
    <p class="subtitle">${doneCount} of ${samples || "?"} answered. Next: check the output, compare with your baseline, write the report.</p>
    <p class="limits-line">Your limits${lim ? ": " + esc(lim) : ""}${PREF_LABEL[req.preference] ? ", " + PREF_LABEL[req.preference] : ""}.</p>

    <section class="card exec-card">
      <h2 style="font-family:var(--disp);font-size:24px;font-weight:700;letter-spacing:.02em;text-transform:uppercase;margin:0">${esc(selected ? (selected.display_name || selected.model_id) : "Evaluating candidates…")}</h2>
      <p class="rc-sub" style="margin-top:4px">${selected ? esc(pickNote(selected, report, latestMsg)) : "The agent is filtering candidates against your hard constraints."}</p>
      <div class="samples">${tiles}</div>
      ${latestMsg ? `<p class="latest-line"><b>Latest${latestMsg.time ? ", " + esc(latestMsg.time) : ""}:</b> ${esc(latestMsg.text)}</p>` : ""}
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
  const r = await fetch(`${API}/runs/${encodeURIComponent(id)}`);
  if (!r.ok) throw new Error((await r.json().catch(() => ({})))?.error?.message || `HTTP ${r.status}`);
  return r.json();
}

async function loadRun(id) {
  await loadLookups();
  try {
    const report = await fetchReport(id);
    if (report.status === "done") {
      renderReport(report);
      return;
    }
    let latest = null;
    tailStream(id, (msg) => {
      latest = msg;
      const el = $(".latest-line");
      if (el) el.innerHTML = `<b>Latest${msg.time ? ", " + esc(msg.time) : ""}:</b> ${esc(msg.text)}`;
      else renderLive(report, msg);
    });
    const poll = async () => {
      try {
        const rep = await fetchReport(id);
        if (rep.status === "done") { renderReport(rep); return; }
        renderLive(rep, latest);
        setTimeout(poll, 2500);
      } catch { setTimeout(poll, 4000); }
    };
    renderLive(report, latest);
    poll();
  } catch (err) {
    $("#app").innerHTML = `<div class="banner bad">Could not load ${esc(id)}: ${esc(err.message)}.<br><br><button class="btn" onclick="location.search='?new=1'">New run</button></div>`;
    setRunMeta(id, "failed");
  }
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
              onMsg({ text: d.message, time: fmtClock(d.timestamp) });
            } catch {}
          }
        }
        event = "";
      }
    }
  } catch { /* stream is best-effort; polling still updates */ }
}

/* ---------- setup form ---------- */

async function showSetup() {
  setRunMeta("new run", "");
  $("#app").innerHTML = `<div class="loading">Loading models…</div>`;
  let models = [], taskTypes = [];
  try {
    const [m, b] = await Promise.all([
      fetch(API + "/models").then((r) => r.json()),
      fetch(API + "/benchmarks").then((r) => r.json()),
    ]);
    models = (m.models || []).filter((x) => x.enabled);
    taskTypes = (b.task_types || []).filter((t) => t.supported).map((t) => t.name);
  } catch {
    $("#app").innerHTML = `<div class="banner bad">Cannot reach the API at ${esc(API)}. Start the backend (uvicorn) or pass ?api=…</div>`;
    return;
  }

  const preset = params.get("model");
  const taskOptions = taskTypes.map((t) => `<option value="${esc(t)}">${esc(t)}</option>`).join("");
  const modelChecks = models.map((m) => `
    <label><input type="checkbox" name="allow" value="${esc(m.id)}" ${preset ? (m.id === preset ? "checked" : "") : "checked"}>
      ${esc(m.display_name)}<span class="meta">${esc(SIZE_LABEL[m.size_class] || "")} · ${m.is_free ? "free" : "paid"}</span>
    </label>`).join("");

  $("#app").innerHTML = `
    <h1 class="page-title">New run</h1>
    <p class="subtitle">Define a workload, set hard limits, and let the agent pick the smallest suitable model.</p>
    <form class="setup card" id="runForm" style="margin-top:24px;padding:22px 24px">
      <label>Task type
        <select name="task_type" required>${taskOptions}</select>
      </label>
      <label>Workload template
        <textarea name="workload_template" required placeholder="Summarize this support conversation in 3 bullet points:&#10;{{input}}">Summarize this support conversation in 3 bullet points:
{{input}}</textarea>
      </label>
      <label>Sample inputs (one per line, 5–10)
        <textarea name="samples" required placeholder="Paste 5–10 sample inputs, one per line"></textarea>
      </label>
      <div class="constraint-grid">
        <label>Min quality (0–1)<input type="number" name="min_quality" min="0" max="1" step="0.01" placeholder="0.80"></label>
        <label>Max cost / request ($)<input type="number" name="max_cost" min="0" step="0.0001" placeholder="0.0005"></label>
        <label>Max latency (ms)<input type="number" name="max_latency" min="0" step="100" placeholder="5000"></label>
      </div>
      <label>Preference
        <select name="preference">
          <option value="cost_first">Cost first</option>
          <option value="latency_first">Latency first</option>
          <option value="energy_first">Energy first</option>
        </select>
      </label>
      <label>Allow-list (all checked = Auto)
        <div class="model-picks">${modelChecks}</div>
      </label>
      <div class="form-error hidden" id="formError"></div>
      <div><button class="btn primary" type="submit" style="padding:10px 22px">Run</button></div>
    </form>`;

  $("#runForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = ev.target;
    const samples = f.samples.value.split("\n").map((s) => s.trim()).filter(Boolean);
    const err = $("#formError");
    const fail = (msg) => { err.textContent = msg; err.classList.remove("hidden"); };
    if (samples.length < 5 || samples.length > 10) return fail("Provide 5–10 sample inputs.");
    const allow = [...f.querySelectorAll('input[name="allow"]:checked')].map((i) => i.value);
    const payload = {
      task_type: f.task_type.value,
      workload_template: f.workload_template.value,
      sample_inputs: samples,
      constraints: {
        min_quality: f.min_quality.value === "" ? null : Number(f.min_quality.value),
        max_cost_per_request: f.max_cost.value === "" ? null : Number(f.max_cost.value),
        max_latency_ms: f.max_latency.value === "" ? null : Number(f.max_latency.value),
      },
      preference: f.preference.value,
      allow_list: allow.length === models.length ? null : allow,
    };
    err.classList.add("hidden");
    try {
      const res = await fetch(API + "/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) return fail(data?.error?.message || `HTTP ${res.status}`);
      location.search = "?run=" + encodeURIComponent(data.run_id);
    } catch (e) {
      fail("Request failed: " + e.message);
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

/* ---------- boot ---------- */

(async function boot() {
  if (RUN_ID) {
    await loadRun(RUN_ID);
  } else if (params.get("new") === "1") {
    await showSetup();
  } else {
    MODELS = DEMO_MODELS;
    CASES = { summarization: 30 };
    renderReport(DEMO);
  }
})();
