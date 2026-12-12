#!/usr/bin/env node
// k6 offline HTML report: streaming (low memory), multi-runner, mergeable.
//
// One runner:      node generate-report.mjs --input results.json.gz --output reports/k6-report.html [--partial partial.json.gz]
// Consolidate:     node generate-report.mjs --merge partials/ --output reports/consolidated.html
// Several raws:    node generate-report.mjs --input r1.json.gz --input r2.json.gz --output all.html   (read one at a time)
//
// Your existing artefacts are used as they are (nothing in the k6 scripts changes):
//   --config / REPORT_CONFIG_FILE / REPORT_CONFIG_JSON   report-config.mjs format (title, timeZone, bucketSeconds, sections, transactionNames, showRampPhases ...)
//   --sla    / SLA_FILE / SLA_JSON                       mixcodes_sla.json format ({api:{p90,minCount,errorRate}} or {default,transactions})
//   summary JSON written by your handleSummary (createReportSummary): runId, workerId, workflow, environment, workloadType,
//   options.scenarios (target rates), sla, reporting. Found automatically next to each raw file (<name>-summary.json or summary.json) or via --summary.
//   SUMMARY_DIR / SUMMARY_FILE decide the default output path (reports/k6-report.html), exactly as before.
import fs from 'node:fs';
import path from 'node:path';
import readline from 'node:readline';
import zlib from 'node:zlib';

const USAGE = `Usage:
  node generate-report.mjs --input <raw.json[.gz] | directory | -> [--input ...] [options]
  node generate-report.mjs --merge <partial.json.gz | directory> [--merge ...] [options]

Options:
  --input <path>          raw k6 NDJSON (--out json), .gz ok, '-' = stdin, or a directory (repeatable; or positional)
  --merge <path>          partial aggregates written by --partial (repeatable) -> consolidated report
  --partial <file>        also write this run's small mergeable aggregate (use .gz)
  --output <report.html>  report path (model JSON is written next to it as *-model.json)
  --out <dir>             same, as a directory containing k6-report.html
  --config <file>         report config JSON (also REPORT_CONFIG_FILE / REPORT_CONFIG_JSON)
  --sla <file>            SLA JSON (also SLA_FILE / SLA_JSON)
  --summary <file>        run summary JSON from handleSummary (repeatable, one per --input); auto-detected if omitted
  --runner-id <id>        runner name (repeatable, one per --input); default workerId from summary, WORKER_ID, RUNNER_SHARD, RUNNER_ID
  --bucket <seconds>      time bucket size (default config.bucketSeconds or 10)
  --expected-workers <n>  warn if the number of runners differs
  --title <text>          report title
  --system <file.csv>     runner CPU/memory samples from monitor.sh (repeatable, one per --input)
  --no-charts             tables and histogram only (no JavaScript in the report)
  --bucket-table          include the raw time-bucket table`;

const env = process.env;
const argv = process.argv.slice(2);
const opt = { input: [], merge: [], summary: [], 'runner-id': [], system: [] };
const MULTI = new Set(['input', 'merge', 'summary', 'runner-id', 'system']);
const VALUE = new Set([...MULTI, 'out', 'output', 'config', 'sla', 'bucket', 'title', 'partial', 'expected-workers']);
const BOOL = new Set(['no-charts', 'bucket-table', 'help']);
class UserError extends Error {}
for (let i = 0; i < argv.length; i++) {
  const a = argv[i];
  if (!a.startsWith('--')) { opt.input.push(a); continue; }
  const k = a.slice(2);
  if (BOOL.has(k)) { opt[k] = true; continue; }
  if (!VALUE.has(k)) { console.error('Unknown option ' + a + '\n\n' + USAGE); process.exit(1); }
  const v = argv[++i];
  if (v === undefined || v.startsWith('--')) { console.error('Missing value for ' + a + '\n\n' + USAGE); process.exit(1); }
  if (MULTI.has(k)) opt[k].push(v); else opt[k] = v;
}

// ---------- helpers ----------
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const rd = (v, d = 2) => (v == null || !Number.isFinite(v) ? null : +v.toFixed(d));
const show = (v, d = 2) => (v == null || !Number.isFinite(v) ? 'N/A' : String(+v.toFixed(d)));
const num = (v) => (v === null || v === undefined || v === '' || !Number.isFinite(+v) ? null : +v);
const readJson = (f) => JSON.parse(fs.readFileSync(f, 'utf8').replace(/^\uFEFF/, ''));
const isGz = (f) => /\.gz$/i.test(f);
const addNum = (m, k, v) => m.set(k, (m.get(k) || 0) + v);

// Sparse log-bucket histogram: constant memory per series, ~1% relative error on percentiles, exactly mergeable.
// Count, min, max and sum (avg) are exact.
const LOG_R = Math.log(1.01);
class Hist {
  constructor() { this.n = 0; this.sum = 0; this.min = Infinity; this.max = -Infinity; this.m = new Map(); }
  add(v) {
    this.n++; this.sum += v;
    if (v < this.min) this.min = v;
    if (v > this.max) this.max = v;
    const k = v < 0.01 ? 0 : 1 + Math.floor(Math.log(v / 0.01) / LOG_R);
    this.m.set(k, (this.m.get(k) || 0) + 1);
  }
  merge(o) {
    if (!o || !o.n) return;
    this.n += o.n; this.sum += o.sum;
    if (o.min < this.min) this.min = o.min;
    if (o.max > this.max) this.max = o.max;
    for (const [k, c] of o.m) this.m.set(k, (this.m.get(k) || 0) + c);
  }
  qs(ps) {
    if (!this.n) return ps.map(() => null);
    const keys = [...this.m.keys()].sort((a, b) => a - b);
    const out = [];
    let c = 0, ki = 0;
    for (const p of ps) {
      const target = Math.ceil((p / 100) * this.n);
      while (ki < keys.length - 1 && c + this.m.get(keys[ki]) < target) c += this.m.get(keys[ki++]);
      const k = keys[ki];
      const v = k === 0 ? 0.005 : 0.01 * Math.exp((k - 0.5) * LOG_R);
      out.push(Math.min(this.max, Math.max(this.min, v)));
    }
    return out;
  }
  q(p) { return this.qs([p])[0]; }
  toJSON() { return { $h: { n: this.n, sum: this.sum, min: this.n ? this.min : null, max: this.n ? this.max : null, m: [...this.m] } }; }
  static from(o) { const h = new Hist(); h.n = o.n; h.sum = o.sum; h.min = o.min == null ? Infinity : o.min; h.max = o.max == null ? -Infinity : o.max; h.m = new Map(o.m); return h; }
}
function stats(h) {
  if (!h || !h.n) return null;
  const [p90, p95, p99] = h.qs([90, 95, 99]);
  return { n: h.n, min: h.min, max: h.max, avg: h.sum / h.n, p90, p95, p99 };
}

// ---------- aggregate state (serialisable, mergeable) ----------
const EDGES = [0, 50, 100, 250, 500, 1000, 2000, 5000, Infinity];
const mk = () => ({ n: 0, fail: 0, durs: new Hist() });
const mergeMk = (a, b) => { a.n += b.n; a.fail += b.fail; a.durs.merge(b.durs); };
const mergeMkMap = (a, b) => { for (const [k, v] of b) { let x = a.get(k); if (!x) { x = mk(); a.set(k, x); } mergeMk(x, v); } };
const addMap = (a, b) => { for (const [k, v] of b) addNum(a, k, v); };
const mkRunner = (id, meta) => ({ id, n: 0, fail: 0, durs: new Hist(), tmin: null, tmax: null, vus: new Map(), cnt: new Map(), iter: 0, drop: 0, meta: meta || {}, stages: null });

class Agg {
  constructor(step) {
    this.format = 'k6-report-partial'; this.version = 1;
    this.step = step; this.stepMs = Math.round(step * 1000);
    this.runners = new Map(); this.apis = new Map(); this.phases = new Map();
    this.statusAll = new Map(); this.errs = new Map(); this.iter = new Map(); this.drop = new Map(); this.gdur = new Map();
    this.allDur = new Hist(); this.hist = EDGES.slice(0, -1).map(() => 0);
    this.haveIter = false; this.haveDrop = false; this.haveFail = false;
    this.totalReq = 0; this.totalFail = 0; this.totalIter = 0; this.totalDrop = 0; this.pointCount = 0; this.badLines = 0;
    this.tmin = null; this.tmax = null;
  }
  api(nm) { let a = this.apis.get(nm); if (!a) { a = { ...mk(), ph: new Map(), b: new Map(), status: new Map() }; this.apis.set(nm, a); } return a; }
  mergeFrom(o) {
    if (o.step !== this.step) throw new UserError('Bucket size differs between inputs (' + o.step + ' s vs ' + this.step + ' s); use the same --bucket for every runner');
    for (const [id, R] of o.runners) {
      if (this.runners.has(id)) throw new UserError('Duplicate runner id "' + id + '"; set a distinct WORKER_ID (or --runner-id) for every runner');
      this.runners.set(id, R);
    }
    for (const [nm, b] of o.apis) {
      const a = this.api(nm);
      mergeMk(a, b); mergeMkMap(a.ph, b.ph); mergeMkMap(a.b, b.b); addMap(a.status, b.status);
    }
    for (const [nm, P] of o.phases) {
      let x = this.phases.get(nm);
      if (!x) { x = { ...mk(), min: Infinity, max: -Infinity }; this.phases.set(nm, x); }
      mergeMk(x, P); x.min = Math.min(x.min, P.min); x.max = Math.max(x.max, P.max);
    }
    addMap(this.statusAll, o.statusAll); addMap(this.errs, o.errs); addMap(this.iter, o.iter); addMap(this.drop, o.drop);
    for (const [k, h] of o.gdur) { let x = this.gdur.get(k); if (!x) { x = new Hist(); this.gdur.set(k, x); } x.merge(h); }
    this.allDur.merge(o.allDur);
    o.hist.forEach((c, i) => { this.hist[i] += c; });
    this.haveIter ||= o.haveIter; this.haveDrop ||= o.haveDrop; this.haveFail ||= o.haveFail;
    for (const k of ['totalReq', 'totalFail', 'totalIter', 'totalDrop', 'pointCount', 'badLines']) this[k] += o[k];
    this.tmin = this.tmin == null ? o.tmin : Math.min(this.tmin, o.tmin);
    this.tmax = this.tmax == null ? o.tmax : Math.max(this.tmax, o.tmax);
  }
}
const replacer = (_k, v) => (v instanceof Map ? { $m: [...v] } : v);
const reviver = (_k, v) => (v && typeof v === 'object' && !Array.isArray(v) ? (v.$m ? new Map(v.$m) : v.$h ? Hist.from(v.$h) : v) : v);
function writePartial(agg, file) {
  const json = JSON.stringify(agg, replacer);
  fs.mkdirSync(path.dirname(path.resolve(file)), { recursive: true });
  fs.writeFileSync(file, isGz(file) ? zlib.gzipSync(json) : json);
}
function loadPartial(file) {
  let buf = fs.readFileSync(file);
  if (buf[0] === 0x1f && buf[1] === 0x8b) buf = zlib.gunzipSync(buf);
  const o = JSON.parse(buf.toString('utf8'), reviver);
  if (o.format !== 'k6-report-partial') throw new UserError(file + ' is not a partial aggregate');
  return Object.assign(new Agg(o.step), o);
}

