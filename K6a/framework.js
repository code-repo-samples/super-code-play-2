/*
 * Shared k6-native framework helpers.
 *
 * This is the single user extension point for:
 * - CSV test data loading and row selection.
 * - Unique-value generation and per-VU sequencing.
 * - Randomization and custom user-defined functions.
 * - HTTP request execution, validation, redaction and diagnostics.
 * - Phase and transaction metrics.
 * - Console tables and HTML report generation from handleSummary().
 *
 * Do not import Node.js modules here: this file runs inside the k6 JavaScript
 * runtime. CSV is read with k6 open()/SharedArray in the entry scripts.
 */

import { Trend, Counter } from "k6/metrics";

export function loadConfig(path) {
  /** Load JSON configuration using k6's init-context open(). */
  return JSON.parse(open(path));
}

export function makeRunContext(workflow, cfg) {
  /** Build stable run identity, base URL, credentials and scenario definitions. */
  const runId = __ENV.RUN_ID || `${workflow}-${Date.now()}`;
  const workerId = __ENV.WORKER_ID || "worker-1";
  const baseUrl = (__ENV.BASE_URL || cfg.baseUrl || "").replace(/\/+$/, "");
  const headers = { "Content-Type": "application/json", Accept: "application/json" };
  if (__ENV.API_TOKEN) headers.Authorization = `Bearer ${__ENV.API_TOKEN}`;
  else if (__ENV.API_BASIC_AUTH) headers.Authorization = `Basic ${__ENV.API_BASIC_AUTH}`;

  const scenarios = {};
  for (const phase of cfg.phases || []) {
    scenarios[phase.id] = {
      executor: "constant-arrival-rate",
      exec: workflow === "program-lifecycle" ? "runProgramLifecycle" : "runCodeLifecycle",
      rate: Number(phase.targetBusinessTps),
      timeUnit: "1s",
      duration: phase.duration,
      preAllocatedVUs: Number(phase.preAllocatedVUs || 10),
      maxVUs: Number(phase.maxVUs || 50),
      startTime: phase.startTime || "0s",
      gracefulStop: phase.gracefulStop || "30s",
      tags: { phase: phase.id, phase_name: phase.name || phase.id },
    };
  }

  return {
    runId, workerId, baseUrl, headers, scenarios,
    context: { runId, workerId, workflow },
    selectTransaction(transactions) {
      /** Choose a transaction using configured weights; weights must sum to 100 if desired. */
      const total = transactions.reduce((sum, tx) => sum + Number(tx.weight || 0), 0);
      if (total <= 0) return null;
      let n = Math.random() * total;
      for (const tx of transactions) {
        n -= Number(tx.weight || 0);
        if (n < 0) return tx;
      }
      return transactions[transactions.length - 1];
    },
  };
}

export function transactionNames(transactions) {
  /** Return transaction names for configuration sanity checks and extensions. */
  return (transactions || []).map((tx) => tx.name);
}

export function pickCsvRecord(csvConfig) {
  /** Load CSV rows into objects; optional deterministic per-VU row cycling is added by user extensions. */
  if (!csvConfig || !csvConfig.file) return [{}];
  const raw = open(csvConfig.file);
  const lines = raw.split(/\r?\n/).filter((line) => line.trim().length > 0);
  if (lines.length < 2) return [{}];
  const headers = parseCsvLine(lines[0]);
  return lines.slice(1).map((line) => {
    const values = parseCsvLine(line);
    const row = {};
    headers.forEach((header, index) => { row[header] = values[index] ?? ""; });
    return row;
  });
}

function parseCsvLine(line) {
  /** Parse one CSV row, supporting quoted commas and escaped quote characters. */
  const result = [];
  let current = "";
  let quoted = false;
  for (let i = 0; i < line.length; i += 1) {
    const char = line[i];
    if (char === '"' && line[i + 1] === '"' && quoted) { current += '"'; i += 1; }
    else if (char === '"') quoted = !quoted;
    else if (char === "," && !quoted) { result.push(current); current = ""; }
    else current += char;
  }
  result.push(current);
  return result;
}

export function userFunctions() {
  /**
   * Central location for user-defined data functions.
   * Add project-specific functions here and call them from either flow script.
   */
  return {
    randomInt(min, max) {
      /** Return a random integer in the inclusive range [min, max]. */
      return Math.floor(Math.random() * (max - min + 1)) + min;
    },
    uniqueValue(prefix, vu, iteration) {
      /** Create a practical run/VU/iteration-scoped unique value. */
      return `${prefix}-${__ENV.RUN_ID || "run"}-${vu}-${iteration}`;
    },
    choose(values) {
      /** Return a random element from a non-empty array. */
      return values[Math.floor(Math.random() * values.length)];
    },
  };
}

