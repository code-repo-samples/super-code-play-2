#!/usr/bin/env node
/* =============================================================================
 * merge.js : consolidate per-machine k6 reports into one report
 *
 *   node merge.js machine1.json machine2.json [machine3.json ...]
 *   node merge.js ./reports                      (folder: uses every k6-report_*.json in it)
 *   node merge.js -o ./out/final run1/*.json     (-o = output file prefix, default <first-file-dir>/k6-report_<runId>_CONSOLIDATED)
 *   node merge.js --fail-on-sla ./reports        (exit code 1 when the consolidated SLA verdict is FAIL, e.g. to gate a CI job)
 *
 * Input  : the k6-report_<runId>_<machine>.json files written by framework.js
 * Output : <prefix>.html + <prefix>.json + <prefix>.md (markdown, for CI job summaries) + console summary (same layout as a single-machine report;
 *          the renderer is read straight out of framework.js so the two always match)
 *
 * Exact when merging: count, pass, fail, min, max, avg (count-weighted), throughput, data volumes.
 * Approximate       : p90 / p95 / median = count-weighted average of each machine's value
 *                     (k6 does not export the raw samples; the report states this in its footer).
 * ============================================================================= */
const fs = require('fs');
const path = require('path');

// ---- reuse renderer from framework.js ---------------------------------------
const src = fs.readFileSync(path.join(__dirname, 'framework.js'), 'utf8');
const blk = src.match(/\/\/ <REPORT-RENDERER-START>([\s\S]*?)\/\/ <REPORT-RENDERER-END>/);
if (!blk) { console.error('Could not find the renderer block in framework.js'); process.exit(2); }
const R = new Function(blk[1] + '\nreturn { renderHtml, renderConsole, computeTotals, evalSla, fmt, num, slaText };')();

// ---- args -------------------------------------------------------------------
let outPrefix = null, failOnSla = false; const inputs = [];
const argv = process.argv.slice(2);
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === '-o') outPrefix = argv[++i];
  else if (argv[i] === '--fail-on-sla') failOnSla = true;
  else if (fs.existsSync(argv[i]) && fs.statSync(argv[i]).isDirectory()) {
    fs.readdirSync(argv[i]).filter((f) => /^k6-report_.*\.json$/.test(f) && !/CONSOLIDATED/.test(f)).forEach((f) => inputs.push(path.join(argv[i], f)));
  } else inputs.push(argv[i]);
}
if (inputs.length < 1) { console.error('Usage: node merge.js [-o prefix] <report.json ...|folder>'); process.exit(1); }