// ---------- k6 scenarios -> target iteration rate (same rules as your previous report) ----------
function secs(v) {
  if (typeof v === 'number') return Number.isFinite(v) ? v : null;
  const text = String(v ?? '');
  const units = { ms: 0.001, s: 1, m: 60, h: 3600, d: 86400 };
  const ms = [...text.matchAll(/(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)/g)];
  return ms.length && ms.map((m) => m[0]).join('').replace(/\s/g, '') === text.replace(/\s/g, '') ? ms.reduce((s, m) => s + Number(m[1]) * units[m[2]], 0) : null;
}
function stagesFromScenarios(sc, originMs) {
  if (!sc || typeof sc !== 'object' || !Number.isFinite(originMs)) return null;
  const out = [];
  for (const [name, s] of Object.entries(sc)) {
    if (!s || typeof s !== 'object') continue;
    const unit = secs(s.timeUnit || '1s');
    let cur = secs(s.startTime || '0s');
    if (!(unit > 0) || cur == null) continue;
    if (s.executor === 'constant-arrival-rate' && Number.isFinite(+s.rate) && secs(s.duration) > 0) {
      const d = secs(s.duration);
      out.push({ phase: name, startMs: originMs + cur * 1000, endMs: originMs + (cur + d) * 1000, from: s.rate / unit, to: s.rate / unit });
    } else if (s.executor === 'ramping-arrival-rate') {
      let from = (Number(s.startRate) || 0) / unit;
      for (const st of s.stages || []) {
        const d = secs(st.duration);
        if (!(d > 0) || !Number.isFinite(+st.target)) continue;
        out.push({ phase: name, startMs: originMs + cur * 1000, endMs: originMs + (cur + d) * 1000, from, to: st.target / unit });
        cur += d; from = st.target / unit;
      }
    }
  }
  return out.length ? out : null;
}
const stageVal = (stages, ms) => {
  for (const s of stages) if (ms >= s.startMs && ms <= s.endMs) return s.from + (s.to - s.from) * ((ms - s.startMs) / (s.endMs - s.startMs || 1));
  return null;
};

// ---------- single streaming pass over one raw file ----------
const WANTED = new Set(['vus', 'iterations', 'dropped_iterations', 'http_reqs', 'http_req_duration', 'http_req_failed']);
async function* readPoints(file, agg) {
  let src;
  if (file === '-') src = process.stdin;
  else {
    src = fs.createReadStream(file);
    if (isGz(file)) { const gz = zlib.createGunzip(); src.on('error', (e) => gz.destroy(e)); src = src.pipe(gz); }
  }
  const rl = readline.createInterface({ input: src, crlfDelay: Infinity });
  for await (const line of rl) {
    if (line.length < 20 || !line.includes('"type":"Point"')) continue;
    // cheap name check so unused metrics (blocked, connecting, tls, sending, waiting, receiving, data_*, checks) are never parsed
    const k = line.lastIndexOf('"metric":"');
    if (k >= 0) { const e = line.indexOf('"', k + 10); if (!WANTED.has(line.slice(k + 10, e))) continue; }
    try { yield JSON.parse(line); } catch { agg.badLines++; }
  }
}
const binAdd = (hist, v) => { for (let k = EDGES.length - 2; k >= 0; k--) if (v >= EDGES[k]) { hist[k]++; break; } };

async function ingestFile(A, file, rid, meta) {
  if (A.runners.has(rid)) throw new UserError('Duplicate runner id "' + rid + '"; set a distinct WORKER_ID (or --runner-id) for every runner');
  const R = mkRunner(rid, meta);
  A.runners.set(rid, R);
  const stepMs = A.stepMs;
  let seen = 0;
  const sub = (m, k) => { let x = m.get(k); if (!x) { x = mk(); m.set(k, x); } return x; };
  for await (const r of readPoints(file, A)) {
    if (r.type !== 'Point') continue;
    const d = r.data || {};
    const t = Date.parse(d.time);
    if (!Number.isFinite(t)) continue;
    const v = d.value, tags = d.tags || {};
    seen++;
    if (R.tmin === null || t < R.tmin) R.tmin = t;
    if (R.tmax === null || t > R.tmax) R.tmax = t;
    const i = Math.floor(t / stepMs);
    const name = tags.name || tags.url || null;
    const ph = tags.phase || tags.scenario || null;
    let P = null;
    if (ph) {
      P = A.phases.get(ph);
      if (!P) { P = { ...mk(), min: Infinity, max: -Infinity }; A.phases.set(ph, P); }
      if (t < P.min) P.min = t;
      if (t > P.max) P.max = t;
    }
    switch (r.metric) {
      case 'vus': if (Number.isFinite(v)) { const o = R.vus.get(i); if (o === undefined || v > o) R.vus.set(i, v); } break;
      case 'iterations': if (Number.isFinite(v)) { A.haveIter = true; addNum(A.iter, i, v); A.totalIter += v; R.iter += v; } break;
      case 'dropped_iterations': if (Number.isFinite(v)) { A.haveDrop = true; addNum(A.drop, i, v); A.totalDrop += v; R.drop += v; } break;
      case 'http_reqs': {
        if (!name || !Number.isFinite(v)) break;
        const a = A.api(name), b = sub(a.b, i);
        a.n += v; b.n += v; A.totalReq += v; R.n += v;
        let c = R.cnt.get(i); if (!c) { c = [0, 0]; R.cnt.set(i, c); } c[0] += v;
        if (ph) { sub(a.ph, ph).n += v; P.n += v; }
        const st = String(tags.status ?? '0');
        addNum(A.statusAll, st, v); addNum(a.status, st, v);
        break;
      }
      case 'http_req_duration': {
        if (!name || !Number.isFinite(v)) break;
        const a = A.api(name), b = sub(a.b, i);
        a.durs.add(v); b.durs.add(v); A.allDur.add(v); R.durs.add(v); binAdd(A.hist, v);
        let g = A.gdur.get(i); if (!g) { g = new Hist(); A.gdur.set(i, g); } g.add(v);
        if (ph) { sub(a.ph, ph).durs.add(v); P.durs.add(v); }
        break;
      }
      case 'http_req_failed': {
        A.haveFail = true;
        if (!name || !v) break;
        const a = A.api(name), b = sub(a.b, i);
        a.fail += v; b.fail += v; A.totalFail += v; R.fail += v;
        let c = R.cnt.get(i); if (!c) { c = [0, 0]; R.cnt.set(i, c); } c[1] += v;
        if (ph) { sub(a.ph, ph).fail += v; P.fail += v; }
        addNum(A.errs, [name, tags.status ?? '0', tags.error_code ?? '-'].join('\u0000'), v);
        break;
      }
      default: break;
    }
  }
  if (!seen) { A.runners.delete(rid); throw new UserError('No metric points found in ' + (file === '-' ? 'stdin' : file) + '. Expected k6 NDJSON (--out json).'); }
  A.pointCount += seen;
  A.tmin = A.tmin == null ? R.tmin : Math.min(A.tmin, R.tmin);
  A.tmax = A.tmax == null ? R.tmax : Math.max(A.tmax, R.tmax);
  R.stages = stagesFromScenarios(meta && meta.scenarios, R.tmin);
}

// ---------- runner CPU / memory samples (timestamp,cpu_pct,mem_used_mb,mem_total_mb) ----------
function readSystem(file) {
  if (!fs.existsSync(file)) return null;
  const rows = fs.readFileSync(file, 'utf8').split('\n').slice(1).map((l) => l.split(',').slice(1).map(Number)).filter((r) => r.length === 3 && r.every(Number.isFinite) && r[2] > 0);
  if (!rows.length) return null;
  const cpu = rows.map((r) => r[0]), mem = rows.map((r) => (r[1] * 100) / r[2]), sum = (a) => a.reduce((x, y) => x + y, 0), max = (a) => a.reduce((x, y) => Math.max(x, y), 0);
  return { samples: rows.length, cpuAvg: rd(sum(cpu) / rows.length, 1), cpuMax: rd(max(cpu), 1), memAvg: rd(sum(mem) / rows.length, 1), memMax: rd(max(mem), 1), memPeakMb: rd(max(rows.map((r) => r[1])), 0), memTotalMb: rows[0][2] };
}

// ---------- input discovery (files, directories, partials, run summaries) ----------
function walk(dir, out) {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    if (e.name.startsWith('.') || e.name === 'node_modules') continue;
    const f = path.join(dir, e.name);
    if (e.isDirectory()) walk(f, out); else out.push(f);
  }
}
function sniff(file) {
  let text;
  try {
    const fd = fs.openSync(file, 'r');
    let buf;
    try { const b = Buffer.alloc(65536); buf = b.subarray(0, fs.readSync(fd, b, 0, b.length, 0)); } finally { fs.closeSync(fd); }
    if (buf[0] === 0x1f && buf[1] === 0x8b) buf = zlib.gunzipSync(buf, { finishFlush: zlib.constants.Z_SYNC_FLUSH });
    text = buf.toString('utf8', 0, 4096);
  } catch { return 'other'; }
  if (text.includes('"format":"k6-report-partial"')) return 'partial';
  if (/"type"\s*:\s*"(Metric|Point)"/.test(text)) return 'raw';
  if (/"metrics"\s*:/.test(text)) return 'summary';
  return 'other';
}
function classify(list) {
  const raw = [], partial = [], summary = [];
  for (const x of list) {
    if (x === '-') { raw.push('-'); continue; }
    if (!fs.existsSync(x)) throw new UserError('Not found: ' + x);
    const files = [];
    const isDir = fs.statSync(x).isDirectory();
    if (isDir) walk(x, files); else files.push(x);
    const lr = [], lp = [];
    for (const f of files.sort()) {
      if (isDir && !/\.(json|jsonl)(\.gz)?$/i.test(f)) continue;
      const k = sniff(f);
      if (k === 'raw') lr.push(f);
      else if (k === 'partial') lp.push(f);
      else if (k === 'summary') { if (isDir) summary.push(f); else throw new UserError(f + ' is a run summary without time-series points; pass the raw k6 JSON (--out json) as --input'); }
      else if (!isDir) throw new UserError(f + ' is not a k6 raw JSON, partial aggregate or run summary');
    }
    // a directory holding both raw files and the partials made from them: use the raw files, never both
    raw.push(...lr);
    if (!(isDir && lr.length)) partial.push(...lp);
  }
  return { raw, partial, summary };
}
function findSummary(rawFile, rawPerDir, pool) {
  if (rawFile === '-') return null;
  const dir = path.dirname(rawFile);
  const base = path.basename(rawFile).replace(/\.jsonl?(\.gz)?$/i, '').replace(/[-_.]?raw$/i, '');
  const cands = [base + '-summary.json', base + '_summary.json', base + '.summary.json'];
  if (rawPerDir.get(dir) === 1) cands.push('summary.json');
  for (const c of cands) {
    const f = path.join(dir, c);
    if (fs.existsSync(f)) return f;
  }
  return pool.find((f) => path.dirname(f) === dir && cands.includes(path.basename(f))) || null;
}
// Reads the summary your handleSummary writes (createReportSummary format). Missing fields are simply absent.
function summaryMeta(file) {
  const s = readJson(file);
  const str = (v) => (typeof v === 'string' && v && v !== 'Not available' ? v : null);
  return {
    file, runId: str(s.runId), workerId: str(s.workerId), workflow: str(s.workflow), environment: str(s.environment), workloadType: str(s.workloadType),
    timeZone: str(s.timeZone), reporting: s.reporting && typeof s.reporting === 'object' && Object.keys(s.reporting).length ? s.reporting : null,
    sla: s.sla && typeof s.sla === 'object' && Object.keys(s.sla).length ? s.sla : null,
    scenarios: (s.options && s.options.scenarios) || null,
  };
}