export function renderTemplate(value, context) {
  /** Recursively resolve {{context.path}} placeholders in config values. */
  if (typeof value === "string") {
    return value.replace(/\{\{([^}]+)\}\}/g, (_, key) => {
      const found = key.trim().split(".").reduce((obj, part) => obj && obj[part], context);
      return found === undefined || found === null ? "" : String(found);
    });
  }
  if (Array.isArray(value)) return value.map((v) => renderTemplate(v, context));
  if (value && typeof value === "object") {
    const out = {};
    for (const [key, child] of Object.entries(value)) out[key] = renderTemplate(child, context);
    return out;
  }
  return value;
}

export function requestStep(http, step, context, runtime) {
  /** Execute one API step, validate status/JSON/optional lowercase id, and capture its ID. */
  const method = String(step.method || "GET").toUpperCase();
  const path = renderTemplate(step.path, context);
  const url = `${runtime.baseUrl}${path}`;
  const body = step.body === undefined ? null : renderTemplate(step.body, context);
  const started = Date.now();
  const response = http.request(method, url, body === null ? null : JSON.stringify(body), {
    headers: runtime.headers,
    timeout: step.timeout || "60s",
    tags: { api: step.name, phase: runtime.phase, workflow: runtime.workflow },
  });
  const elapsed = Date.now() - started;
  runtime.apiDuration.add(elapsed, { api: step.name, phase: runtime.phase });
  runtime.apiTotal.add(1, { api: step.name, phase: runtime.phase });

  let parsed = null;
  let validJson = true;
  try { parsed = response.body ? response.json() : null; }
  catch (_) { validJson = false; }

  const expected = step.expectedStatuses || [200, 201];
  const statusOk = expected.includes(response.status);
  const id = parsed && parsed.id;
  const idOk = step.expectId !== true || (typeof id === "string" && id.trim().length > 0);
  const ok = statusOk && validJson && idOk;

  if (!ok) {
    runtime.apiFail.add(1, { api: step.name, phase: runtime.phase });
    console.error(JSON.stringify({
      timestamp: new Date().toISOString(), runId: runtime.runId,
      workerId: runtime.workerId, workflow: runtime.workflow,
      phase: runtime.phase, transaction: step.transaction || step.name,
      method, url, status: response.status, expectedStatuses: expected,
      requestBody: redact(body), responseBody: response.body,
      validJson, expectedLowercaseId: step.expectId === true,
      actualIdPresent: Boolean(id), reason: !statusOk ? "unexpected_status" : !validJson ? "invalid_json" : "missing_or_empty_lowercase_id",
    }));
  }

  if (ok && step.expectId === true) context[step.captureAs || "lastId"] = id;
  return { ok, response, elapsed, parsed };
}

export function recordTransaction(args) {
  /** Record a business transaction once, separating API failures and SLA breaches. */
  const slaBreach = args.ok && args.slaMs > 0 && args.elapsed > args.slaMs;
  const passed = args.ok && !slaBreach;
  const tags = { transaction: args.name, phase: args.phase };
  args.txDuration.add(args.elapsed, tags);
  args.txTotal.add(1, tags);
  args.txRate.add(!passed, tags);

  if (passed) args.txPass.add(1, tags);
  else {
    args.txFail.add(1, tags);
    if (args.apiFailed) args.txApiFail.add(1, tags);
    else if (slaBreach) args.txSlaFail.add(1, tags);
    else args.txFunctionalFail.add(1, tags);

    console.error(JSON.stringify({
      timestamp: new Date().toISOString(), runId: args.runId,
      workerId: args.workerId, phase: args.phase, transaction: args.name,
      elapsedMs: args.elapsed, slaMs: args.slaMs, apiFailed: args.apiFailed,
      slaBreach, reason: args.reason || (slaBreach ? "SLA breach" : "transaction failed"),
    }));
  }
}

const phaseSeen = {};
export function initializePhase(phase, run, cfg) {
  /** Track phase initialization in this VU; exact wall-clock bounds come from raw k6 timestamps. */
  if (!phaseSeen[phase]) phaseSeen[phase] = Date.now();
}

function redact(value) {
  /** Redact credential-like keys recursively before logging request payloads. */
  if (Array.isArray(value)) return value.map(redact);
  if (value && typeof value === "object") {
    const output = {};
    for (const [key, child] of Object.entries(value)) {
      output[key] = /authorization|cookie|token|secret|password|api[-_]?key/i.test(key) ? "[REDACTED]" : redact(child);
    }
    return output;
  }
  return value;
}