const parts = inputs.map((f) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')); } catch (e) { console.error(`Cannot read ${f}: ${e.message}`); process.exit(1); } });
const first = parts[0];
parts.forEach((p, i) => {
  if (p.meta.profile !== first.meta.profile) console.warn(`WARN: ${inputs[i]} has profile '${p.meta.profile}', expected '${first.meta.profile}'`);
  if (p.meta.runId !== first.meta.runId) console.warn(`WARN: ${inputs[i]} has runId '${p.meta.runId}', expected '${first.meta.runId}' (set the same RUN_ID on every machine)`);
});

// ---- helpers ----------------------------------------------------------------
const sum = (a, f) => a.reduce((s, x) => s + (x[f] || 0), 0);
function wavg(items, valueKey, weightKey) {
  let w = 0, s = 0;
  items.forEach((x) => { if (x[valueKey] !== null && x[valueKey] !== undefined) { const k = x[weightKey] || 0; s += x[valueKey] * k; w += k; } });
  return w ? s / w : null;
}
function minOf(items, k) { const v = items.map((x) => x[k]).filter((x) => x !== null && x !== undefined); return v.length ? Math.min(...v) : null; }
function maxOf(items, k) { const v = items.map((x) => x[k]).filter((x) => x !== null && x !== undefined); return v.length ? Math.max(...v) : null; }
function mergeRows(lists) {
  return first.overall.map((_, idx) => {
    const rows = lists.map((l) => l[idx]).filter(Boolean);
    return {
      name: rows[0].name, sla: rows[0].sla,
      count: sum(rows, 'count'), pass: sum(rows, 'pass'), fail: sum(rows, 'fail'), durN: sum(rows, 'durN'),
      min: minOf(rows, 'min'), max: maxOf(rows, 'max'),
      avg: wavg(rows, 'avg', 'durN'), p90: wavg(rows, 'p90', 'durN'), p95: wavg(rows, 'p95', 'durN'),
    };
  });
}

// ---- merge ------------------------------------------------------------------
const machines = []; parts.forEach((p) => p.meta.machines.forEach((m) => { if (machines.indexOf(m) < 0) machines.push(m); }));
const exec = {
  iterations: sum(parts.map((p) => p.exec), 'iterations'), iterRate: sum(parts.map((p) => p.exec), 'iterRate'),
  vusMax: sum(parts.map((p) => p.exec), 'vusMax'), dropped: sum(parts.map((p) => p.exec), 'dropped'), recycled: sum(parts.map((p) => p.exec), 'recycled'),
  reqs: sum(parts.map((p) => p.exec), 'reqs'), reqRate: sum(parts.map((p) => p.exec), 'reqRate'),
  dataSent: sum(parts.map((p) => p.exec), 'dataSent'), sentRate: sum(parts.map((p) => p.exec), 'sentRate'),
  dataRecv: sum(parts.map((p) => p.exec), 'dataRecv'), recvRate: sum(parts.map((p) => p.exec), 'recvRate'),
};

const byPhase = {};
first.phases.forEach((ph) => { byPhase[ph.name] = mergeRows(parts.map((p) => p.byPhase[ph.name] || [])); });

const errMap = {};
parts.forEach((p) => p.errors.forEach((e) => { const k = e.txn + '|' + e.key; if (!errMap[k]) errMap[k] = Object.assign({}, e, { count: 0 }); errMap[k].count += e.count; }));

const network = first.network.map((row, i) => {
  const items = parts.map((p) => Object.assign({}, p.network[i], { w: row.key === 'iteration_duration' ? p.exec.iterations : p.exec.reqs }));
  return { key: row.key, label: row.label, avg: wavg(items, 'avg', 'w'), med: wavg(items, 'med', 'w'), p90: wavg(items, 'p90', 'w'), p95: wavg(items, 'p95', 'w'), min: minOf(items, 'min'), max: maxOf(items, 'max') };
});

const machineTxn = first.overall.map((r, idx) => {
  const byMachine = {};
  parts.forEach((p) => { const x = p.overall[idx]; if (x) byMachine[p.meta.machines[0]] = { count: x.count, p95: x.p95 }; });
  return { name: r.name, byMachine };
});

// machine_<id>.json (machine-info.js) and sysmon_<id>.json (sysmon.js) sit next to each report; they feed the resources section
const dirs = Array.from(new Set(inputs.map((f) => path.dirname(f))));
const sidecar = (name) => { for (const d of dirs) { const f = path.join(d, name); if (fs.existsSync(f)) { try { return JSON.parse(fs.readFileSync(f, 'utf8')); } catch (e) { return null; } } } return null; };
const resources = [];
parts.forEach((p) => { const id = p.meta.machines[0], mi = sidecar(`machine_${id}.json`), sm = sidecar(`sysmon_${id}.json`);
  if (mi || sm) resources.push(Object.assign({ machine: id, os: mi && mi.os, cpuModel: mi && mi.cpuModel, cores: (sm && sm.cores) || (mi && mi.cores), memTotalMB: (sm && sm.memTotalMB) || (mi && mi.memTotalMB), runnerName: mi && mi.runnerName }, sm || {})); });

const model = {
  meta: {
    testName: first.meta.testName, profile: first.meta.profile, runId: first.meta.runId, runName: first.meta.runName, targetEnv: first.meta.targetEnv, tpsOverride: first.meta.tpsOverride, machines, shardCount: parts.length,
    baseUrl: first.meta.baseUrl, start: parts.map((p) => p.meta.start).sort()[0], end: parts.map((p) => p.meta.end).sort().pop(),
    durationSec: Math.max(...parts.map((p) => p.meta.durationSec)), merged: true,
  },
  exec, phases: first.phases, overall: mergeRows(parts.map((p) => p.overall)), byPhase,
  errors: Object.keys(errMap).map((k) => errMap[k]), network, machineTxn, resources,
};

// ---- output -----------------------------------------------------------------
const prefix = outPrefix || path.join(path.dirname(inputs[0]), `k6-report_${model.meta.runId}_CONSOLIDATED`);
fs.mkdirSync(path.dirname(prefix), { recursive: true });
fs.writeFileSync(prefix + '.html', R.renderHtml(model));
fs.writeFileSync(prefix + '.json', JSON.stringify(model));
const T = R.computeTotals(model);
const md = [];
md.push(`## ${model.meta.testName} · ${model.meta.profile} · ${T.verdict === 'N/A' ? 'no SLA defined' : 'SLA ' + T.verdict}`, '',
  `Run ${model.meta.runName ? '**' + model.meta.runName + '** ' : ''}\`${model.meta.runId}\`${model.meta.targetEnv ? ' · environment **' + model.meta.targetEnv + '**' : ''}${model.meta.tpsOverride ? ' · TPS override **' + model.meta.tpsOverride + '**' : ''} · ${model.meta.machines.length} machine(s): ${model.meta.machines.join(', ')} · ${R.fmt(model.meta.durationSec, 0)} s`, '',
  `| Transactions | Passed | Failed | Error rate | SLA met | Iterations | Req/s | Dropped iterations |`, `|---:|---:|---:|---:|---:|---:|---:|---:|`,
  `| ${R.num(T.count)} | ${R.num(T.pass)} | ${R.num(T.fail)} | ${R.fmt(T.errPct, 2)}% | ${T.slaTotal ? T.slaMet + '/' + T.slaTotal : '-'} | ${R.num(exec.iterations)} | ${R.fmt(exec.reqRate, 2)} | ${R.num(exec.dropped)} |`, '',
  '### Transactions (ms)', '', '| Transaction | SLA | Min | Max | Avg | P90 | P95 | Count | Pass | Fail | SLA met |', '|:--|:--|---:|---:|---:|---:|---:|---:|---:|---:|:-:|');
model.overall.forEach((r) => { const ev = R.evalSla(r); md.push(`| ${r.name} | ${R.slaText(r.sla)} | ${R.fmt(r.min)} | ${R.fmt(r.max)} | ${R.fmt(r.avg)} | ${R.fmt(r.p90)} | ${R.fmt(r.p95)} | ${R.num(r.count)} | ${R.num(r.pass)} | ${R.num(r.fail)} | ${ev.met === null ? '-' : ev.met ? 'yes' : 'NO'} |`); });
md.push('', '### Errors', '');
if (model.errors.length) { md.push('| Type | Description | Transaction | Count |', '|:--|:--|:--|---:|'); model.errors.slice().sort((a, b) => b.count - a.count).forEach((e) => md.push(`| ${e.type} | ${e.desc} | ${e.txn} | ${R.num(e.count)} |`)); } else md.push('No errors recorded.');
if (T.breaches.length) md.push('', `**SLA breaches:** ${T.breaches.join('; ')}`);
if (resources.length) {
  md.push('', '### Runner machines and resource usage', '', '| Machine | OS | CPU | Mem | CPU avg % | CPU p95 % | CPU max % | Mem max MB | k6 CPU avg / max % | k6 RSS max MB | Net in / out peak Mbps |', '|:--|:--|:--|---:|---:|---:|---:|---:|---:|---:|---:|');
  resources.forEach((r) => md.push(`| ${r.machine} | ${r.os || '-'} | ${r.cpuModel || '-'} x ${r.cores || '?'} | ${R.fmt((r.memTotalMB || 0) / 1024, 1)} GB | ${R.fmt(r.cpuAvg)} | ${R.fmt(r.cpuP95)} | ${R.fmt(r.cpuMax)} | ${R.num(r.memMaxMB)} (${R.fmt(r.memMaxPct, 0)}%) | ${R.fmt(r.k6CpuAvg)} / ${R.fmt(r.k6CpuMax)} | ${R.num(r.k6RssMaxMB)} | ${R.fmt(r.netRxPeakMbps, 1)} / ${R.fmt(r.netTxPeakMbps, 1)} |`));
  if (resources.some((r) => r.pressure)) md.push('', '**Load generator pressure:** CPU p95 >= 85% or memory >= 90% on at least one runner. Results may be limited by the runner, not by the system under test. Add runners or use a larger runner.');
}
md.push('', `_p90/p95 across ${model.meta.machines.length} machine(s) are count-weighted approximations; everything else is exact._`, '');
fs.writeFileSync(prefix + '.md', md.join('\n'));
console.log(R.renderConsole(model));
console.log(`Merged ${parts.length} file(s) -> ${prefix}.html / .json / .md`);
if (failOnSla && T.verdict === 'FAIL') { console.error(`SLA gate: FAIL (${T.breaches.join('; ')})`); process.exitCode = 1; }