// ---------- config and SLA (your formats) ----------
function resolveConfig(metas) {
  if (opt.config) return { cfg: readJson(opt.config), src: '--config' };
  if (env.REPORT_CONFIG_FILE && env.REPORT_CONFIG_JSON) throw new UserError('Set only one of REPORT_CONFIG_FILE and REPORT_CONFIG_JSON');
  if (env.REPORT_CONFIG_FILE) return { cfg: readJson(env.REPORT_CONFIG_FILE), src: 'REPORT_CONFIG_FILE' };
  if (env.REPORT_CONFIG_JSON) return { cfg: JSON.parse(env.REPORT_CONFIG_JSON), src: 'REPORT_CONFIG_JSON' };
  const cap = metas.map((m) => m.reporting).filter(Boolean);
  if (new Set(cap.map((c) => JSON.stringify(c))).size > 1) throw new UserError('Runners captured different report configurations; pass an explicit --config');
  return { cfg: cap[0] || {}, src: cap.length ? 'run summary (reporting)' : 'none' };
}
function normalizeSla(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new UserError('SLA configuration must be an object');
  const src = raw.transactions && typeof raw.transactions === 'object'
    ? Object.fromEntries(Object.entries(raw.transactions).map(([n, r]) => [n, { ...raw.default, ...r }])) : raw;
  const out = {};
  for (const [n, r] of Object.entries(src)) if (r && typeof r === 'object' && !Array.isArray(r)) out[n] = { p90: num(r.p90), minCount: num(r.minCount), errorRate: num(r.errorRate) };
  return out;
}
function resolveSla(metas, cfg) {
  if (opt.sla) return { sla: normalizeSla(readJson(opt.sla)), src: '--sla' };
  if (env.SLA_FILE) return { sla: normalizeSla(readJson(env.SLA_FILE)), src: 'SLA_FILE' };
  if (env.SLA_JSON) return { sla: normalizeSla(JSON.parse(env.SLA_JSON)), src: 'SLA_JSON' };
  const caps = metas.map((m) => m.sla).filter(Boolean);
  if (caps.length) return { sla: normalizeSla(Object.assign({}, ...caps)), src: 'run summary (sla)' };
  if (cfg.sla) return { sla: normalizeSla(cfg.sla), src: 'config.sla' };
  return { sla: {}, src: 'none' };
}

const CSS = `:root{--bg:#f4f6f8;--card:#fff;--tx:#1f2933;--mu:#64748b;--bd:#dde3ea;--grid:#e8edf2;--band:#eef2f6;--acc:#0f766e}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:14px/1.5 system-ui,"Segoe UI",Arial,sans-serif}
main{max-width:1100px;margin:0 auto;padding:14px}header{background:#0b1f3a;color:#fff;padding:18px 14px}header h1{margin:0;font-size:20px}header p{margin:2px 0 0;color:#b8c6d8;font-size:12px}
h2{font-size:15px;margin:0}.muted{color:var(--mu);font-size:12px}.note{color:var(--mu);font-size:12px;margin:0 0 12px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;margin:12px 0}.st{background:var(--card);border:1px solid var(--bd);border-top:3px solid var(--acc);border-radius:8px;padding:8px 10px}
.st span{display:block;font-size:10px;letter-spacing:.5px;text-transform:uppercase;color:var(--mu)}.st b{font-size:18px;word-break:break-word}
details.sec{background:var(--card);border:1px solid var(--bd);border-radius:10px;margin-bottom:12px}details.sec>summary{cursor:pointer;padding:12px;font-weight:600;font-size:15px}details.sec>.body{padding:0 12px 12px}
.tw{overflow-x:auto}.tbl{border-collapse:collapse;width:100%;font-size:12px}.tbl th,.tbl td{padding:6px 8px;border-bottom:1px solid var(--bd);text-align:right;white-space:nowrap}.tbl th:first-child,.tbl th[scope=row]{text-align:left;white-space:normal;word-break:break-all}.tbl thead th{background:var(--band);color:var(--mu);font-size:11px;text-transform:uppercase;letter-spacing:.3px}
.pill{padding:1px 8px;border-radius:10px;font-weight:600;font-size:11px}.pill.pass{background:#d5f0e6;color:#0b6b4b}.pill.fail{background:#fbdcc6;color:#9a3b00}.pill.na{background:var(--band);color:var(--mu)}
.hd{display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between}.q{color:var(--mu);font-size:12px;margin:2px 0 8px}.ctl{display:flex;gap:10px;align-items:center;font-size:12px;flex-wrap:wrap}
select,button{font:inherit;font-size:12px;color:var(--tx);background:var(--card);border:1px solid var(--bd);border-radius:6px;padding:3px 8px}button{cursor:pointer}button:focus-visible,.ch:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.ch{position:relative;width:100%;touch-action:pan-y}svg{display:block}.t{fill:var(--mu);font:11px system-ui,Arial,sans-serif}.g{stroke:var(--grid)}.b1{fill:var(--band)}.xh{stroke:var(--mu)}.sel{fill:rgba(15,118,110,.18);stroke:var(--acc)}.ov{fill:transparent;cursor:crosshair}
.tip{position:absolute;top:6px;pointer-events:none;background:var(--card);border:1px solid var(--bd);border-radius:6px;padding:6px 8px;font-size:11px;box-shadow:0 2px 8px rgba(0,0,0,.18);transform:translateX(12px);white-space:nowrap;display:none;z-index:2}.tip.r{transform:translateX(calc(-100% - 12px))}.tip i{display:inline-block;width:10px;height:3px;margin-right:5px;vertical-align:middle}
.lgd{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}.lgd button{display:flex;align-items:center;gap:5px;padding:2px 8px}.lgd .off{opacity:.4;text-decoration:line-through}.lgd .act{font-weight:600}.seg{display:flex}.seg button{border-radius:0;margin-left:-1px}.seg button:first-child{border-radius:6px 0 0 6px;margin:0}.seg button:last-child{border-radius:0 6px 6px 0}.seg .on{background:var(--acc);color:#fff;border-color:var(--acc)}
.sl{font-size:11px;font-weight:600;color:var(--mu);margin:6px 0 0}.warn{background:rgba(213,94,0,.12);border-left:3px solid #D55E00;padding:6px 10px;border-radius:4px;font-size:12px;margin-bottom:8px}
.bars{display:flex;align-items:flex-end;gap:6px;height:150px;border-bottom:1px solid var(--bd);padding-top:8px}.bars div{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;height:100%;font-size:10px;color:var(--mu)}.bars u{display:block;width:100%;background:#009E73;border-radius:3px 3px 0 0;min-height:1px}.lab{display:flex;gap:6px}.lab div{flex:1;text-align:center;font-size:10px;color:var(--mu)}
@media print{body{background:#fff}.ctl,.lgd button.act,#rz,.tip{display:none!important}details.sec{break-inside:avoid}.lgd .off{opacity:1;text-decoration:none}}`;