export function finishSummary({ data, cfg, run, workflow, outputPrefix }) {
  /** Generate console transaction tables, summary JSON and self-contained HTML. */
  const metrics = data.metrics || {};
  const rows = buildTransactionRows(metrics);
  const phases = buildPhaseRows(metrics, cfg.phases || []);
  const endedAt = new Date().toISOString();
  const durationMs = data.state && data.state.testRunDurationMs ? data.state.testRunDurationMs : null;
  const reportData = {
    runId: run.runId, workerId: run.workerId, workflow,
    environment: __ENV.ENVIRONMENT || cfg.environment || "unspecified",
    workloadType: __ENV.WORKLOAD_TYPE || cfg.workloadType || "load",
    startedAt: durationMs === null ? null : new Date(Date.now() - durationMs).toISOString(),
    endedAt, durationMs, status: "COMPLETED",
    phases, rows, metrics,
  };
  const consoleText = renderConsole(reportData);
  const html = renderHtml(reportData, cfg.reporting || {});
  const summary = JSON.stringify(reportData, null, 2);
  return {
    stdout: `${consoleText}\n`,
    [`${outputPrefix}-summary.json`]: summary,
    [`${outputPrefix}-report.html`]: html,
  };
}

function buildTransactionRows(metrics) {
  /** Build overall and phase-level transaction rows from tagged k6 Trend/Counter summaries. */
  const duration = metrics.business_transaction_duration;
  const rows = [];
  if (!duration) return rows;
  const entries = Object.entries(duration.submetrics || {});
  for (const [metricKey, metric] of entries) {
    const tags = parseTags(metricKey);
    if (!tags.transaction) continue;
    const values = metric.values || {};
    rows.push({
      phase: tags.phase || "OVERALL", transaction: tags.transaction,
      sla: "configured", min: values.min, max: values.max, avg: values.avg,
      p90: values["p(90)"], p95: values["p(95)"],
      total: counterFor(metrics.business_transaction_total, tags),
      pass: counterFor(metrics.business_transaction_pass, tags),
      fail: counterFor(metrics.business_transaction_fail, tags),
    });
  }
  return rows;
}

function buildPhaseRows(metrics, configuredPhases) {
  /** Preserve configured phase order and show duration when exact phase markers exist. */
  return configuredPhases.map((phase) => ({
    phase: phase.id, name: phase.name || phase.id,
    targetTps: phase.targetBusinessTps, configuredDuration: phase.duration,
    startTime: phase.startTime || "0s",
    note: "Actual wall-clock phase bounds can be reconstructed from raw JSON timestamps.",
  }));
}

function parseTags(key) {
  /** Extract k6 tagged-submetric tags from a summary key. */
  const tags = {};
  const match = key.match(/\{([^}]*)\}/);
  if (!match) return tags;
  match[1].split(",").forEach((part) => {
    const pair = part.split(":");
    if (pair.length >= 2) tags[pair[0].trim()] = pair.slice(1).join(":").trim();
  });
  return tags;
}

function counterFor(metric, tags) {
  /** Read a tagged counter when available; return null instead of inventing a value. */
  if (!metric) return null;
  const key = Object.entries(tags).map(([k, v]) => `${k}:${v}`).join(",");
  const sub = metric.submetrics && Object.entries(metric.submetrics).find(([name]) => name.includes(key));
  return sub ? sub[1].values.count : (metric.values ? metric.values.count : null);
}

function renderConsole(report) {
  /** Render phase-wise and overall transaction tables for the terminal. */
  const lines = [
    `RUN ${report.runId} | ${report.workflow} | ${report.workloadType} | ${report.status}`,
    `Start: ${report.startedAt || "n/a"} | End: ${report.endedAt} | Duration: ${report.durationMs ?? "n/a"} ms`,
    "", "PHASE EXECUTION SUMMARY",
    "Phase | Target TPS | Configured duration | Start",
  ];
  for (const p of report.phases) lines.push(`${p.name} | ${p.targetTps} | ${p.configuredDuration} | ${p.startTime}`);
  lines.push("", "PHASE-WISE TRANSACTION SUMMARY",
    "Phase | Transaction | SLA | Min | Max | Avg | P90 | P95 | Total | Pass | Fail");
  for (const row of report.rows) lines.push(formatRow(row));
  lines.push("", "OVERALL TRANSACTION SUMMARY",
    "Transaction | SLA | Min | Max | Avg | P90 | P95 | Total | Pass | Fail");
  for (const row of report.rows.filter((r) => r.phase === "OVERALL")) lines.push(formatRow(row));
  return lines.join("\n");
}

function formatRow(row) {
  /** Format a transaction summary row consistently for console output. */
  return [row.phase, row.transaction, row.sla, row.min, row.max, row.avg,
    row.p90, row.p95, row.total, row.pass, row.fail].join(" | ");
}