const CLIENT = String.raw`
(function(){
var D=JSON.parse(document.getElementById('data').textContent);
function cv(a){return a?a.map(function(v){return v==null?NaN:v}):null}
['vus','p95all','failPctAll','tot','ftot','iter','target','drop'].forEach(function(k){D[k]=cv(D[k])});
D.tps=D.tps.map(cv);D.failPct=D.failPct.map(cv);if(D.tpsRunner)D.tpsRunner=D.tpsRunner.map(cv);
Object.keys(D.lat).forEach(function(m){D.lat[m]=D.lat[m].map(cv)});
var T=D.t,n=T.length,step=D.step,X0=T[0],X1=n>1?T[n-1]:X0+step;
var X=[X0,X1];
function $(s){return document.querySelector(s)}
var E=function(s){return String(s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})};
var PAL=['#0072B2','#E69F00','#009E73','#D55E00','#CC79A7','#56B4E9','#8c564b','#332288','#117733','#AA4499'];
function colr(k){return k<PAL.length?PAL[k]:'hsl('+Math.round((k*137.508)%360)+',62%,44%)'}
var INK='currentColor';
function fm(t){t=Math.round(t);var h=Math.floor(t/3600),m=Math.floor(t%3600/60),s=t%60,p=function(v){return String(v).padStart(2,'0')};return h?h+':'+p(m)+':'+p(s):p(m)+':'+p(s)}
function f2(v){return v==null||!isFinite(v)?'n/a':String(+v.toFixed(v<10?2:1))}
function nice(x){var p=Math.pow(10,Math.floor(Math.log10(x||1))),f=x/p;return(f<=1?1:f<=2?2:f<=5?5:10)*p}
function phaseAt(t){for(var i=0;i<D.phases.length;i++){if(t>=D.phases[i][0]&&t<=D.phases[i][1])return D.phases[i][2]}return ''}
function dec(a,lo,hi,cap){var cnt=hi-lo+1,ids=[],i;if(cnt<=cap){for(i=lo;i<=hi;i++)ids.push(i);return ids}
 var g=Math.ceil(cnt/(cap/2));for(var s=lo;s<=hi;s+=g){var e=Math.min(hi,s+g-1),mn=-1,mx=-1;for(i=s;i<=e;i++){if(!isFinite(a[i]))continue;if(mn<0||a[i]<a[mn])mn=i;if(mx<0||a[i]>a[mx])mx=i}
  if(mn<0){ids.push(s)}else if(mn===mx){ids.push(mn)}else{ids.push(Math.min(mn,mx));ids.push(Math.max(mn,mx))}}
 return ids}
var charts=[];
function reg(id,title,h,get,o){o=Object.assign({id:id,title:title,h:h,get:get,host:$('#c'+id),lg:$('#l'+id),hid:new Set(),log:false,stack:false,ci:null},o||{});
 if(!o.host)return o;charts.push(o);o.host.tabIndex=0;
 if(o.lg){o.lg.onclick=function(e){var b=e.target.closest('button');if(!b)return;var a=b.dataset.act;
   if(a==='all')o.hid.clear();else if(a==='none')o.names.forEach(function(x){o.hid.add(x)});else{var nm=b.dataset.n;o.hid.has(nm)?o.hid.delete(nm):o.hid.add(nm)}draw(o)};
  o.lg.ondblclick=function(e){var b=e.target.closest('button[data-n]');if(!b)return;o.names.forEach(function(x){x===b.dataset.n?o.hid.delete(x):o.hid.add(x)});draw(o)}}
 o.host.onkeydown=function(e){var c=o.ci==null?Math.round((X[0]-X0)/step):o.ci;
  if(e.key==='ArrowRight')c=Math.min(n-1,c+1);else if(e.key==='ArrowLeft')c=Math.max(0,c-1);else if(e.key==='Home'||e.key==='Escape'){X=[X0,X1];all();return}else return;
  e.preventDefault();hov(c,o)};
 return o}
function draw(o){
 var h=o.host,W=h.clientWidth||600,H=o.h,L=50,R=12,Tp=8,B=26,ph=H-Tp-B,g=o.get();
 if(!g||!g.series||!g.series.length){h.innerHTML='<p class="muted">Not available</p>';if(o.lg)o.lg.innerHTML='';o.lk=null;o.px=null;return}
 var S=g.series,rf=g.refs||[],vis=S.filter(function(x){return !o.hid.has(x.n)}),refs=rf.filter(function(r){return !r.n||!o.hid.has(r.n)}),ser=vis;
 var lo=Math.max(0,Math.floor((X[0]-X0)/step)),hi=Math.min(n-1,Math.ceil((X[1]-X0)/step));
 if(o.stack){var acc=T.map(function(){return 0});ser=vis.map(function(x){if(x.tot)return x;var base=acc.slice();x.v.forEach(function(y,i){acc[i]+=isFinite(y)?y:0});return Object.assign({},x,{base:base,top:acc.slice()})})}
 var pv=function(x){return x.top||x.v},ym=0,mp=Infinity,i;
 ser.forEach(function(x){var a=pv(x);for(i=lo;i<=hi;i++){var y=a[i];if(isFinite(y)){ym=Math.max(ym,y);if(y>0)mp=Math.min(mp,y)}}});
 refs.forEach(function(r){ym=Math.max(ym,r.v);mp=Math.min(mp,r.v)});if(!ym)ym=1;
 var ticks=[],py;
 if(o.log){var l0=Math.pow(10,Math.floor(Math.log10(isFinite(mp)?mp:1))),l1=Math.pow(10,Math.ceil(Math.log10(ym*1.01)));if(l1<=l0)l1=l0*10;for(var v=l0;v<=l1*1.0001;v*=10)ticks.push(v);
  py=function(v){return Tp+ph*(1-(Math.log10(Math.max(v,l0))-Math.log10(l0))/(Math.log10(l1)-Math.log10(l0)))}}
 else{var st=nice(ym/4),top=Math.ceil(ym*1.05/st)*st;for(var w=0;w<=top+1e-9;w+=st)ticks.push(w);py=function(v){return Tp+ph*(1-v/top)}}
 var span=X[1]-X[0],px=function(t){return L+(t-X[0])/span*(W-L-R)};o.px=px;
 var sum=S.map(function(x){return x.n}).join(', ');
 var s='<svg width="'+W+'" height="'+H+'" role="img" aria-label="'+E(o.title+'. Series: '+sum+'. Use arrow keys to move the crosshair, Home to reset zoom.')+'"><defs><clipPath id="k'+o.id+'"><rect x="'+L+'" y="'+Tp+'" width="'+(W-L-R)+'" height="'+ph+'"/></clipPath></defs>';
 D.phases.forEach(function(p,k){var a=px(Math.max(p[0],X[0])),b=px(Math.min(p[1],X[1]));if(b>a){if(k%2===0)s+='<rect class="b1" x="'+a+'" y="'+Tp+'" width="'+(b-a)+'" height="'+ph+'"/>';if(b-a>48)s+='<text class="t" x="'+(a+4)+'" y="'+(Tp+11)+'" opacity=".85">'+E(p[2])+'</text>'}});
 ticks.forEach(function(v){var y=py(v);s+='<line class="g" x1="'+L+'" x2="'+(W-R)+'" y1="'+y+'" y2="'+y+'"/><text class="t" x="'+(L-6)+'" y="'+(y+4)+'" text-anchor="end">'+(v>=1000?+(v/1000).toFixed(2)+'k':f2(v))+'</text>'});
 var xs=[1,2,5,10,15,30,60,120,300,600,900,1800,3600,7200,14400].filter(function(q){return span/q<=8})[0]||14400;
 for(var t=Math.ceil(X[0]/xs)*xs;t<=X[1];t+=xs){s+='<line class="g" x1="'+px(t)+'" x2="'+px(t)+'" y1="'+(H-B)+'" y2="'+(H-B+4)+'"/><text class="t" x="'+px(t)+'" y="'+(H-8)+'" text-anchor="middle">'+fm(t)+'</text>'}
 s+='<g clip-path="url(#k'+o.id+')">';
 var cap=Math.max(50,Math.floor((W-L-R)*1.2));
 var path=function(a){var ids=dec(a,lo,hi,cap),d='',pen=0;for(var q=0;q<ids.length;q++){var j=ids[q],y=a[j];if(!isFinite(y)||(o.log&&y<=0)){pen=0;continue}d+=(pen?'L':'M')+px(T[j]).toFixed(1)+' '+py(y).toFixed(1);pen=1}return d};
 ser.forEach(function(x){if(x.base){var d='',j;for(j=0;j<n;j++)d+=(j?'L':'M')+px(T[j]).toFixed(1)+' '+py(x.top[j]).toFixed(1);for(j=n-1;j>=0;j--)d+='L'+px(T[j]).toFixed(1)+' '+py(x.base[j]).toFixed(1);s+='<path d="'+d+'Z" style="fill:'+x.c+'" opacity=".18"/>'}});
 refs.forEach(function(r){var y=py(r.v);s+='<line x1="'+L+'" x2="'+(W-R)+'" y1="'+y+'" y2="'+y+'" style="stroke:'+r.c+'" stroke-width="1" opacity=".6"/>'+(r.l?'<text class="t" x="'+(W-R-2)+'" y="'+(y-3)+'" text-anchor="end">'+E(r.l)+'</text>':'')});
 var pts=hi-lo<=80;
 ser.forEach(function(x){var a=pv(x);s+='<path d="'+path(a)+'" fill="none" style="stroke:'+x.c+'" stroke-width="'+(x.tot?3:2.4)+'" stroke-linejoin="round" stroke-linecap="round"/>';
  if(pts)for(i=lo;i<=hi;i++){var y=a[i];if(isFinite(y)&&!(o.log&&y<=0))s+='<circle cx="'+px(T[i]).toFixed(1)+'" cy="'+py(y).toFixed(1)+'" r="2.6" style="fill:'+x.c+'"/>'}});
 s+='</g><line class="xh" y1="'+Tp+'" y2="'+(H-B)+'" style="display:none"/><rect class="sel" y="'+Tp+'" height="'+ph+'" style="display:none"/><rect class="ov" x="'+L+'" y="'+Tp+'" width="'+(W-L-R)+'" height="'+ph+'"/></svg><div class="tip" role="status"></div>';
 h.innerHTML=s;
 o.tip=function(j){return '<b>'+fm(T[j])+'</b> · '+E(phaseAt(T[j])||'')+vis.map(function(x){return '<br><i style="background:'+x.c+'"></i>'+E(x.n)+': <b>'+f2(x.v[j])+(o.u||'')+'</b>'}).join('')};
 o.names=S.map(function(x){return x.n});
 if(o.lg&&S.length>1){var key=o.names.join('|');if(o.lk!==key){o.lk=key;
   o.lg.innerHTML=(S.length>3?'<button type="button" data-act="all" class="act">All</button><button type="button" data-act="none" class="act">None</button>':'')+S.map(function(x){return '<button type="button" data-n="'+E(x.n)+'"><svg width="26" height="8" aria-hidden="true"><line x1="0" x2="26" y1="4" y2="4" style="stroke:'+x.c+'" stroke-width="3"/></svg>'+E(x.n)+'</button>'}).join('')}
  o.lg.querySelectorAll('button[data-n]').forEach(function(b){var off=o.hid.has(b.dataset.n);b.classList.toggle('off',off);b.setAttribute('aria-pressed',String(!off))})}
 var ov=h.querySelector('.ov'),sel=h.querySelector('.sel'),dx=null;
 var rx=function(e){return e.clientX-h.getBoundingClientRect().left},tt=function(x){return X[0]+(x-L)/(W-L-R)*span};
 var idx=function(x){return Math.max(0,Math.min(n-1,Math.round((tt(x)-X0)/step)))};
 ov.onpointerdown=function(e){dx=rx(e);ov.setPointerCapture(e.pointerId)};
 ov.onpointermove=function(e){var x=rx(e);hov(idx(x),o);if(dx!=null&&Math.abs(x-dx)>4){sel.setAttribute('x',Math.min(x,dx));sel.setAttribute('width',Math.abs(x-dx));sel.style.display=''}};
 ov.onpointerup=function(e){if(dx==null)return;var x=rx(e);if(Math.abs(x-dx)>6){var a=tt(Math.min(x,dx)),b=tt(Math.max(x,dx));a=Math.max(X0,a);b=Math.min(X1,b);if(b-a<step*2)b=Math.min(X1,a+step*2);if(b>a){X=[a,b];all()}}dx=null;sel.style.display='none'};
 ov.onpointerleave=function(){if(dx==null)hov(null)};ov.ondblclick=function(){X=[X0,X1];all()};
}
function hov(i,src){charts.forEach(function(o){var l=o.host.querySelector('.xh'),tp=o.host.querySelector('.tip');if(!l)return;
 if(i==null){l.style.display='none';tp.style.display='none';return}
 o.ci=i;var x=o.px(T[i]),inr=T[i]>=X[0]&&T[i]<=X[1];l.setAttribute('x1',x);l.setAttribute('x2',x);l.style.display=inr?'':'none';
 if(o===src&&inr){tp.innerHTML=o.tip(i);tp.style.display='block';tp.style.left=x+'px';tp.classList.toggle('r',x>o.host.clientWidth*.55)}else tp.style.display='none'})}
function all(){charts.forEach(draw);var full=X[0]===X0&&X[1]===X1;$('#zl').textContent=full?'Showing full run':'Zoomed: '+fm(X[0])+' – '+fm(X[1]);$('#rz').style.visibility=full?'hidden':'visible'}

var hasPass=true;
reg(0,'Transactions per second',260,function(){if(!D.names.length)return null;
 if($('#tv').value==='runner'&&D.runners.length)return{series:[{n:'Total',v:D.tot,c:INK,tot:1}].concat(D.runners.map(function(r,k){return{n:r,v:D.tpsRunner[k],c:colr(k)}}))};
 if($('#tv').value==='pf')return{series:[{n:'Total',v:D.tot,c:INK,tot:1},{n:'Passed',v:D.tot.map(function(v,i){return v-D.ftot[i]}),c:'#009E73'},{n:'Failed',v:D.ftot,c:'#D55E00'}]};
 return{series:[{n:'Total',v:D.tot,c:INK,tot:1}].concat(D.names.map(function(a,k){return{n:a,v:D.tps[k],c:colr(k)}}))}},{u:'/s'});
reg(1,'Active virtual users',90,function(){return D.vus.some(isFinite)?{series:[{n:'VUs',v:D.vus,c:'#0072B2'}]}:null});
reg(2,'P95 response time',90,function(){return D.p95all.some(isFinite)?{series:[{n:'P95 ms',v:D.p95all,c:'#CC79A7'}]}:null},{u:' ms'});
reg(3,'HTTP failure percent',90,function(){return !D.haveFail?null:{series:[{n:'Failure %',v:D.failPctAll,c:'#D55E00'}]}},{u:'%'});
var LM='p90';
reg(4,'Response time per API',270,function(){if(!D.names.length)return null;var m=LM;
 return{series:D.names.map(function(a,k){return{n:a,v:D.lat[m][k],c:colr(k)}}),
  refs:m==='p90'&&$('#sl').checked?D.names.map(function(a,k){return D.sla[k]==null?null:{n:a,c:colr(k),v:D.sla[k],l:'SLA '+D.sla[k]+' ms'}}).filter(Boolean):[]}},{u:' ms'});
reg(5,'HTTP failure percent per API',220,function(){if(!D.haveFail||!D.names.length)return null;var L=D.errLim,vals=L.filter(function(x){return x!=null}),refs=[];
 if(vals.length){var same=vals.length===L.length&&vals.every(function(x){return x===vals[0]});
  refs=same?[{c:'#888',v:vals[0],l:'Error limit '+vals[0]+'%'}]:D.names.map(function(a,k){return L[k]==null?null:{n:a,c:colr(k),v:L[k],l:'limit '+L[k]+'%'}}).filter(Boolean)}
 return{series:D.names.map(function(a,k){return{n:a,v:D.failPct[k],c:colr(k)}}),refs:refs}},{u:'%'});
reg(6,'Target vs achieved iterations per second',240,function(){var s=[];
 if(D.target)s.push({n:'Target /s',v:D.target,c:INK});if(D.iter)s.push({n:'Achieved /s',v:D.iter,c:'#009E73'});
 if(D.drop)s.push({n:D.dropDerived?'Shortfall /s (target − achieved)':'Not started /s',v:D.drop,c:'#D55E00'});return s.length?{series:s}:null},{u:'/s'});

if($('#tv'))$('#tv').onchange=function(){draw(charts[0])};
if($('#st'))$('#st').onchange=function(e){charts[0].stack=e.target.checked;draw(charts[0])};
if($('#lm'))$('#lm').onclick=function(e){var b=e.target.closest('button');if(!b)return;LM=b.dataset.m;Array.prototype.forEach.call($('#lm').children,function(x){x.classList.toggle('on',x===b);x.setAttribute('aria-pressed',String(x===b))});draw(charts.filter(function(c){return c.id===4})[0])};
if($('#lg'))$('#lg').onchange=function(e){charts.filter(function(c){return c.id===4})[0].log=e.target.checked;draw(charts.filter(function(c){return c.id===4})[0])};
if($('#sl'))$('#sl').onchange=function(){draw(charts.filter(function(c){return c.id===4})[0])};
$('#rz').onclick=function(){X=[X0,X1];all()};
var rt;addEventListener('resize',function(){cancelAnimationFrame(rt);rt=requestAnimationFrame(all)});
addEventListener('beforeprint',function(){charts.forEach(function(o){o.hid.clear()});X=[X0,X1];document.querySelectorAll('details').forEach(function(d){d.open=true});all()});
all();
})();
`;


const XLSX_CLIENT = String.raw`
(function(){
var btn=document.getElementById('xl');if(!btn)return;
var X=JSON.parse(document.getElementById('xld').textContent),te=new TextEncoder();
var CRC=[];for(var n=0;n<256;n++){var c=n;for(var k=0;k<8;k++)c=c&1?0xEDB88320^(c>>>1):c>>>1;CRC[n]=c>>>0}
function crc(b){var c=0xFFFFFFFF;for(var i=0;i<b.length;i++)c=CRC[(c^b[i])&255]^(c>>>8);return (c^0xFFFFFFFF)>>>0}
function zip(files){var parts=[],dir=[],off=0;
 function u(a){var o=[];a.forEach(function(p){for(var i=0;i<p[0];i++)o.push((p[1]>>>(8*i))&255)});return new Uint8Array(o)}
 files.forEach(function(f){var nm=te.encode(f[0]),d=te.encode(f[1]),cr=crc(d);
  var h=u([[4,0x04034b50],[2,20],[2,0x800],[2,0],[2,0],[2,33],[4,cr],[4,d.length],[4,d.length],[2,nm.length],[2,0]]);
  parts.push(h,nm,d);
  dir.push(u([[4,0x02014b50],[2,20],[2,20],[2,0x800],[2,0],[2,0],[2,33],[4,cr],[4,d.length],[4,d.length],[2,nm.length],[2,0],[2,0],[2,0],[2,0],[4,0],[4,off]]),nm);
  off+=h.length+nm.length+d.length});
 var size=dir.reduce(function(s,a){return s+a.length},0);
 return new Blob(parts.concat(dir,[u([[4,0x06054b50],[2,0],[2,0],[2,files.length],[2,files.length],[4,size],[4,off],[2,0]])]),{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'})}
function esc(s){return String(s).replace(/[\x00-\x08\x0B\x0C\x0E-\x1F]/g,'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;')}
function col(i){return String.fromCharCode(65+i)}
function cell(v,r,i,style){var left=style==='L',ref=col(i)+r,s=left?0:style;
 if(v&&typeof v==='object'){if('i' in v){s=s||4;v=v.i}else if('p' in v){s=s||6;v=v.p}else{s=v.s==='PASS'?7:v.s==='FAIL'?8:0;v=v.s}}
 else if(typeof v==='number'&&!s)s=Number.isInteger(v)?9:5;
 if(left)s={4:10,5:11,6:12,9:13}[s]||s;
 if(typeof v==='number')return '<c r="'+ref+'" s="'+(s||0)+'"><v>'+v+'</v></c>';
 return '<c r="'+ref+'" s="'+(s||0)+'" t="inlineStr"><is><t xml:space="preserve">'+esc(v==null?'':v)+'</t></is></c>'}
function sheet(app,ramp){var rows=[],r=0;
 function add(vals,styles){r++;rows.push('<row r="'+r+'">'+vals.map(function(v,i){return cell(v,r,i,typeof styles==='function'?styles(i):styles)}).join('')+'</row>')}
 function band(t){var a=[t];while(a.length<14)a.push('');add(a,1)}
 band('Performance Test Summary'+(X.partial?' (PARTIAL: '+X.partial+')':''));
 X.summary.forEach(function(row,k){var v=row.slice();if(k===0)v[3]=app||'N/A';add(v,function(i){return i%2===0?2:'L'})});
 X.tables.forEach(function(t){if(t.ramp&&!ramp)return;r++;band(t.title);add(t.head,3);
  if(!t.rows.length)add(['None'],0);else t.rows.forEach(function(x){add(x)})});
 var w=[28,30,28,30,22,18,12,16,11,11,11,11,13,9];
 return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetPr><pageSetUpPr fitToPage="1"/></sheetPr><cols>'+w.map(function(x,i){return '<col min="'+(i+1)+'" max="'+(i+1)+'" width="'+x+'" customWidth="1"/>'}).join('')+'</cols><sheetData>'+rows.join('')+'</sheetData><pageMargins left="0.3" right="0.3" top="0.5" bottom="0.5" header="0.2" footer="0.2"/><pageSetup orientation="landscape" fitToWidth="1" fitToHeight="0"/></worksheet>'}
function styles(){var f=function(b,c){return '<font>'+(b?'<b/>':'')+'<sz val="10"/><color rgb="'+c+'"/><name val="Arial"/></font>'};
 var fl=function(c){return '<fill><patternFill patternType="solid"><fgColor rgb="'+c+'"/><bgColor indexed="64"/></patternFill></fill>'};
 var x=function(num,font,fill,left){return '<xf numFmtId="'+num+'" fontId="'+font+'" fillId="'+fill+'" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyAlignment="1"><alignment horizontal="'+(num&&!left?'right':'left')+'" vertical="center"/></xf>'};
 return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><fonts count="3">'+f(0,'FF000000')+f(1,'FFFFFFFF')+f(1,'FF000000')+'</fonts><fills count="7"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'+fl('FF0B1F3A')+fl('FFEEF2F6')+fl('FFD9E2EC')+fl('FFD5F0E6')+fl('FFFBDCC6')+'</fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs><cellXfs count="14">'+x(0,0,0)+x(0,1,2)+x(0,2,3)+x(0,2,4)+x(3,0,0)+x(4,0,0)+x(10,0,0)+x(0,2,5)+x(0,2,6)+x(1,0,0)+x(3,0,0,1)+x(4,0,0,1)+x(10,0,0,1)+x(1,0,0,1)+'</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'}
btn.onclick=function(){var app=document.getElementById('app').value.trim(),P='application/vnd.openxmlformats-officedocument.spreadsheetml.',H='<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',R='http://schemas.openxmlformats.org/officeDocument/2006/relationships';
 var files=[['[Content_Types].xml',H+'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="'+P+'sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="'+P+'worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="'+P+'styles+xml"/></Types>'],
  ['_rels/.rels',H+'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="'+R+'/officeDocument" Target="xl/workbook.xml"/></Relationships>'],
  ['xl/workbook.xml',H+'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="'+R+'"><sheets><sheet name="Test Report" sheetId="1" r:id="rId1"/></sheets></workbook>'],
  ['xl/_rels/workbook.xml.rels',H+'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="'+R+'/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="'+R+'/styles" Target="styles.xml"/></Relationships>'],
  ['xl/styles.xml',styles()],['xl/worksheets/sheet1.xml',sheet(app,document.getElementById('ramp').checked)]];
 var a=document.createElement('a');a.href=URL.createObjectURL(zip(files));
 a.download=((app?app+' ':'')+X.test+' '+X.runId).replace(/[^\w .-]+/g,'_')+'.xlsx';document.body.appendChild(a);a.click();a.remove();setTimeout(function(){URL.revokeObjectURL(a.href)},1000)};
})();
`;