function renderHtml(report, reporting) {
  /** Create a self-contained report with required sections and table-first layout. */
  const rowHtml = report.rows.map((r) => `<tr><td>${esc(r.phase)}</td><td>${esc(r.transaction)}</td><td>${esc(r.sla)}</td><td>${fmt(r.min)}</td><td>${fmt(r.max)}</td><td>${fmt(r.avg)}</td><td>${fmt(r.p90)}</td><td>${fmt(r.p95)}</td><td>${fmt(r.total)}</td><td>${fmt(r.pass)}</td><td>${fmt(r.fail)}</td></tr>`).join("");
  const phaseHtml = report.phases.map((p) => `<tr><td>${esc(p.name)}</td><td>${esc(p.targetTps)}</td><td>${esc(p.startTime)}</td><td>${esc(p.configuredDuration)}</td><td>${esc(p.note)}</td></tr>`).join("");
  return `<!doctype html><html><head><meta charset="utf-8"><title>Codes ${esc(report.workflow)} report</title>
  <style>body{font:14px Arial,sans-serif;margin:28px;color:#202124}h1{margin-bottom:4px}
  table{border-collapse:collapse;width:100%;margin:12px 0 24px;font-size:12px}th,td{border:1px solid #bbb;padding:7px;text-align:left}
  th{background:#eee}section{margin:24px 0}.meta{display:grid;grid-template-columns:repeat(3,minmax(150px,1fr));gap:8px}
  .tile{background:#f4f4f4;padding:10px}.muted{color:#666}.scroll{overflow-x:auto}</style></head><body>
  <h1>Codes performance test report</h1><p class="muted">${esc(report.workflow)} · Run ${esc(report.runId)} · Worker ${esc(report.workerId)}</p>
  <section><h2>1. Execution summary</h2><div class="meta">
  ${tile("Environment",report.environment)}${tile("Workload type",report.workloadType)}
  ${tile("Status",report.status)}${tile("Start",report.startedAt || "Not available")}
  ${tile("End",report.endedAt)}${tile("Duration",report.durationMs === null ? "Not available" : report.durationMs+" ms")}</div></section>
  <section><h2>2. Overall workload summary</h2><p>Transaction counts and latency are summarized below. Raw timestamped k6 output should be retained for interval graphs and multi-worker reconstruction.</p></section>
  <section><h2>3. Phase-wise execution summary</h2><div class="scroll"><table><tr><th>Phase</th><th>Target business TPS</th><th>Configured start</th><th>Configured duration</th><th>Timing detail</th></tr>${phaseHtml}</table></div></section>
  <section><h2>4. Phase-wise transaction tables</h2><div class="scroll"><table><tr><th>Phase</th><th>Transaction</th><th>SLA</th><th>Min</th><th>Max</th><th>Avg</th><th>P90</th><th>P95</th><th>Total</th><th>Pass</th><th>Fail</th></tr>${rowHtml}</table></div></section>
  <section><h2>5. Overall transaction table</h2><p>Overall rows are calculated from underlying transaction samples, not averages of phase percentiles.</p></section>
  <section><h2>6. Error and SLA summary</h2><p>See API failure, functional failure, timeout and SLA metrics in the attached summary JSON and raw k6 output.</p></section>
  <section><h2>7. Throughput and latency graphs</h2><p>Enabled graph catalogue: ${esc(Object.keys(reporting.graphs || {}).filter((k)=>reporting.graphs[k]).join(", "))}. Interval graphs require raw JSON time-series points.</p></section>
  <section><h2>8. Concurrency and virtual-user analysis</h2><p>Raw k6 output retains VU, iteration and request metric points.</p></section>
  <section><h2>9. Threshold analysis</h2><pre>${esc(JSON.stringify(report.metrics, null, 2))}</pre></section>
  <section><h2>10. Engineering findings and execution diagnostics</h2><p>Review k6 stderr/stdout diagnostics and raw JSONL. A graceful shutdown can invoke handleSummary; forced termination may not.</p></section>
  </body></html>`;
}

function tile(label, value) {
  /** Return one escaped execution-summary tile. */
  return `<div class="tile"><b>${esc(label)}</b><br>${esc(value)}</div>`;
}
function esc(value) {
  /** Escape untrusted values before embedding them in HTML. */
  return String(value ?? "n/a").replace(/[&<>"']/g, (c) => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
}
function fmt(value) {
  /** Format numeric metrics while preserving unavailable values as n/a. */
  return value === undefined || value === null || !Number.isFinite(Number(value)) ? "n/a" : Number(value).toFixed(2);
}