// ---------- report ----------
function render(A, C) {
  const { cfg, sla: slaMap, tz } = C;
  const notes = [...C.notes];
  const step = A.step, stepMs = A.stepMs;
  const runners = [...A.runners.values()].sort((a, b) => String(a.id).localeCompare(String(b.id), undefined, { numeric: true }));
  const nR = runners.length;
  const { apis, phases, statusAll, errs, iter, drop, gdur, allDur, haveFail, haveIter, haveDrop, totalReq, totalFail, totalIter, totalDrop, tmin, tmax } = A;
  const hist = EDGES.slice(0, -1).map((lo, k) => ({ lo, hi: EDGES[k + 1], n: A.hist[k] || 0 }));
  const duration = (tmax - tmin) / 1000;
  const title = opt.title || cfg.title || 'k6 detailed performance report';
  const charts = !opt['no-charts'];

  // time axis: buckets are wall-clock aligned, so runners on different machines line up
  const minId = Math.floor(tmin / stepMs), maxId = Math.floor(tmax / stepMs);
  const NB = maxId - minId + 1;
  if (NB > 50000) throw new UserError(NB + ' buckets is too many; use --bucket ' + Math.ceil(duration / 5000));
  if (NB > 20000) notes.push(NB + ' time buckets; consider --bucket ' + Math.ceil(duration / 5000) + ' for a lighter report.');
  const originMs = minId * stepMs;
  const rel = (ms) => (ms - originMs) / 1000;
  const T = Array.from({ length: NB }, (_, i) => i * step);
  const span = T.map((_, i) => { const s = (minId + i) * stepMs, e = s + stepMs; return Math.max(1, Math.min(step, (Math.min(e, tmax) - Math.max(s, tmin)) / 1000)); });
  const midMs = (i) => { const s = (minId + i) * stepMs; return (Math.max(s, tmin) + Math.min(s + stepMs, tmax)) / 2; };
  const perBucket = (f) => T.map((_, i) => f(i));

  const names = [...apis.keys()].sort();
  const tn = cfg.transactionNames && typeof cfg.transactionNames === 'object' ? cfg.transactionNames : {};
  let dn = names.map((n) => (typeof tn[n] === 'string' && tn[n].trim() ? tn[n].trim() : n));
  if (new Set(dn).size !== dn.length) dn = names.slice();
  const disp = Object.fromEntries(names.map((n, k) => [n, dn[k]]));
  const apiB = (nm, i) => apis.get(nm).b.get(minId + i);

  const phaseList = [...phases.entries()].filter(([, P]) => Number.isFinite(P.min)).sort((a, b) => a[1].min - b[1].min);
  const phaseBands = phaseList.map(([nm, P], k) => {
    const nxt = phaseList[k + 1];
    const end = nxt && nxt[1].min > P.max ? nxt[1].min : P.max + 1;
    return [rd(rel(P.min), 1), rd(rel(end), 1), nm];
  });

  // SLA rules (your SLA file: p90 ms, minCount, errorRate as a fraction)
  const rules = (nm) => slaMap[nm] || slaMap[disp[nm]] || null;
  const slaP90 = (nm) => { const r = rules(nm); return r && r.p90 != null ? r.p90 : null; };
  const errLimit = (nm) => { const r = rules(nm); if (r && r.errorRate != null) return rd(r.errorRate * 100, 4); return num(cfg.errorLimitPct); };
  const isRamp = (ph) => ph === 'warmup' || /^ramp/i.test(ph || '');
  const status = (nm, st, n, failPct, skip) => {
    if (skip || !st || !st.n) return 'N/A';
    const r = rules(nm), res = [];
    if (r && r.p90 != null) res.push(st.p90 <= r.p90);
    if (r && r.minCount != null) res.push(n >= r.minCount);
    const lim = errLimit(nm);
    if (lim != null && haveFail && failPct != null) res.push(failPct <= lim);
    return res.length ? (res.every(Boolean) ? 'PASS' : 'FAIL') : 'N/A';
  };

  // per bucket series
  const tpsApi = names.map((nm) => perBucket((i) => ((apiB(nm, i)?.n) || 0) / span[i]));
  const failPctApi = names.map((nm) => perBucket((i) => { const b = apiB(nm, i); return b && b.n ? rd((b.fail * 100) / b.n, 3) : null; }));
  const lat = {};
  const latStat = names.map((nm) => perBucket((i) => stats(apiB(nm, i)?.durs)));
  for (const m of ['avg', 'p90', 'p95', 'p99', 'max']) lat[m] = latStat.map((row) => row.map((s) => (s ? rd(s[m], 2) : null)));
  const tot = perBucket((i) => names.reduce((s, nm) => s + ((apiB(nm, i)?.n) || 0), 0) / span[i]);
  const ftot = perBucket((i) => names.reduce((s, nm) => s + ((apiB(nm, i)?.fail) || 0), 0) / span[i]);
  const p95all = perBucket((i) => { const g = gdur.get(minId + i); return g ? rd(g.q(95), 2) : null; });
  const failPctAll = perBucket((i) => (tot[i] ? rd((ftot[i] * 100) / tot[i], 3) : null));
  const vus = perBucket((i) => { let s = 0, any = false; for (const R of runners) { const v = R.vus.get(minId + i); if (v !== undefined) { s += v; any = true; } } return any ? s : null; });
  const peakVus = vus.some((x) => x != null) ? Math.max(...vus.filter((x) => x != null)) : null;
  const tpsRunner = nR > 1 ? runners.map((R) => perBucket((i) => ((R.cnt.get(minId + i)?.[0]) || 0) / span[i])) : null;
  const iterRate = haveIter ? perBucket((i) => rd((iter.get(minId + i) || 0) / span[i], 3)) : null;

  // target iteration rate: config (per runner unless targetScope is "total") or the scenarios captured in the run summaries
  const targetCfg = cfg.targetIterationsPerSec && typeof cfg.targetIterationsPerSec === 'object' ? cfg.targetIterationsPerSec : null;
  let targetRate = null, targetSrc = null;
  if (targetCfg) {
    const mul = cfg.targetScope === 'total' ? 1 : nR;
    targetRate = perBucket((i) => {
      const ms = midMs(i), band = phaseList.find(([, P]) => ms >= P.min && ms <= P.max);
      const spec = band && targetCfg[band[0]];
      let v = null;
      if (typeof spec === 'number') v = spec;
      else if (spec && Number.isFinite(spec.from) && Number.isFinite(spec.to)) { const P = band[1], sp = P.max - P.min || 1; v = spec.from + (spec.to - spec.from) * Math.min(1, Math.max(0, (ms - P.min) / sp)); }
      return v == null ? null : rd(v * mul, 3);
    });
    targetSrc = 'config.targetIterationsPerSec (' + (cfg.targetScope === 'total' ? 'total' : 'per runner x ' + nR) + ')';
  }
  const peer = runners.find((R) => R.stages);
  if (!targetCfg && peer) for (const R of runners) if (!R.stages) {
    R.stages = stagesFromScenarios(peer.meta.scenarios, R.tmin);
    notes.push(R.id + ' wrote no run summary; its target rate was taken from ' + peer.id + '.');
  }
  if (!targetCfg && runners.every((R) => R.stages)) {
    targetRate = perBucket((i) => { let s = 0, any = false; for (const R of runners) { const v = stageVal(R.stages, midMs(i)); if (v != null) { s += v; any = true; } } return any ? rd(s, 3) : null; });
    targetSrc = 'k6 scenarios from run summaries (summed over ' + nR + ' runner' + (nR > 1 ? 's' : '') + ')';
  } else if (!targetCfg) notes.push('Target iteration rate not available: ' + runners.filter((R) => !R.stages).map((R) => R.id).join(', ') + ' have no scenario options (keep the run summary next to the raw file, or set targetIterationsPerSec in the report config).');
  if (targetSrc) notes.push('Target rate source: ' + targetSrc + '.');
  let dropRate = null, dropDerived = false;
  if (haveDrop) dropRate = perBucket((i) => rd((drop.get(minId + i) || 0) / span[i], 3));
  else if (iterRate && targetRate) { dropDerived = true; dropRate = perBucket((i) => (targetRate[i] == null ? null : rd(Math.max(0, targetRate[i] - iterRate[i]), 3))); }

  let dropNote = null;
  if (haveDrop && totalDrop > 0) dropNote = totalDrop + ' planned iterations were not started' + (haveIter ? ' of ' + (totalIter + totalDrop) + ' planned' : '') + '.';
  if (iterRate && targetRate) {
    let best = null, bestLen = -1;
    for (const [nm, P] of phaseList) {
      const idx = T.map((_, i) => i).filter((i) => { const ms = midMs(i); return ms >= P.min && ms <= P.max && targetRate[i] != null; });
      if (!idx.length) continue;
      const tg = idx.reduce((s, i) => s + targetRate[i], 0) / idx.length;
      if (tg > 0 && P.max - P.min > bestLen) { bestLen = P.max - P.min; best = { nm, idx }; }
    }
    if (best) {
      const avg = (a) => best.idx.reduce((s, i) => s + (a[i] || 0), 0) / best.idx.length;
      const tg = avg(targetRate), ac = avg(iterRate), dp = Math.max(0, tg - ac);
      dropNote = 'During ' + best.nm + ' the target was ' + show(tg) + ' iterations/s but about ' + show(ac) + '/s were achieved' +
        (dp > 0.005 * tg ? ', so about ' + show(dp) + '/s (' + show((dp * 100) / tg, 0) + '%) short of target' : ', so the target was met') + '.' +
        (haveDrop && totalDrop > 0 ? ' k6 did not start ' + totalDrop + ' planned iterations (dropped_iterations).' : '');
    }
  }

  // ----- tables -----
  const wrapTbl = (h) => '<div class="tw"><table class="tbl">' + h + '</table></div>';
  const fmtDur = (s) => { s = Math.round(s); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60; return (h ? h + ' h ' : '') + (m || h ? m + ' min ' : '') + x + ' sec'; };
  const fmtTime = (ms) => { try { return new Date(ms).toLocaleString('en-US', { timeZone: tz || undefined, timeZoneName: 'short' }); } catch { return new Date(ms).toISOString(); } };
  const fmtClock = (t) => { const p = (v) => String(v).padStart(2, '0'); return p(Math.floor(t / 3600)) + ':' + p(Math.floor((t % 3600) / 60)) + ':' + p(Math.round(t % 60)); };
  const THEAD = '<thead><tr><th>API</th><th>SLA P90 (ms)</th><th>Min</th><th>Max</th><th>Avg</th><th>P90</th><th>P95</th><th>P99</th><th>Requests</th><th>Passed</th><th>Failed</th><th>Failure %</th><th>SLA error limit %</th><th>Status</th></tr></thead>';
  function apiRow(nm, n, fail, durs, skip) {
    const st = stats(durs), fp = haveFail && n ? (fail * 100) / n : null, s = status(nm, st, n, fp, skip);
    return '<tr><th scope="row">' + esc(disp[nm]) + '</th><td>' + show(slaP90(nm), 0) + '</td><td>' + show(st?.min) + '</td><td>' + show(st?.max) + '</td><td>' + show(st?.avg) +
      '</td><td>' + show(st?.p90) + '</td><td>' + show(st?.p95) + '</td><td>' + show(st?.p99) + '</td><td>' + n + '</td><td>' + (haveFail ? n - fail : 'N/A') + '</td><td>' +
      (haveFail ? fail : 'N/A') + '</td><td>' + show(fp) + '</td><td>' + show(errLimit(nm)) + '</td><td><span class="pill ' + s.toLowerCase().replace('/', '') + '">' + s + '</span></td></tr>';
  }
  const apiTable = (rows) => wrapTbl(THEAD + '<tbody>' + rows + '</tbody>');
  const overallRows = names.map((nm) => { const a = apis.get(nm); return apiRow(nm, a.n, a.fail, a.durs, false); }).join('');
  const visiblePhases = phaseList.filter(([nm]) => !(cfg.showRampPhases === false && isRamp(nm)));
  const phaseSections = visiblePhases.map(([ph, P], k) => {
    const rows = names.map((nm) => { const x = apis.get(nm).ph.get(ph); return x ? apiRow(nm, x.n, x.fail, x.durs, isRamp(ph)) : ''; }).join('');
    return '<details class="sec" open><summary>' + String(k + 4).padStart(2, '0') + ' · Phase: ' + esc(ph) + '</summary><div class="body"><p class="muted">' + fmtDur((P.max - P.min) / 1000) + ' · ' + P.n + ' requests' + (isRamp(ph) ? ' · SLA status not assessed for warmup/ramp phases' : '') + '</p>' +
      (rows ? apiTable(rows) : '<p class="muted">Not available</p>') + '</div></details>';
  }).join('');
  const gs = stats(allDur);
  const statusRows = [...statusAll.entries()].sort((a, b) => b[1] - a[1]).map(([s, n]) => '<tr><th scope="row">' + esc(s) + '</th><td>' + n + '</td><td>' + show((n * 100) / totalReq) + '%</td></tr>').join('');
  const errRows = [...errs.entries()].sort((a, b) => b[1] - a[1]).map(([k, n]) => { const [nm, s, c] = k.split('\u0000'); return '<tr><th scope="row">' + esc(disp[nm] || nm) + '</th><td>' + esc(s) + '</td><td>' + esc(c) + '</td><td>' + n + '</td></tr>'; }).join('');
  const bucketTable = () => {
    const rows = T.map((_, i) => {
      const row = names.map((nm) => apiB(nm, i)).filter(Boolean), req = row.reduce((x, b) => x + b.n, 0);
      if (!req) return '';
      const fl = row.reduce((x, b) => x + b.fail, 0);
      return '<tr><th scope="row">' + fmtClock(T[i]) + '</th><td>' + show(vus[i], 0) + '</td><td>' + show(req / span[i]) + '</td><td>' + (haveFail ? show((fl * 100) / req) : 'N/A') + '</td><td>' + show(p95all[i]) + '</td></tr>';
    }).join('');
    return rows ? wrapTbl('<thead><tr><th>Elapsed</th><th>VUs</th><th>Requests/s</th><th>Failure %</th><th>P95 (ms)</th></tr></thead><tbody>' + rows + '</tbody>') : '<p class="muted">Not available</p>';
  };
  const histLabel = (b) => (b.hi === Infinity ? (b.lo >= 1000 ? b.lo / 1000 + 'k+' : b.lo + '+') : (b.lo >= 1000 ? b.lo / 1000 + 'k' : b.lo) + '–' + (b.hi >= 1000 ? b.hi / 1000 + 'k' : b.hi)) + ' ms';
  const hmax = Math.max(1, ...hist.map((b) => b.n));
  const histHtml = hist.some((b) => b.n)
    ? '<div class="bars">' + hist.map((b) => '<div>' + (b.n || '') + '<u style="height:' + ((b.n / hmax) * 85).toFixed(1) + '%"></u></div>').join('') + '</div><div class="lab">' + hist.map((b) => '<div>' + esc(histLabel(b)) + '</div>').join('') + '</div>'
    : '<p class="muted">Not available</p>';
  const histTable = hist.some((b) => b.n)
    ? wrapTbl('<thead><tr><th>Response time</th><th>Requests</th><th>Share</th></tr></thead><tbody>' + hist.map((b) => '<tr><th scope="row">' + esc(histLabel(b)) + '</th><td>' + b.n + '</td><td>' + show(allDur.n ? (b.n * 100) / allDur.n : null) + '%</td></tr>').join('') + '</tbody>') : '<p class="muted">Not available</p>';

  const uniq = (k) => [...new Set(runners.map((R) => R.meta && R.meta[k]).filter(Boolean))];
  const metaLine = [['Test', uniq('workflow')], ['Environment', uniq('environment')], ['Workload', uniq('workloadType')], ['Run ID', uniq('runId')]].filter(([, v]) => v.length).map(([l, v]) => l + ': ' + v.join(', ')).join(' · ');
  const runnerTable = nR > 1 ? '<h3 class="sl">Runners</h3>' + wrapTbl('<thead><tr><th>Runner</th><th>Requests</th><th>Failed</th><th>Failure %</th><th>Avg (ms)</th><th>P95 (ms)</th><th>Avg TPS</th><th>Peak VUs</th><th>Start</th><th>End</th></tr></thead><tbody>' +
    runners.map((R) => { const st = stats(R.durs), d = (R.tmax - R.tmin) / 1000, pv = R.vus.size ? Math.max(...R.vus.values()) : null;
      return '<tr><th scope="row">' + esc(R.id) + '</th><td>' + R.n + '</td><td>' + (haveFail ? R.fail : 'N/A') + '</td><td>' + (haveFail && R.n ? show((R.fail * 100) / R.n) : 'N/A') + '</td><td>' + show(st?.avg) + '</td><td>' + show(st?.p95) + '</td><td>' + show(d > 0 ? R.n / d : null) + '</td><td>' + show(pv, 0) + '</td><td>' + esc(fmtTime(R.tmin)) + '</td><td>' + esc(fmtTime(R.tmax)) + '</td></tr>'; }).join('') + '</tbody>') : '';

  const worst = names.map((nm) => { const a = apis.get(nm); return { nm, p: a.n ? (a.fail * 100) / a.n : null }; }).filter((x) => x.p != null).sort((a, b) => b.p - a.p)[0];
  const card = (l, v) => '<div class="st"><span>' + esc(l) + '</span><b>' + esc(v) + '</b></div>';
  const cards = [
    nR > 1 ? card('Runners', String(nR)) : '', card('Peak VUs' + (nR > 1 ? ' (all runners)' : ''), peakVus != null ? String(peakVus) : 'N/A'),
    card('Avg latency (ms)', show(gs?.avg)), card('P90 latency (ms)', show(gs?.p90)), card('P95 latency (ms)', show(gs?.p95)),
    card('Avg TPS (all HTTP)', show(totalReq / (duration || 1))),
    (haveFail && worst ? '<div class="st"><span>Worst API failure</span><b>' + esc(show(worst.p)) + '%</b><small class="muted" style="display:block;word-break:break-all">' + esc(disp[worst.nm]) + '</small></div>' : card('Worst API failure', 'N/A')),
  ].join('');

  notes.unshift('Percentiles (P90/P95/P99) come from a streaming histogram with about 1% accuracy; count, min, max and average are exact. Histograms from several runners are merged exactly, so consolidated percentiles are pooled, not averaged.');
  if (A.badLines) notes.push(A.badLines + ' unreadable lines were skipped.');
  if (nR > 1) notes.push('Consolidated view: VUs and iterations are summed over runners; buckets are aligned by wall-clock time, so runner clocks should be in sync (GitHub runners are).');
  const expected = num(opt['expected-workers']);
  if (expected && nR !== expected) notes.push('Expected ' + expected + ' runners but found ' + nR + '; consolidated measurements are partial.');

  const sysRows = runners.filter((R) => R.sys).map((R) => ({ id: String(R.id), ...R.sys }));
  const SYS_HEAD = ['Runner', 'Samples', 'Avg CPU %', 'Max CPU %', 'Avg memory %', 'Max memory %', 'Peak memory MB', 'Total memory MB'];
  const sysVals = (x) => [x.id, x.samples, x.cpuAvg, x.cpuMax, x.memAvg, x.memMax, x.memPeakMb, x.memTotalMb];
  const busy = sysRows.filter((x) => x.cpuMax >= 90 || x.memMax >= 90).map((x) => x.id);
  const sysSec = sysRows.length ? '<details class="sec" open><summary>Runner CPU and memory</summary><div class="body">' +
    (busy.length ? '<div class="warn" role="note">' + esc(busy.join(', ')) + ' reached 90% or more CPU or memory; latency from a saturated load generator can be overstated.</div>' : '') +
    wrapTbl('<thead><tr>' + SYS_HEAD.map((h) => '<th>' + h + '</th>').join('') + '</tr></thead><tbody>' + sysRows.map((x) => '<tr>' + sysVals(x).map((v, i) => (i ? '<td>' + v + '</td>' : '<th scope="row">' + esc(v) + '</th>')).join('') + '</tr>').join('') + '</tbody>') + '</div></details>' : '';
  const expectedN = num(opt['expected-workers']);
  const partialBanner = expectedN && nR < expectedN ? '<div class="warn" role="note">Partial results: ' + nR + ' of ' + expectedN + ' runners reported data.</div>' : '';

  // ----- data for the Export to Excel button -----
  const meta1 = (k) => uniq(k).join(', ') || 'N/A';
  const nv = (v) => (v == null || !Number.isFinite(v) ? 'N/A' : +v.toFixed(2));
  const pct = (v) => (v == null || !Number.isFinite(v) ? 'N/A' : { p: v / 100 });
  const xlApi = (nm, x, skip) => {
    const st = stats(x.durs), fp = haveFail && x.n ? (x.fail * 100) / x.n : null, el = errLimit(nm);
    return [disp[nm], nv(slaP90(nm)), nv(st?.min), nv(st?.max), nv(st?.avg), nv(st?.p90), nv(st?.p95), nv(st?.p99), { i: x.n }, haveFail ? { i: x.n - x.fail } : 'N/A', haveFail ? { i: x.fail } : 'N/A', pct(fp), pct(el), { s: status(nm, st, x.n, fp, skip) }];
  };
  const API_HEAD = ['API', 'SLA P90 (ms)', 'Min', 'Max', 'Avg', 'P90', 'P95', 'P99', 'Requests', 'Passed', 'Failed', 'Failure %', 'Error limit %', 'Status'];
  const failing = names.filter((nm) => { const a = apis.get(nm); return status(nm, stats(a.durs), a.n, haveFail && a.n ? (a.fail * 100) / a.n : null, false) === 'FAIL'; }).length;
  const XL = {
    test: meta1('workflow'), runId: meta1('runId'), appName: String(cfg.appName || ''), partial: partialBanner ? nR + ' of ' + expectedN + ' runners' : '',
    summary: [
      ['Test name', meta1('workflow'), 'App name', '', 'Run ID', meta1('runId')],
      ['Environment', meta1('environment'), 'Workload', meta1('workloadType'), 'Runners', expectedN ? nR + ' of ' + expectedN : nR],
      ['Start', fmtTime(tmin), 'End', fmtTime(tmax), 'Duration', fmtDur(duration)],
      ['Total requests', { i: totalReq }, 'Passed', haveFail ? { i: totalReq - totalFail } : 'N/A', 'Failed', haveFail ? { i: totalFail } : 'N/A'],
      ['Failure %', pct(haveFail && totalReq ? (totalFail * 100) / totalReq : null), 'Peak VUs', nv(peakVus), 'Avg TPS (all HTTP)', nv(totalReq / (duration || 1))],
      ['Avg latency (ms)', nv(gs?.avg), 'P90 latency (ms)', nv(gs?.p90), 'P95 latency (ms)', nv(gs?.p95)],
      ['Iterations', haveIter ? { i: totalIter } : 'N/A', 'Planned iterations not started', haveDrop ? { i: totalDrop } : targetRate ? { i: 0 } : 'N/A', 'Not started %', targetRate && haveIter && totalIter + totalDrop ? pct((totalDrop * 100) / (totalIter + totalDrop)) : 'N/A'],
      ['Worst API', haveFail && worst ? disp[worst.nm] : 'N/A', 'Worst API failure %', pct(worst && haveFail ? worst.p : null), 'APIs failing SLA', failing],
      ['Load phase rate', dropNote && /target was ([\d.]+)/.test(dropNote) ? 'Target ' + dropNote.match(/target was ([\d.]+)/)[1] + ' iterations/s' : 'N/A', 'Achieved', dropNote && /about ([\d.]+)\/s were/.test(dropNote) ? dropNote.match(/about ([\d.]+)\/s were/)[1] + ' iterations/s' : 'N/A', 'Data', partialBanner ? 'PARTIAL' : 'All runners'],
    ],
    tables: [
      { title: 'Overall business API summary', head: API_HEAD, rows: names.map((nm) => xlApi(nm, apis.get(nm), false)) },
      ...phaseList.map(([ph, P]) => ({ title: 'Phase: ' + ph + ' (' + fmtDur((P.max - P.min) / 1000) + ')', ramp: isRamp(ph), head: API_HEAD, rows: names.filter((nm) => apis.get(nm).ph.get(ph)).map((nm) => xlApi(nm, apis.get(nm).ph.get(ph), isRamp(ph))) })),
      ...(sysRows.length ? [{ title: 'Runner CPU and memory', head: SYS_HEAD, rows: sysRows.map(sysVals) }] : []),
      { title: 'HTTP status details', head: ['HTTP status', 'Count', 'Share'], rows: [...statusAll.entries()].sort((a, b) => b[1] - a[1]).map(([s, n]) => [String(s), { i: n }, pct((n * 100) / totalReq)]) },
      { title: 'Error summary', head: ['API', 'HTTP status', 'Error code', 'Count'], rows: [...errs.entries()].sort((a, b) => b[1] - a[1]).map(([k, n]) => { const [nm, s, c] = k.split('\u0000'); return [disp[nm] || nm, s, c, { i: n }]; }) },
    ],
  };
  const safeJson = (o) => JSON.stringify(o).replace(/</g, '\\u003c').replace(/>/g, '\\u003e').replace(/&/g, '\\u0026').replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029');
  const exportBar = charts ? '<div class="ctl" style="margin:10px 0"><label>App name <input type="text" id="app" value="' + esc(XL.appName) + '" style="font:inherit;padding:3px 8px;border:1px solid var(--bd);border-radius:6px"></label><label><input type="checkbox" id="ramp"> Include warmup / rampdown tables</label><button type="button" id="xl">Export to Excel</button></div>' : '';

  // ----- embedded chart data -----
  const sec = cfg.sections && typeof cfg.sections === 'object' ? cfg.sections : {};
  const showT = sec.throughput !== false, showL = sec.latency !== false, showC = sec.concurrency !== false;
  const DATA = {
    step, t: T, names: dn, phases: phaseBands, haveFail, errLim: names.map(errLimit),
    tps: tpsApi.map((a) => a.map((v) => rd(v, 3))), tot: tot.map((v) => rd(v, 3)), ftot: ftot.map((v) => rd(v, 3)),
    runners: nR > 1 ? runners.map((R) => String(R.id)) : [], tpsRunner: tpsRunner && tpsRunner.map((a) => a.map((v) => rd(v, 3))),
    failPct: failPctApi, failPctAll, lat, vus, p95all, iter: iterRate, target: targetRate, drop: dropRate, dropDerived, sla: names.map(slaP90), dropNote,
  };
  const dataJson = JSON.stringify(DATA).replace(/</g, '\\u003c').replace(/>/g, '\\u003e').replace(/&/g, '\\u0026').replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029');

  const chartSec = (ttl, q, inner, ctl = '') => '<details class="sec" open><summary>' + ttl + '</summary><div class="body">' + (ctl ? '<div class="hd"><span></span><div class="ctl">' + ctl + '</div></div>' : '') + '<p class="q">' + q + '</p>' + inner + '</div></details>';
  const bucketSec = opt['bucket-table'] ? '<details class="sec"><summary>Time bucket data (' + step + ' s buckets)</summary><div class="body">' + bucketTable() + '</div></details>' : '';
  const chartHtml = !charts ? '<details class="sec" open><summary>Latency distribution</summary><div class="body">' + histTable + '</div></details>' + bucketSec
    : '<div class="hd" style="margin:8px 0"><span class="note" id="zl" style="margin:0">Showing full run</span><div class="ctl"><button type="button" id="rz">Reset zoom</button></div></div>' +
    (showT ? chartSec('Transactions per second', 'How much load did the system carry, and who contributed?', '<div class="ch" id="c0"></div><div class="lgd" id="l0"></div>',
      '<select id="tv" aria-label="View"><option value="api">Total + each API</option><option value="pf">Passed vs failed</option>' + (nR > 1 ? '<option value="runner">By runner</option>' : '') + '</select><label><input type="checkbox" id="st"> Stacked</label>') : '') +
    (showC ? chartSec('Run overview', 'Did latency or errors move when load moved? Same time axis and crosshair.' + (nR > 1 ? ' VUs are summed over runners.' : ''),
      '<div class="sl">Active virtual users</div><div class="ch" id="c1"></div><div class="sl">P95 response time (ms)</div><div class="ch" id="c2"></div><div class="sl">HTTP failure (%)</div><div class="ch" id="c3"></div>') : '') +
    (showL ? chartSec('Response time per API vs SLA', 'Is any API breaching its SLA, and when? Thin lines in each API\'s colour are its SLA P90 (shown for P90). Click a legend item to hide it, double-click to isolate it.',
      '<div class="ch" id="c4"></div><div class="lgd" id="l4"></div>',
      '<div class="seg" id="lm" role="group" aria-label="Metric"><button type="button" data-m="avg" aria-pressed="false">Average</button><button type="button" data-m="p90" class="on" aria-pressed="true">P90</button><button type="button" data-m="p95" aria-pressed="false">P95</button><button type="button" data-m="p99" aria-pressed="false">P99</button><button type="button" data-m="max" aria-pressed="false">Max</button></div><label><input type="checkbox" id="lg"> Log</label><label><input type="checkbox" id="sl" checked> SLA</label>') : '') +
    chartSec('HTTP failure % per API', 'Which API is failing, and does it change with load?' + (names.some((nm) => errLimit(nm) != null) ? ' Thin lines are the configured error limits.' : ''), '<div class="ch" id="c5"></div><div class="lgd" id="l5"></div>') +
    (showT ? chartSec('Target vs achieved load', 'Did the test deliver the planned iteration rate?' + (iterRate && !targetRate ? ' No target rate available, so only achieved is shown.' : ''),
      (dropNote ? '<div class="warn" role="note">' + esc(dropNote) + '</div>' : '') + '<div class="ch" id="c6"></div><div class="lgd" id="l6"></div>') : '') +
    (showL ? chartSec('Latency distribution', 'How are response times spread across all requests?', histHtml) : '') + bucketSec;

  const html = '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; ' + (charts ? 'script-src \'unsafe-inline\'; ' : '') + 'style-src \'unsafe-inline\'">' +
    '<title>' + esc(title) + '</title><style>' + CSS + '</style></head><body>' +
    '<header><h1>' + esc(title) + '</h1><p>Execution metrics, API performance and measured workload analysis' + (nR > 1 ? ' · consolidated over ' + nR + ' runners' : '') + '</p>' + (metaLine ? '<p>' + esc(metaLine) + '</p>' : '') + '</header><main>' +
    partialBanner + exportBar + '<div class="stats">' + cards + '</div>' +
    '<details class="sec" open><summary>01 · Execution summary</summary><div class="body">' + wrapTbl(
      '<thead><tr><th>Start</th><th>End</th><th>Duration</th><th>Total requests</th><th>Passed</th><th>Failed</th><th>Iterations</th><th>Planned iterations not started</th></tr></thead><tbody><tr><td>' +
      esc(fmtTime(tmin)) + '</td><td>' + esc(fmtTime(tmax)) + '</td><td>' + fmtDur(duration) + '</td><td>' + totalReq + '</td><td>' + (haveFail ? totalReq - totalFail : 'N/A') + '</td><td>' + (haveFail ? totalFail : 'N/A') +
      '</td><td>' + (haveIter ? totalIter : 'N/A') + '</td><td>' + (haveDrop ? totalDrop : 'N/A') + '</td></tr></tbody>') + runnerTable +
    '<p class="muted">Bucket size ' + step + ' s · ' + A.pointCount + ' metric points read' + (tz ? ' · times in ' + esc(tz) : '') + '</p></div></details>' +
    '<details class="sec" open><summary>02 · Overall business API summary</summary><div class="body">' + (overallRows ? apiTable(overallRows) : '<p class="muted">Not available</p>') +
    '<p class="muted">Latency in milliseconds. Status is PASS/FAIL against the configured SLA P90, minimum count and error limit; N/A when none is configured.</p></div></details>' +
    '<details class="sec" open><summary>03 · HTTP status details</summary><div class="body">' +
    (statusRows ? wrapTbl('<thead><tr><th>HTTP status</th><th>Count</th><th>Share</th></tr></thead><tbody>' + statusRows + '</tbody>') : '<p class="muted">Not available</p>') +
    '<h3 class="sl">Error summary</h3>' + (errRows ? wrapTbl('<thead><tr><th>API</th><th>HTTP status</th><th>Error code</th><th>Count</th></tr></thead><tbody>' + errRows + '</tbody>') : '<p class="muted">' + (haveFail ? 'No failed requests.' : 'Not available') + '</p>') + '</div></details>' +
    phaseSections + sysSec + chartHtml +
    '<details class="sec"><summary>Evidence and quality notes</summary><div class="body"><ul>' + notes.map((n) => '<li class="muted">' + esc(n) + '</li>').join('') + '</ul></div></details>' +
    '</main>' + (charts ? '<script type="application/json" id="data">' + dataJson + '</script><script>' + CLIENT + '</script><script type="application/json" id="xld">' + safeJson(XL) + '</script><script>' + XLSX_CLIENT + '</script>' : '') + '</body></html>';

  const model = {
    title, startMs: tmin, endMs: tmax, durationSec: duration, bucketSeconds: step, buckets: NB, runners: runners.map((R) => ({ id: R.id, requests: R.n, failed: haveFail ? R.fail : null, startMs: R.tmin, endMs: R.tmax })),
    totalRequests: totalReq, totalFailed: haveFail ? totalFail : null, peakVus, percentileAccuracy: 'about 1% (streaming histogram); count/min/max/avg exact',
    latency: gs && { avg: rd(gs.avg), p90: rd(gs.p90), p95: rd(gs.p95), p99: rd(gs.p99), min: rd(gs.min), max: rd(gs.max) },
    phases: phaseBands, apis: names.map((nm) => { const a = apis.get(nm), s = stats(a.durs); return { name: nm, display: disp[nm], requests: a.n, failed: haveFail ? a.fail : null, slaP90: slaP90(nm), p90: rd(s?.p90), p95: rd(s?.p95), avg: rd(s?.avg), status: status(nm, s, a.n, haveFail && a.n ? (a.fail * 100) / a.n : null, false) }; }),
    droppedIterations: haveDrop ? totalDrop : null, dropNote, histogram: hist.map((b) => ({ label: histLabel(b), count: b.n })), notes,
    iterations: haveIter ? totalIter : null, expectedRunners: expectedN, system: sysRows,
    errors: [...errs.entries()].sort((a, b) => b[1] - a[1]).map(([k, n]) => { const [nm, s, c] = k.split('\u0000'); return { api: disp[nm] || nm, status: s, code: c, count: n }; }),
  };
  return { html, model, names: names.length, NB };
}

// ---------- main ----------
const fileId = (f) => (f === '-' ? 'stdin' : path.relative(process.cwd(), f).replace(/\.jsonl?(\.gz)?$/i, ''));
async function main() {
  if (opt.help) { console.log(USAGE); return; }
  if (!opt.input.length && !opt.merge.length) { console.error(USAGE); process.exit(1); }
  if (opt.input.filter((x) => x === '-').length > 1) throw new UserError('stdin (-) can be used only once');
  if (opt.bucket !== undefined && !(num(opt.bucket) > 0)) throw new UserError('--bucket must be a positive number of seconds');
  if (opt['expected-workers'] !== undefined && !(Number.isInteger(+opt['expected-workers']) && +opt['expected-workers'] >= 1)) throw new UserError('--expected-workers must be a positive integer');

  const ci = classify(opt.input), cm = classify(opt.merge);
  if (cm.raw.length) throw new UserError('--merge expects partial aggregates (written with --partial), not raw k6 JSON: ' + cm.raw[0]);
  const rawFiles = ci.raw, partialFiles = [...ci.partial, ...cm.partial];
  if (!rawFiles.length && !partialFiles.length) throw new UserError('No k6 raw JSON or partial aggregates found in the given inputs');
  if (opt['runner-id'].length && opt['runner-id'].length !== rawFiles.length) throw new UserError('Give one --runner-id per raw --input (or none)');

  const rawPerDir = new Map();
  for (const f of rawFiles) if (f !== '-') rawPerDir.set(path.dirname(f), (rawPerDir.get(path.dirname(f)) || 0) + 1);
  const pool = [...ci.summary, ...cm.summary];
  if (opt.summary.length && opt.summary.length !== rawFiles.length) throw new UserError('Give one --summary per --input (or none to auto-detect)');
  const summaries = opt.summary.length ? opt.summary : rawFiles.map((f) => findSummary(f, rawPerDir, pool));
  const metas0 = summaries.map((s) => (s ? summaryMeta(s) : {}));
  const partials = partialFiles.map(loadPartial);
  const metas = [...metas0, ...partials.flatMap((p) => [...p.runners.values()].map((r) => r.meta || {}))];

  const runIds = [...new Set(metas.map((m) => m.runId).filter(Boolean))];
  if (runIds.length > 1) throw new UserError('Inputs contain different run IDs (' + runIds.join(', ') + '); select exactly one execution');

  const { cfg, src: cfgSrc } = resolveConfig(metas);
  if (!cfg || typeof cfg !== 'object' || Array.isArray(cfg)) throw new UserError('Report configuration must be a JSON object');
  const { sla, src: slaSrc } = resolveSla(metas, cfg);
  const notes = ['Report config source: ' + cfgSrc + '. SLA source: ' + slaSrc + '.'];
  const pSteps = [...new Set(partials.map((p) => p.step))];
  if (pSteps.length > 1) throw new UserError('Partials use different bucket sizes (' + pSteps.join(', ') + ' s); rebuild them with the same --bucket');
  const reqStep = num(opt.bucket) ?? num(cfg.bucketSeconds);
  if (pSteps.length && reqStep != null && Math.abs(reqStep - pSteps[0]) > 1e-9) notes.push('Requested bucket size ' + reqStep + ' s ignored; partial aggregates were built with ' + pSteps[0] + ' s.');
  const step = Math.max(pSteps[0] ?? reqStep ?? 10, 1);

  const ids = rawFiles.map((f, k) => opt['runner-id'][k] || metas0[k].workerId || (rawFiles.length === 1 && !partials.length ? env.WORKER_ID || env.RUNNER_SHARD || env.RUNNER_ID : null) || (rawFiles.length === 1 && !partials.length ? 'runner-1' : fileId(f)));
  const A = new Agg(step);
  for (let k = 0; k < rawFiles.length; k++) {
    const m = { ...metas0[k] }; delete m.file;
    await ingestFile(A, rawFiles[k], String(ids[k]), m);
  }
  for (let k = 0; k < partials.length; k++) { A.mergeFrom(partials[k]); partials[k] = null; }
  if (!A.runners.size) throw new UserError('No data to report');
  const expected = num(opt['expected-workers']);
  if (expected && A.runners.size > expected) throw new UserError('More runners (' + A.runners.size + ') than --expected-workers (' + expected + '); select one execution');

  if (opt.system.length && opt.system.length !== rawFiles.length) throw new UserError('Give one --system per raw --input (or none)');
  opt.system.forEach((f, k) => { const R = A.runners.get(String(ids[k])); if (R) R.sys = readSystem(f); });
  if (opt.partial) writePartial(A, opt.partial);
  let outHtml;
  if (opt.output) outHtml = path.resolve(opt.output);
  else if (opt.out) outHtml = path.join(path.resolve(opt.out), 'k6-report.html');
  else outHtml = path.resolve(env.SUMMARY_DIR || 'reports', env.SUMMARY_FILE || 'k6-report.html');
  if (!/\.html?$/i.test(outHtml)) throw new UserError('Report output must have an .html extension');
  const tz = cfg.timeZone || cfg.timezone || metas.map((m) => m.timeZone).find(Boolean) || env.REPORT_TIME_ZONE || null;
  const { html, model, names, NB } = render(A, { cfg, sla, notes, tz });
  fs.mkdirSync(path.dirname(outHtml), { recursive: true });
  fs.writeFileSync(outHtml, html);
  const modelPath = outHtml.replace(/\.html?$/i, '-model.json');
  fs.writeFileSync(modelPath, JSON.stringify(model, null, 2));
  console.log('Detailed report: ' + outHtml + ' (' + A.runners.size + ' runner' + (A.runners.size > 1 ? 's' : '') + ', ' + NB + ' buckets of ' + step + ' s, ' + names + ' APIs)');
  console.log('Report model: ' + modelPath);
  if (opt.partial) console.log('Partial aggregate: ' + opt.partial);
}
main().catch((e) => {
  if (e instanceof UserError) { console.error('Report generation failed: ' + e.message); process.exit(2); }
  console.error(e && e.stack ? e.stack : e); process.exit(1);
});
