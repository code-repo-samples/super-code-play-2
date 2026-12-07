/* =============================================================================
 * framework.js : single-file k6 framework
 *
 *  - The SCRIPT declares its SLA and data (so every script can have its own):
 *      export const options = fw.options({ sla: JSON.parse(open('./sla.json')), data: open('./data/users.csv'),
 *                                          dataMode: 'unique' | 'random', onExhaust: 'recycle' | 'abort' });
 *    Leave out `data` to generate rows with the fakers. Environment variables SLA_FILE / DATA_FILE / DATA_MODE / ON_EXHAUST override the script.
 *  - Config via env vars (all optional):
 *      PROFILE        smoke | load | stress | spike | <any key in sla.json>   (default smoke)
 *      BASE_URL       target base url                                          (default http://localhost:3000)
 *      SLA_FILE       path to sla.json                                         (default ./sla.json)
 *      DATA_FILE      csv file (header row). If empty, rows are generated with fakers
 *      DATA_MODE      unique | random                                          (default unique)
 *      ON_EXHAUST     recycle | abort   (unique mode, when rows run out)       (default recycle)
 *      DATA_ROWS      rows to synthesize when no DATA_FILE                     (default = rows needed)
 *      SHARD_INDEX    0-based index of this machine                            (default 0)
 *      SHARD_COUNT    number of machines running in parallel                   (default 1)
 *      MACHINE_ID     label used in reports                                    (default machine-<n>)
 *      RUN_ID         label shared by all machines of one run                  (default timestamp)
 *      OUT_DIR        folder for report files (must already exist)             (default .)
 *      TEST_NAME      title shown in report
 *      AUTH_USER / AUTH_PASS / AUTH_PATH / TOKEN_PATH / AUTH_TXN / LOGIN_PER_ITER
 *      ERROR_LOG_MAX  max logged failures per VU per txn+error type            (default 25)
 *      NATIVE_SUMMARY true | false: append k6-style metric/check/threshold listing (default true)
 *      TPS            override: peak TPS (TOTAL across machines). All phase rates in the profile are scaled so the highest equals this
 *      RUN_NAME / TARGET_ENV   free text shown in the report (run name, environment)
 *      SUMMARY_JSON   true | false: also write k6's raw end-of-test summary as k6-summary_<run>_<machine>.json (default true)
 *      RECORD_CALLS   true | false: fw.record() writes one JSON line per successful API call (for validate_spanner.py)   (default false)
 *      RECORD_ITERATIONS_PER_VU   record only the first N iterations of each VU (a sample, not every call)      (default 3)
 *      LOG_PASS       true | false: also log passed transactions as INFO lines (first LOG_PASS_MAX per VU per txn, default 3)
 *
 *  - TPS in sla.json is TOTAL iterations/second across all machines; each machine
 *    runs rate/SHARD_COUNT and picks rows  offset(phase) + iter*SHARD_COUNT + SHARD_INDEX
 *    so rows never overlap across phases or machines.
 *  - Transaction names: letters, digits, '_', '-', '.' only (no spaces).
 * ============================================================================= */
import http from 'k6/http';
import exec from 'k6/execution';
import { sleep, check } from 'k6';
import { SharedArray } from 'k6/data';
import { Counter, Rate } from 'k6/metrics';

// ----------------------------------------------------------------------------
// 1. CONFIG + SLA/PROFILE LOADING
// ----------------------------------------------------------------------------
const E = (k, d) => (__ENV[k] !== undefined && __ENV[k] !== '' ? __ENV[k] : d);
const SHARD_INDEX = parseInt(E('SHARD_INDEX', '0'), 10);
const CFG = {
  baseUrl: E('BASE_URL', 'http://localhost:3000'),
  profile: E('PROFILE', 'smoke'),
  slaFile: E('SLA_FILE', ''),
  dataFile: E('DATA_FILE', ''),
  dataMode: E('DATA_MODE', 'unique'),
  onExhaust: E('ON_EXHAUST', 'recycle'),
  dataRows: parseInt(E('DATA_ROWS', '0'), 10),
  shardIndex: SHARD_INDEX,
  shardCount: parseInt(E('SHARD_COUNT', '1'), 10),
  machine: E('MACHINE_ID', 'machine-' + (SHARD_INDEX + 1)),
  runId: E('RUN_ID', new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14)),
  outDir: E('OUT_DIR', '.'),
  testName: E('TEST_NAME', 'k6 Performance Test'),
  authUser: E('AUTH_USER', 'perf.user'),
  authPass: E('AUTH_PASS', 'secret'),
  authPath: E('AUTH_PATH', '/auth/login'),
  tokenPath: E('TOKEN_PATH', 'token'),
  authTxn: E('AUTH_TXN', '01_Login'),
  loginPerIter: E('LOGIN_PER_ITER', 'false') === 'true',
  errorLogMax: parseInt(E('ERROR_LOG_MAX', '25'), 10),
  native: E('NATIVE_SUMMARY', 'true') !== 'false',
  runName: E('RUN_NAME', ''),
  targetEnv: E('TARGET_ENV', ''),
  tpsOverride: parseFloat(E('TPS', '0')) || 0,
  summaryJson: E('SUMMARY_JSON', 'true') !== 'false',
  logPass: E('LOG_PASS', 'false') === 'true',
  logPassMax: parseInt(E('LOG_PASS_MAX', '3'), 10),
};


function secs(d) {
  if (typeof d === 'number') return d;
  let t = 0;
  String(d).replace(/(\d+(?:\.\d+)?)(h|m|s)/g, (_, n, u) => { t += parseFloat(n) * { h: 3600, m: 60, s: 1 }[u]; });
  return t;
}

let SLA, TXN_SLA, PROFILE_DEF, PEAK_RATE, TPS_FACTOR, PHASES, PHASE_BY_NAME, TOTAL_ROWS, TOTAL_SECS, DATA, HAS_CSV = false, CONFIGURED = false;

/** Runs once, from fw.options(sc). sc = what the script declares: { sla, data, dataMode, onExhaust }.
 *  Environment variables SLA_FILE / DATA_FILE / DATA_MODE / ON_EXHAUST override the script. */
function configure(sc) {
  if (CONFIGURED) return;
  CONFIGURED = true;
  sc = sc || {};
  let sla = CFG.slaFile ? JSON.parse(open(CFG.slaFile)) : sc.sla;
  if (typeof sla === 'string') sla = JSON.parse(sla);
  if (!sla) sla = JSON.parse(open('./sla.json'));                 // default: sla.json next to framework.js
  SLA = sla;
  TXN_SLA = SLA.transactions || {};
  Object.keys(TXN_SLA).forEach((n) => {
    if (!/^[A-Za-z0-9_.\-]+$/.test(n)) throw new Error(`Transaction name '${n}' may only contain letters, digits, _ - .`);
  });
  CFG.dataMode = E('DATA_MODE', sc.dataMode || 'unique');
  CFG.onExhaust = E('ON_EXHAUST', sc.onExhaust || 'recycle');

  PROFILE_DEF = (SLA.profiles || {})[CFG.profile];
  if (!PROFILE_DEF) throw new Error(`Profile '${CFG.profile}' not found in ${CFG.slaFile || 'the SLA'}. Available: ${Object.keys(SLA.profiles || {}).join(', ')}`);

  // Phases run back-to-back. Each gets a block of dataset rows (rowOffset) sized from its expected iterations.
  let _cursor = 0, _offset = 0;
  PEAK_RATE = Math.max(1e-9, ...PROFILE_DEF.phases.map((p) => Math.max(p.rate || 0, p.from || 0)));
  TPS_FACTOR = CFG.tpsOverride > 0 ? CFG.tpsOverride / PEAK_RATE : 1;   // TPS override scales every phase proportionally
  PHASES = PROFILE_DEF.phases.map((p0) => {
    const p = Object.assign({}, p0);
    if (TPS_FACTOR !== 1) {
      p.rate = +(p0.rate * TPS_FACTOR).toFixed(2);
      if (p0.from !== undefined) p.from = +(p0.from * TPS_FACTOR).toFixed(2);
      p.maxVUs = Math.max(p0.maxVUs || 50, Math.ceil(Math.max(p.rate, p.from || 0) * 10));
    }
    if (!/^[A-Za-z0-9_\-]+$/.test(p.name)) throw new Error(`Phase name '${p.name}' may only contain letters, digits, _ -`);
    const durSec = secs(p.duration);
    const from = p.type === 'ramp' ? (p.from || 0) : p.rate;
    const expected = ((from + p.rate) / 2) * durSec;                 // total iterations across all machines
    const block = Math.ceil(expected * 1.1) + CFG.shardCount * 2 + 2; // 10% headroom for arrival-rate jitter
    const ph = Object.assign({}, p, { durSec, from, expected: Math.round(expected), startSec: _cursor, rowOffset: _offset, block });
    _cursor += durSec; _offset += block;
    return ph;
  });
  PHASE_BY_NAME = {};
  PHASES.forEach((p) => { PHASE_BY_NAME[p.name] = p; });
  TOTAL_ROWS = _offset;
  TOTAL_SECS = _cursor;

  const csvText = CFG.dataFile ? open(CFG.dataFile) : (typeof sc.data === 'string' ? sc.data : '');
  HAS_CSV = csvText.trim() !== '';
  DATA = new SharedArray('dataset', function () {
    if (HAS_CSV) return parseCsv(csvText);
    const n = Math.min(CFG.dataRows || TOTAL_ROWS, 500000), out = [];
    for (let i = 0; i < n; i++) out.push(Object.assign({ id: faker.uuid() }, faker.profile(i)));
    return out;
  });
}

function buildScenarios() {
  const out = {};
  const S = CFG.shardCount, F = 100; // timeUnit trick so fractional per-machine TPS stays exact
  PHASES.forEach((p) => {
    const maxVUs = Math.max(1, Math.ceil((p.maxVUs || 50) / S));
    const base = {
      startTime: `${p.startSec}s`, timeUnit: `${F}s`, gracefulStop: '10s',
      preAllocatedVUs: Math.min(maxVUs, Math.max(1, Math.ceil(maxVUs / 5))), maxVUs,
      tags: { phase: p.name },
    };
    if (p.type === 'ramp') {
      out[p.name] = Object.assign({ executor: 'ramping-arrival-rate', startRate: Math.round((p.from * F) / S),
        stages: [{ target: Math.max(1, Math.round((p.rate * F) / S)), duration: `${p.durSec}s` }] }, base);
    } else {
      out[p.name] = Object.assign({ executor: 'constant-arrival-rate', rate: Math.max(1, Math.round((p.rate * F) / S)), duration: `${p.durSec}s` }, base);
    }
  });
  return out;
}

// ----------------------------------------------------------------------------
// 2. FAKERS + USER-DEFINED UTILITY FUNCTIONS (no remote imports; works offline)
// ----------------------------------------------------------------------------
const rnd = (n) => Math.floor(Math.random() * n);
const pick = (a) => a[rnd(a.length)];
const FIRST = ['Liam', 'Olivia', 'Noah', 'Emma', 'Ava', 'Ethan', 'Sophia', 'Mason', 'Isabella', 'Lucas', 'Mia', 'Logan', 'Amelia', 'Aiden', 'Harper', 'Priya', 'Arjun', 'Wei', 'Yuki', 'Carlos'];
const LAST = ['Smith', 'Johnson', 'Brown', 'Taylor', 'Anderson', 'Thomas', 'Jackson', 'White', 'Harris', 'Martin', 'Patel', 'Nguyen', 'Garcia', 'Kim', 'Rossi', 'Silva', 'Khan', 'Murphy', 'Cohen', 'Lopez'];
const STREET = ['Maple', 'Oak', 'Cedar', 'Pine', 'Elm', 'Lake', 'Hill', 'Park', 'Sunset', 'River'];
const STYPE = ['St', 'Ave', 'Blvd', 'Rd', 'Ln', 'Dr'];
const CITY = [['Springfield', 'IL', '62701'], ['Austin', 'TX', '73301'], ['Denver', 'CO', '80201'], ['Seattle', 'WA', '98101'], ['Boston', 'MA', '02108'], ['Miami', 'FL', '33101'], ['Phoenix', 'AZ', '85001'], ['Portland', 'OR', '97201']];
const COMPANY = ['Acme', 'Globex', 'Initech', 'Umbrella', 'Hooli', 'Stark', 'Wayne', 'Wonka'];
const CSUFFIX = ['Corp', 'LLC', 'Inc', 'Group', 'Labs'];

const faker = {
  uuid: () => 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => { const r = rnd(16); return (c === 'x' ? r : (r & 3) | 8).toString(16); }),
  firstName: () => pick(FIRST),
  lastName: () => pick(LAST),
  fullName: () => `${pick(FIRST)} ${pick(LAST)}`,
  email: (f, l, tag) => `${(f || pick(FIRST)).toLowerCase()}.${(l || pick(LAST)).toLowerCase()}${tag !== undefined ? '.' + tag : rnd(100000)}@example.com`,
  phone: () => `+1-${200 + rnd(800)}-${200 + rnd(800)}-${1000 + rnd(9000)}`,
  street: () => `${100 + rnd(9900)} ${pick(STREET)} ${pick(STYPE)}`,
  city: () => pick(CITY)[0],
  state: () => pick(CITY)[1],
  zip: () => pick(CITY)[2],
  address() { const c = pick(CITY); return { line1: this.street(), city: c[0], state: c[1], zip: c[2], country: 'US' }; },
  company: () => `${pick(COMPANY)} ${pick(CSUFFIX)}`,
  int: (min, max) => min + rnd(max - min + 1),
  bool: () => Math.random() < 0.5,
  alphanum: (n) => { let s = ''; const c = 'abcdefghijklmnopqrstuvwxyz0123456789'; for (let i = 0; i < (n || 8); i++) s += c[rnd(c.length)]; return s; },
  dob: () => `${1950 + rnd(55)}-${String(1 + rnd(12)).padStart(2, '0')}-${String(1 + rnd(28)).padStart(2, '0')}`,
  pick,
  // full profile; `tag` makes the email unique (used for dataset row index)
  profile(tag) {
    const f = this.firstName(), l = this.lastName();
    return { firstName: f, lastName: l, email: this.email(f, l, tag), phone: this.phone(), address: this.address(), company: this.company(), dob: this.dob() };
  },
};

// Add your own helpers here; test.js reaches them as fw.utils.<name>
const utils = {
  isoNow: () => new Date().toISOString(),
  epoch: () => Date.now(),
  randomInt: faker.int,
  randomString: faker.alphanum,
  pickOne: pick,
  thinkTime: (minS, maxS) => sleep(minS + Math.random() * (maxS - minS)),
  correlationId: () => `${CFG.machine}-${exec.vu.idInTest}-${exec.vu.iterationInInstance}-${faker.alphanum(6)}`,
};

// ----------------------------------------------------------------------------
// 3. CSV DATA HANDLING  (random | unique with recycle/abort, sharded across machines)
// ----------------------------------------------------------------------------
function parseCsv(text) {
  const rows = []; let row = [], f = '', q = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (q) { if (c === '"') { if (text[i + 1] === '"') { f += '"'; i++; } else q = false; } else f += c; }
    else if (c === '"') q = true;
    else if (c === ',') { row.push(f); f = ''; }
    else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i++;
      row.push(f); f = '';
      if (row.length > 1 || row[0] !== '') rows.push(row);
      row = [];
    } else f += c;
  }
  if (f !== '' || row.length) { row.push(f); rows.push(row); }
  const head = rows.shift().map((s) => s.trim());
  return rows.map((r) => { const o = {}; head.forEach((k, i) => { o[k] = r[i]; }); return o; });
}


const mRecycled = new Counter('data_recycled');

const data = {
  size: () => DATA.length,
  // Row for the current iteration. Missing fields (e.g. csv with only 'email') are filled by fakers.
  row() {
    const n = DATA.length;
    let i;
    if (CFG.dataMode === 'random') i = rnd(n);
    else {
      const p = PHASE_BY_NAME[exec.scenario.name];
      i = p.rowOffset + exec.scenario.iterationInInstance * CFG.shardCount + CFG.shardIndex;
      if (i >= n) {
        if (CFG.onExhaust === 'abort') {
          console.error(JSON.stringify({ level: 'ERROR', type: 'DATA_EXHAUSTED', machine: CFG.machine, phase: p.name, rowIndex: i, rows: n }));
          exec.test.abort(`Test data exhausted (row ${i} >= ${n} rows, ON_EXHAUST=abort)`);
          throw new Error('data exhausted');
        }
        mRecycled.add(1);
        i = i % n;
      }
    }
    const base = DATA[i];
    return Object.assign(HAS_CSV ? faker.profile(i) : {}, base, { _idx: i });
  },
};

// ----------------------------------------------------------------------------
// 4. METRICS, FAILURE CLASSIFICATION AND ERROR LOGGING
// ----------------------------------------------------------------------------
const mFailed = new Rate('txn_failed');   // tags: name, phase   (Rate.passes = failed txns, Rate.fails = passed txns)
const mError = new Counter('txn_error');  // tags: name, err     (err is one of the keys below, so the summary can list it)

// Bounded error taxonomy (k6 can only report tag combinations that are declared up front)
const ERR = {
  HTTP_400: ['HTTP 4xx', '400 Bad Request'], HTTP_401: ['HTTP 4xx', '401 Unauthorized'], HTTP_403: ['HTTP 4xx', '403 Forbidden'],
  HTTP_404: ['HTTP 4xx', '404 Not Found'], HTTP_409: ['HTTP 4xx', '409 Conflict'], HTTP_422: ['HTTP 4xx', '422 Unprocessable Entity'],
  HTTP_429: ['HTTP 4xx', '429 Too Many Requests'], HTTP_4XX: ['HTTP 4xx', 'Other 4xx status'],
  HTTP_500: ['HTTP 5xx', '500 Internal Server Error'], HTTP_502: ['HTTP 5xx', '502 Bad Gateway'], HTTP_503: ['HTTP 5xx', '503 Service Unavailable'],
  HTTP_504: ['HTTP 5xx', '504 Gateway Timeout'], HTTP_5XX: ['HTTP 5xx', 'Other 5xx status'],
  TIMEOUT: ['Network', 'Request timed out'], NETWORK: ['Network', 'Connection / DNS / TLS failure'],
  CHECK_FAILED: ['Validation', 'Status or response-text check failed'],
  CORRELATION: ['Correlation', 'Value to correlate not found in previous response'],
  AUTH_FAILED: ['Auth', 'Login failed or token not returned'],
  OTHER: ['Other', 'Unclassified failure'],
};

let corrMiss = null;       // set by extract(), consumed by the next track()
const logged = {};         // per-VU log throttle

function classify(res, forced) {
  // k6 error_code: 1000-1399 = network level (1050 = timeout); 14xx/15xx are plain HTTP 4xx/5xx and handled by status below
  if (res.error_code && res.error_code < 1400) return res.error_code === 1050 ? 'TIMEOUT' : 'NETWORK';
  const s = res.status;
  if (s === 0) return 'NETWORK';
  if (s >= 400) {
    if (forced === 'AUTH_FAILED' && s < 500) return forced;   // a rejected login is an auth failure, not a generic 4xx
    const k = 'HTTP_' + s; return ERR[k] ? k : (s >= 500 ? 'HTTP_5XX' : 'HTTP_4XX');
  }
  return forced || (corrMiss ? 'CORRELATION' : 'CHECK_FAILED');
}

function logError(o) {
  const key = o.txn + '|' + o.type;
  const n = (logged[key] = (logged[key] || 0) + 1);
  if (n > CFG.errorLogMax) { if (n === CFG.errorLogMax + 1) console.warn(JSON.stringify({ level: 'WARN', machine: CFG.machine, msg: `further '${o.type}' errors for ${o.txn} suppressed on this VU` })); return; }
  console.error(JSON.stringify(Object.assign({
    ts: new Date().toISOString(), level: 'ERROR', machine: CFG.machine, phase: exec.scenario.name,
    vu: exec.vu.idInTest, iter: exec.scenario.iterationInInstance,
  }, o)));
}

// Secrets never reach the log: values of password / token / key style JSON fields are masked
const MASK_RE = /("(?:password|passwd|pwd|secret|token|access_token|refresh_token|authorization|api[_-]?key|client_secret)"\s*:\s*)"[^"]*"/gi;
const mask = (v, n) => String(v === undefined || v === null ? '' : v).replace(MASK_RE, '$1"***"').slice(0, n || 300);
const loggedPass = {};

/** Record a transaction result. ok = result of your check() (omit to derive from HTTP status). Returns ok.
 *  opts.failed = names of failed checks (fw.verify fills this in), opts.type = force an error type. */
function track(res, name, ok, opts) {
  const phase = exec.scenario.name;
  if (ok === undefined) ok = res.status >= 200 && res.status < 400;
  mFailed.add(!ok, { name, phase });
  const base = {
    txn: name, method: res.request && res.request.method, url: res.request && res.request.url,
    status: res.status, durationMs: Math.round(res.timings.duration),
    reqBody: res.request && res.request.body ? mask(res.request.body) : undefined,   // request parameters (masked)
  };
  if (!ok) {
    const type = classify(res, opts && opts.type);
    mError.add(1, { name, err: type });
    if (res.status === 401) auth.invalidate();
    const failed = opts && opts.failed && opts.failed.length ? opts.failed : undefined;
    const detail = type === 'CORRELATION' ? `'${corrMiss}' not found in response`
      : type === 'CHECK_FAILED' && failed ? `failed checks: ${failed.join('; ')}` : ERR[type][1];
    logError(Object.assign(base, { type, desc: detail, failedChecks: failed, netError: res.error || undefined, body: mask(res.body, 300) }));
  } else if (CFG.logPass) {
    const k = name + '|' + exec.vu.idInTest, n = (loggedPass[k] = (loggedPass[k] || 0) + 1);
    if (n <= CFG.logPassMax) console.log(JSON.stringify(Object.assign({
      ts: new Date().toISOString(), level: 'INFO', result: 'PASS', machine: CFG.machine, phase, vu: exec.vu.idInTest, iter: exec.scenario.iterationInInstance,
    }, base)));
  }
  corrMiss = null;
  return ok;
}

/** k6 check() + transaction tracking in one call. checks = { 'status is 200': (r) => r.status === 200, ... }.
 *  extraOk = extra condition (e.g. a correlated value was found). Failed check names go into the error log. */
function verify(res, name, checks, extraOk) {
  const allOk = check(res, checks);                       // keeps the native k6 checks metric / group output
  const failed = [];
  if (!allOk) Object.keys(checks).forEach((k) => { let r = false; try { r = !!checks[k](res); } catch (e) { r = false; } if (!r) failed.push(k); });
  return track(res, name, allOk && extraOk !== false, { failed });
}

/** Record a failure that has no HTTP response (e.g. a dependent call that had to be skipped). */
function fail(name, type, detail) {
  mFailed.add(true, { name, phase: exec.scenario.name });
  mError.add(1, { name, err: type });
  logError({ txn: name, type, desc: detail || ERR[type][1] });
}

// ----------------------------------------------------------------------------
// 5. CORRELATION HELPERS
// ----------------------------------------------------------------------------
const jp = (obj, path) => path.split('.').reduce((o, k) => (o === null || o === undefined ? undefined : o[k]), obj);

/** Pull a value out of a JSON response ('data.id'). Returns null when missing; next track() reports CORRELATION. */
function extract(res, path) {
  let v;
  try { v = jp(res.json(), path); } catch (e) { v = undefined; }
  if (v === undefined || v === null || v === '') { corrMiss = path; return null; }
  return v;
}

// ----------------------------------------------------------------------------
// 6. AUTHORIZATION  (token cached per VU, refreshed on expiry or after a 401)
// ----------------------------------------------------------------------------
const _a = { token: null, exp: 0, iter: -1 };
const auth = {
  invalidate() { _a.token = null; },
  login() {
    const res = http.post(`${CFG.baseUrl}${CFG.authPath}`, JSON.stringify({ username: CFG.authUser, password: CFG.authPass }),
      { headers: { 'Content-Type': 'application/json' }, tags: { name: CFG.authTxn } });
    let tok = null, ttl = 3600;
    try { const j = res.json(); tok = jp(j, CFG.tokenPath); ttl = j.expires_in || ttl; } catch (e) { /* not json */ }
    const ok = res.status === 200 && !!tok;
    track(res, CFG.authTxn, ok, { type: 'AUTH_FAILED' });
    _a.token = ok ? tok : null;
    _a.exp = Date.now() + (ttl - 30) * 1000;
    return _a.token;
  },
  token() {
    const iter = exec.vu.iterationInInstance;
    const stale = CFG.loginPerIter && _a.iter !== iter;
    if (!_a.token || Date.now() > _a.exp || stale) { _a.iter = iter; this.login(); }
    return _a.token;
  },
  /** Headers with bearer token, or null if login failed (the failure is already tracked). */
  headers(extra) {
    const t = this.token();
    return t ? Object.assign({ Authorization: `Bearer ${t}`, 'Content-Type': 'application/json' }, extra || {}) : null;
  },
};

// ----------------------------------------------------------------------------
// 7. k6 OPTIONS  (scenarios per phase + SLA thresholds -> also create the per txn/phase sub-metrics)
// ----------------------------------------------------------------------------
function options(sc) {
  configure(sc);
  const th = {};
  const add = (k, v) => { th[k] = (th[k] || []).concat(v); };
  Object.keys(TXN_SLA).forEach((n) => {
    const s = TXN_SLA[n] || {};
    const lat = [];
    if (s.p90 != null) lat.push(`p(90)<${s.p90}`);
    if (s.p95 != null) lat.push(`p(95)<${s.p95}`);
    const errT = s.maxErrorPct != null ? [`rate<${s.maxErrorPct / 100}`] : ['rate>=0'];
    ['', ...PHASES.map((p) => `,phase:${p.name}`)].forEach((sc) => {
      add(`http_req_duration{name:${n}${sc}}`, lat.length ? lat : ['max>=0']);
      add(`txn_failed{name:${n}${sc}}`, errT);
    });
    Object.keys(ERR).forEach((k) => add(`txn_error{name:${n},err:${k}}`, ['count>=0']));
  });
  return {
    scenarios: buildScenarios(),
    thresholds: th,
    summaryTrendStats: ['count', 'min', 'avg', 'med', 'max', 'p(90)', 'p(95)'],
    insecureSkipTLSVerify: E('INSECURE', 'false') === 'true',
    tags: { machine: CFG.machine },
  };
}

// ----------------------------------------------------------------------------
// 8. REPORT RENDERING  (pure JS, no k6 imports: merge.js extracts and reuses this exact block)
// ----------------------------------------------------------------------------
// <REPORT-RENDERER-START>
const NA = '—';
function fmt(v, d) { return v === null || v === undefined || isNaN(v) ? NA : Number(v).toFixed(d === undefined ? 1 : d); }
function num(v) { return v === null || v === undefined || isNaN(v) ? NA : String(Math.round(v)).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }
function bytesFmt(v) { if (v === null || v === undefined) return NA; const u = ['B', 'KB', 'MB', 'GB']; let i = 0; while (v >= 1024 && i < 3) { v /= 1024; i++; } return v.toFixed(i ? 2 : 0) + ' ' + u[i]; }
function esc(s) { return String(s === undefined || s === null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
function slaText(s) {
  if (!s) return NA;
  const p = [];
  if (s.p90 != null) p.push('p90 ≤ ' + s.p90);
  if (s.p95 != null) p.push('p95 ≤ ' + s.p95);
  if (s.maxErrorPct != null) p.push('err ≤ ' + s.maxErrorPct + '%');
  return p.length ? p.join(' · ') : NA;
}
function evalSla(r) {
  const s = r.sla || {};
  if ((s.p90 == null && s.p95 == null && s.maxErrorPct == null) || !r.count) return { met: null, why: [] };
  const why = [];
  if (s.p90 != null && r.p90 != null && r.p90 > s.p90) why.push('p90');
  if (s.p95 != null && r.p95 != null && r.p95 > s.p95) why.push('p95');
  if (s.maxErrorPct != null && (r.fail / r.count) * 100 > s.maxErrorPct) why.push('error%');
  return { met: why.length === 0, why };
}
function computeTotals(m) {
  const t = { count: 0, pass: 0, fail: 0, slaTotal: 0, slaMet: 0, breaches: [] };
  m.overall.forEach((r) => {
    t.count += r.count; t.pass += r.pass; t.fail += r.fail;
    const ev = evalSla(r);
    if (ev.met !== null) { t.slaTotal++; if (ev.met) t.slaMet++; else t.breaches.push(r.name + ' (' + ev.why.join(', ') + ')'); }
  });
  t.errPct = t.count ? (t.fail / t.count) * 100 : 0;
  t.verdict = t.slaTotal === 0 ? 'N/A' : (t.slaMet === t.slaTotal ? 'PASS' : 'FAIL');
  return t;
}
function highlights(m, t) {
  const h = [];
  const me = m.meta;
  h.push(`Profile <b>${esc(me.profile)}</b> ran for <b>${fmt(me.durationSec, 0)} s</b> on <b>${me.machines.length}</b> machine${me.machines.length > 1 ? 's' : ''} (${esc(me.machines.join(', '))}); ${num(t.count)} transactions executed, ${fmt(100 - t.errPct, 2)}% passed.`);
  if (t.slaTotal) h.push(t.slaMet === t.slaTotal ? `All <b>${t.slaTotal}</b> SLA-governed transactions met their SLA.` : `<b>${t.slaTotal - t.slaMet}</b> of ${t.slaTotal} SLA-governed transactions breached SLA: ${esc(t.breaches.join('; '))}.`);
  const withP95 = m.overall.filter((r) => r.p95 != null).sort((a, b) => b.p95 - a.p95);
  if (withP95.length) h.push(`Slowest transaction at p95: <b>${esc(withP95[0].name)}</b> (${fmt(withP95[0].p95)} ms).`);
  if (m.errors.length) { const top = m.errors.slice().sort((a, b) => b.count - a.count)[0]; h.push(`Most frequent failure: <b>${esc(top.desc)}</b> on ${esc(top.txn)} (${num(top.count)}).`); }
  else h.push('No failed transactions were recorded.');
  if (m.exec.dropped) h.push(`<b>${num(m.exec.dropped)}</b> iterations were dropped because the load generator ran out of VUs; actual TPS was below target.`);
  if (m.exec.recycled) h.push(`<b>${num(m.exec.recycled)}</b> data rows were re-used (dataset smaller than iterations).`);
  return h;
}
function renderHtml(m) {
  const t = computeTotals(m), e = m.exec, me = m.meta;
  const vc = t.verdict === 'PASS' ? 'pass' : t.verdict === 'FAIL' ? 'fail' : 'na';
  const kpi = (l, v, c) => `<div class="kpi ${c || ''}"><div class="kv">${v}</div><div class="kl">${l}</div></div>`;
  const badge = (ev) => ev.met === null ? '<span class="tag na">n/a</span>' : ev.met ? '<span class="tag y">Yes</span>' : `<span class="tag n" title="breached: ${esc(ev.why.join(', '))}">No</span>`;
  const cls = (v, lim) => (lim != null && v != null && v > lim ? ' class="bad"' : '');
  const head = ['Transaction', 'SLA', 'Min (ms)', 'Max (ms)', 'Avg (ms)', 'P90 (ms)', 'P95 (ms)', 'Count', 'Pass', 'Fail', 'SLA Met'];
  const txnTable = (rows, total) => {
    let b = rows.map((r) => {
      const s = r.sla || {}, ev = evalSla(r);
      return `<tr><td class="l">${esc(r.name)}</td><td class="l sla">${esc(slaText(r.sla))}</td><td>${fmt(r.min)}</td><td>${fmt(r.max)}</td><td>${fmt(r.avg)}</td><td${cls(r.p90, s.p90)}>${fmt(r.p90)}</td><td${cls(r.p95, s.p95)}>${fmt(r.p95)}</td><td>${num(r.count)}</td><td class="ok">${num(r.pass)}</td><td${r.fail ? ' class="bad"' : ''}>${num(r.fail)}</td><td>${badge(ev)}</td></tr>`;
    }).join('');
    if (total) b += `<tr class="tot"><td class="l">Total</td><td></td><td></td><td></td><td></td><td></td><td></td><td>${num(t.count)}</td><td>${num(t.pass)}</td><td>${num(t.fail)}</td><td>${t.slaTotal ? t.slaMet + '/' + t.slaTotal : NA}</td></tr>`;
    return `<div class="scroll"><table><thead><tr>${head.map((h, i) => `<th${i < 2 ? ' class="l"' : ''}>${h}</th>`).join('')}</tr></thead><tbody>${b}</tbody></table></div>`;
  };
  const phaseDesc = (p) => (p.type === 'ramp' ? `ramp ${p.from} → ${p.rate} TPS` : `steady ${p.rate} TPS`) + ` · ${p.durSec}s · ~${num(p.expected)} iterations · starts at +${p.startSec}s`;
  const css = `body{font:14px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#f5f6f8;color:#1c2330}.wrap{max-width:1280px;margin:0 auto;padding:24px}h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:30px 0 10px;border-bottom:2px solid #dde1e8;padding-bottom:6px}h3{font-size:14px;margin:20px 0 2px}.sub{color:#5b6677;font-size:12.5px;margin-bottom:6px}.verdict{display:inline-block;padding:3px 12px;border-radius:12px;font-weight:700;color:#fff;font-size:13px;margin-left:8px;vertical-align:middle}.verdict.pass{background:#1a8f4c}.verdict.fail{background:#c62f2f}.verdict.na{background:#7a8494}.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:14px 0}.kpi{background:#fff;border:1px solid #dde1e8;border-radius:8px;padding:10px 12px}.kv{font-size:20px;font-weight:700}.kl{color:#5b6677;font-size:12px}.kpi.bad .kv{color:#c62f2f}.kpi.good .kv{color:#1a8f4c}ul.hl{margin:8px 0 0;padding-left:20px}ul.hl li{margin:3px 0}table{border-collapse:collapse;width:100%;background:#fff;border:1px solid #dde1e8;font-size:13px}th,td{padding:6px 9px;text-align:right;border-bottom:1px solid #eceff3;white-space:nowrap}th{background:#eef1f5;font-weight:600}td.l,th.l{text-align:left}td.sla{color:#5b6677;font-size:12px}tbody tr:nth-child(even) td{background:#fafbfc}.bad{color:#c62f2f;font-weight:600}.ok{color:#1a8f4c}.tag{padding:2px 9px;border-radius:10px;font-size:12px;font-weight:600}.tag.y{background:#dff3e7;color:#146c39}.tag.n{background:#fbe0e0;color:#a32222}.tag.na{background:#e8ebf0;color:#5b6677}tr.tot td{font-weight:700;background:#eef1f5!important}.scroll{overflow-x:auto}.foot{margin-top:30px;color:#7a8494;font-size:12px}`;

  let out = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${esc(me.testName)} · ${esc(me.profile)}</title><style>${css}</style></head><body><div class="wrap">`;
  out += `<h1>${esc(me.testName)}<span class="verdict ${vc}">${t.verdict === 'N/A' ? 'NO SLA' : 'SLA ' + t.verdict}</span></h1>`;
  out += `<div class="sub">Profile <b>${esc(me.profile)}</b> · Run ${esc(me.runName ? me.runName + ' (' + me.runId + ')' : me.runId)} · ${me.targetEnv ? 'Environment ' + esc(me.targetEnv) + ' · ' : ''}${me.tpsOverride ? 'TPS override ' + esc(me.tpsOverride) + ' · ' : ''}${me.merged ? 'Consolidated: ' : 'Machine: '}${esc(me.machines.join(', '))} · ${esc(me.start)} → ${esc(me.end)} · Target ${esc(me.baseUrl)}</div>`;

  out += `<h2>Executive summary</h2><div class="kpis">`
    + kpi('Duration', fmt(me.durationSec, 0) + ' s')
    + kpi('Transactions', num(t.count))
    + kpi('Passed', num(t.pass), 'good')
    + kpi('Failed', num(t.fail), t.fail ? 'bad' : '')
    + kpi('Error rate', fmt(t.errPct, 2) + '%', t.errPct > 0 ? 'bad' : 'good')
    + kpi('SLA met', t.slaTotal ? t.slaMet + ' / ' + t.slaTotal : NA, t.slaTotal && t.slaMet < t.slaTotal ? 'bad' : 'good')
    + kpi('Iterations (flows)', num(e.iterations))
    + kpi('Throughput (iter/s)', fmt(e.iterRate, 2))
    + kpi('HTTP req/s', fmt(e.reqRate, 2))
    + kpi('Peak VUs', num(e.vusMax))
    + kpi('Dropped iterations', num(e.dropped), e.dropped ? 'bad' : '')
    + kpi('Data sent / received', bytesFmt(e.dataSent) + ' / ' + bytesFmt(e.dataRecv))
    + `</div><ul class="hl">${highlights(m, t).map((x) => `<li>${x}</li>`).join('')}</ul>`;

  out += `<h2>Load profile</h2><div class="scroll"><table><thead><tr><th class="l">Phase</th><th class="l">Shape</th></tr></thead><tbody>${m.phases.map((p) => `<tr><td class="l">${esc(p.name)}</td><td class="l">${esc(phaseDesc(p))}</td></tr>`).join('')}</tbody></table></div>`;
  out += `<h2>Overall transaction summary</h2>` + txnTable(m.overall, true);

  out += `<h2>Phase-wise transaction summary</h2>`;
  m.phases.forEach((p) => {
    const rows = (m.byPhase[p.name] || []).filter((r) => r.count > 0);
    out += `<h3>${esc(p.name)}</h3><div class="sub">${esc(phaseDesc(p))}</div>` + (rows.length ? txnTable(rows) : '<div class="sub">No transactions executed in this phase.</div>');
  });

  out += `<h2>Error summary</h2>`;
  out += m.errors.length
    ? `<div class="scroll"><table><thead><tr><th class="l">Type</th><th class="l">Description</th><th class="l">Transaction</th><th>Count</th></tr></thead><tbody>${m.errors.slice().sort((a, b) => b.count - a.count).map((r) => `<tr><td class="l">${esc(r.type)}</td><td class="l">${esc(r.desc)}</td><td class="l">${esc(r.txn)}</td><td class="bad">${num(r.count)}</td></tr>`).join('')}</tbody></table></div><div class="sub" style="margin-top:6px">Full detail per failure (url, status, response snippet, VU, iteration) is in the console log as JSON lines.</div>`
    : '<div class="sub">No errors recorded.</div>';

  out += `<h2>Network metrics</h2><div class="scroll"><table><thead><tr><th class="l">Metric</th><th>Avg</th><th>Min</th><th>Med</th><th>Max</th><th>P90</th><th>P95</th></tr></thead><tbody>${m.network.map((r) => `<tr><td class="l">${esc(r.label)}</td><td>${fmt(r.avg, 2)}</td><td>${fmt(r.min, 2)}</td><td>${fmt(r.med, 2)}</td><td>${fmt(r.max, 2)}</td><td>${fmt(r.p90, 2)}</td><td>${fmt(r.p95, 2)}</td></tr>`).join('')}</tbody></table></div>`;
  out += `<div class="sub" style="margin-top:6px">Times in ms. Total data sent ${bytesFmt(e.dataSent)} (${bytesFmt(e.sentRate)}/s), received ${bytesFmt(e.dataRecv)} (${bytesFmt(e.recvRate)}/s), ${num(e.reqs)} HTTP requests.</div>`;

  out += resourcesHtml(m);
  if (m.machineTxn && m.machineTxn.length) {
    const ids = me.machines;
    out += `<h2>Per-machine comparison</h2><div class="scroll"><table><thead><tr><th class="l">Transaction</th>${ids.map((i) => `<th>${esc(i)} count</th><th>${esc(i)} p95</th>`).join('')}</tr></thead><tbody>${m.machineTxn.map((r) => `<tr><td class="l">${esc(r.name)}</td>${ids.map((i) => { const c = r.byMachine[i]; return c ? `<td>${num(c.count)}</td><td>${fmt(c.p95)}</td>` : '<td>' + NA + '</td><td>' + NA + '</td>'; }).join('')}</tr>`).join('')}</tbody></table></div>`;
  }
  if (me.merged) out += `<div class="foot">Consolidated from ${me.machines.length} machines. Count, pass, fail, min, max and avg are exact; p90/p95 are count-weighted averages of per-machine percentiles (approximation).</div>`;
  else out += `<div class="foot">Generated by framework.js · k6 · ${esc(me.end)}</div>`;
  return out + '</div></body></html>';
}
function textTable(head, rows, leftCols) {
  const w = head.map((h, i) => Math.max(h.length, ...rows.map((r) => String(r[i]).length)));
  const cell = (v, i) => (leftCols.indexOf(i) >= 0 ? String(v).padEnd(w[i]) : String(v).padStart(w[i]));
  const line = (r) => '  ' + r.map(cell).join('  ');
  return [line(head), '  ' + w.map((x) => '-'.repeat(x)).join('  ')].concat(rows.map(line)).join('\n');
}
function renderConsole(m) {
  const t = computeTotals(m), e = m.exec, me = m.meta, L = [];
  const rule = '='.repeat(110);
  const txnRows = (rows) => rows.map((r) => [r.name, slaText(r.sla), fmt(r.min), fmt(r.max), fmt(r.avg), fmt(r.p90), fmt(r.p95), num(r.count), num(r.pass), num(r.fail), (() => { const ev = evalSla(r); return ev.met === null ? '-' : ev.met ? 'YES' : 'NO'; })()]);
  const th = ['Transaction', 'SLA', 'Min', 'Max', 'Avg', 'P90', 'P95', 'Count', 'Pass', 'Fail', 'SLA Met'];
  L.push('', rule, `  ${me.testName}  |  profile: ${me.profile}  |  ${me.merged ? 'consolidated' : 'machine'}: ${me.machines.join(', ')}  |  run: ${me.runName ? me.runName + ' (' + me.runId + ')' : me.runId}${me.targetEnv ? '  |  env: ' + me.targetEnv : ''}${me.tpsOverride ? '  |  TPS override: ' + me.tpsOverride : ''}`, rule);
  L.push('', 'EXECUTIVE SUMMARY');
  L.push(`  Verdict            : ${t.verdict === 'N/A' ? 'no SLA defined' : 'SLA ' + t.verdict + ' (' + t.slaMet + '/' + t.slaTotal + ' transactions met SLA)'}`);
  L.push(`  Duration           : ${fmt(me.durationSec, 0)} s            Peak VUs : ${num(e.vusMax)}            Dropped iterations : ${num(e.dropped)}`);
  L.push(`  Transactions       : ${num(t.count)}  (pass ${num(t.pass)}, fail ${num(t.fail)}, error rate ${fmt(t.errPct, 2)}%)`);
  L.push(`  Iterations (flows) : ${num(e.iterations)}  (${fmt(e.iterRate, 2)}/s)            HTTP requests : ${num(e.reqs)}  (${fmt(e.reqRate, 2)}/s)`);
  if (t.breaches.length) L.push(`  SLA breaches       : ${t.breaches.join('; ')}`);
  if (e.recycled) L.push(`  Data rows recycled : ${num(e.recycled)}`);
  L.push('', 'OVERALL TRANSACTIONS (ms)', textTable(th, txnRows(m.overall), [0, 1]));
  m.phases.forEach((p) => {
    const rows = (m.byPhase[p.name] || []).filter((r) => r.count > 0);
    L.push('', `PHASE: ${p.name}  [${p.type === 'ramp' ? 'ramp ' + p.from + '->' + p.rate : 'steady ' + p.rate} TPS, ${p.durSec}s]`, rows.length ? textTable(th, txnRows(rows), [0, 1]) : '  (no transactions)');
  });
  L.push('', 'ERRORS');
  L.push(m.errors.length ? textTable(['Type', 'Description', 'Transaction', 'Count'], m.errors.slice().sort((a, b) => b.count - a.count).map((r) => [r.type, r.desc, r.txn, num(r.count)]), [0, 1, 2]) : '  none');
  L.push('', 'NETWORK (ms)', textTable(['Metric', 'Avg', 'Min', 'Med', 'Max', 'P90', 'P95'], m.network.map((r) => [r.label, fmt(r.avg, 2), fmt(r.min, 2), fmt(r.med, 2), fmt(r.max, 2), fmt(r.p90, 2), fmt(r.p95, 2)]), [0]));
  L.push(`  data_sent: ${bytesFmt(e.dataSent)} (${bytesFmt(e.sentRate)}/s)   data_received: ${bytesFmt(e.dataRecv)} (${bytesFmt(e.recvRate)}/s)`);
  resourcesConsole(m).forEach((x) => L.push(x));
  L.push('', rule, '');
  return L.join('\n');
}
function resourcesHtml(m) {
  const R = m.resources; if (!R || !R.length) return '';
  const hot = (r) => r.cpuP95 >= 85 || r.memMaxPct >= 90;
  const rows = R.map((r) => `<tr><td class="l">${esc(r.machine)}</td><td class="l">${esc(r.os || NA)}</td><td class="l">${esc(r.cpuModel || NA)} × ${num(r.cores)}</td><td>${fmt(r.memTotalMB / 1024, 1)} GB</td><td>${fmt(r.cpuAvg)}</td><td${r.cpuP95 >= 85 ? ' class="bad"' : ''}>${fmt(r.cpuP95)}</td><td>${fmt(r.cpuMax)}</td><td>${num(r.memAvgMB)}</td><td${r.memMaxPct >= 90 ? ' class="bad"' : ''}>${num(r.memMaxMB)} (${fmt(r.memMaxPct, 0)}%)</td><td>${fmt(r.k6CpuAvg)} / ${fmt(r.k6CpuMax)}</td><td>${num(r.k6RssMaxMB)}</td><td>${fmt(r.netRxPeakMbps, 1)} / ${fmt(r.netTxPeakMbps, 1)}</td><td>${num(r.samples)}</td></tr>`).join('');
  let out = `<h2>Runner machines and resource usage</h2><div class="scroll"><table><thead><tr><th class="l">Machine</th><th class="l">OS</th><th class="l">CPU</th><th>Memory</th><th>CPU avg %</th><th>CPU p95 %</th><th>CPU max %</th><th>Mem avg MB</th><th>Mem max MB</th><th>k6 CPU avg / max %</th><th>k6 RSS max MB</th><th>Net in / out peak Mbps</th><th>Samples</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  out += `<div class="sub" style="margin-top:6px">Sampled every ${esc(R[0].intervalSec || '?')} s for the whole test. k6 CPU is a share of the whole machine.</div>`;
  if (R.some(hot)) out += `<div class="sub"><b>Load generator pressure:</b> CPU p95 at or above 85% or memory at or above 90% on at least one machine. Latency and TPS on those machines may be limited by the runner, not by the system under test. Add runners or use a larger runner.</div>`;
  return out;
}
function resourcesConsole(m) {
  const R = m.resources; if (!R || !R.length) return [];
  const L = ['', 'RUNNER MACHINES AND RESOURCE USAGE (sampled every ' + (R[0].intervalSec || '?') + ' s)'];
  L.push(textTable(['Machine', 'CPU', 'Cores', 'Mem GB', 'CPU avg%', 'CPU p95%', 'CPU max%', 'Mem max MB', 'k6 CPU avg/max%', 'k6 RSS MB', 'Net in/out Mbps', 'Samples'],
    R.map((r) => [r.machine, (r.cpuModel || NA).slice(0, 28), num(r.cores), fmt(r.memTotalMB / 1024, 1), fmt(r.cpuAvg), fmt(r.cpuP95), fmt(r.cpuMax), num(r.memMaxMB), fmt(r.k6CpuAvg) + '/' + fmt(r.k6CpuMax), num(r.k6RssMaxMB), fmt(r.netRxPeakMbps, 1) + '/' + fmt(r.netTxPeakMbps, 1), num(r.samples)]), [0, 1]));
  if (R.some((r) => r.cpuP95 >= 85 || r.memMaxPct >= 90)) L.push('  WARNING: load generator pressure (CPU p95 >= 85% or memory >= 90%). Results may be limited by the runner, not the target.');
  return L;
}
// <REPORT-RENDERER-END>

// ----------------------------------------------------------------------------
// 9. SUMMARY -> MODEL -> console + HTML + JSON (JSON is the input for merge.js)
// ----------------------------------------------------------------------------
const NET = [
  ['http_req_blocked', 'http_req_blocked (queue for connection)'], ['http_req_connecting', 'http_req_connecting (TCP)'],
  ['http_req_tls_handshaking', 'http_req_tls_handshaking'], ['http_req_sending', 'http_req_sending'],
  ['http_req_waiting', 'http_req_waiting (server TTFB)'], ['http_req_receiving', 'http_req_receiving'],
  ['http_req_duration', 'http_req_duration (total)'], ['iteration_duration', 'iteration_duration (full flow)'],
];
const mv = (d, k) => (d.metrics[k] && d.metrics[k].values) || null;

function txnRow(d, name, phase) {
  const sfx = `{name:${name}${phase ? ',phase:' + phase : ''}}`;
  const dur = mv(d, 'http_req_duration' + sfx), f = mv(d, 'txn_failed' + sfx);
  const fail = f ? f.passes || 0 : 0, pass = f ? f.fails || 0 : 0;
  const has = dur && dur.count > 0;
  return {
    name, sla: TXN_SLA[name] && Object.keys(TXN_SLA[name]).length ? TXN_SLA[name] : null,
    count: pass + fail, pass, fail, durN: has ? dur.count : 0,
    min: has ? dur.min : null, max: has ? dur.max : null, avg: has ? dur.avg : null,
    p90: has ? dur['p(90)'] : null, p95: has ? dur['p(95)'] : null,
  };
}

function buildModel(d) {
  const names = Object.keys(TXN_SLA);
  const end = new Date(), durationSec = d.state.testRunDurationMs / 1000;
  const iso = (x) => x.toISOString().slice(0, 19) + 'Z';
  const val = (k, f, dflt) => { const v = mv(d, k); return v && v[f] !== undefined ? v[f] : dflt; };
  const byPhase = {};
  PHASES.forEach((p) => { byPhase[p.name] = names.map((n) => txnRow(d, n, p.name)); });
  const errors = [];
  names.forEach((n) => Object.keys(ERR).forEach((k) => {
    const c = val(`txn_error{name:${n},err:${k}}`, 'count', 0);
    if (c > 0) errors.push({ type: ERR[k][0], desc: ERR[k][1], txn: n, key: k, count: c });
  }));
  return {
    meta: {
      testName: CFG.testName, profile: CFG.profile, runId: CFG.runId, runName: CFG.runName, targetEnv: CFG.targetEnv, tpsOverride: CFG.tpsOverride, machines: [CFG.machine], shardCount: CFG.shardCount,
      baseUrl: CFG.baseUrl, start: iso(new Date(end.getTime() - d.state.testRunDurationMs)), end: iso(end), durationSec, merged: false,
    },
    exec: {
      iterations: val('iterations', 'count', 0), iterRate: val('iterations', 'rate', 0), vusMax: val('vus_max', 'max', 0),
      dropped: val('dropped_iterations', 'count', 0), recycled: val('data_recycled', 'count', 0),
      reqs: val('http_reqs', 'count', 0), reqRate: val('http_reqs', 'rate', 0),
      dataSent: val('data_sent', 'count', 0), sentRate: val('data_sent', 'rate', 0),
      dataRecv: val('data_received', 'count', 0), recvRate: val('data_received', 'rate', 0),
    },
    phases: PHASES.map((p) => ({ name: p.name, type: p.type, from: p.from, rate: p.rate, durSec: p.durSec, startSec: p.startSec, expected: p.expected })),
    overall: names.map((n) => txnRow(d, n)),
    byPhase,
    errors,
    network: NET.map(([k, label]) => { const v = mv(d, k) || {}; return { key: k, label, avg: v.avg, min: v.min, med: v.med, max: v.max, p90: v['p(90)'], p95: v['p(95)'] }; }),
  };
}

// k6-style listing of every built-in metric, checks and threshold results (appended to the console report)
function nativeSummary(d) {
  const L = ['K6 NATIVE METRICS (all values in ms unless noted)', ''];
  const dots = (s) => ('  ' + s + ' ').padEnd(38, '.') + ': ';
  const f = (v) => (v === undefined || v === null ? NA : Number(v).toFixed(2));
  const walk = (g, depth) => {
    const pad = '  '.repeat(depth);
    if (g.name) L.push(`${pad}█ ${g.name}`);
    (g.checks || []).forEach((c) => L.push(`${pad}  ${c.fails === 0 ? '✓' : '✗'} ${c.name}${c.fails ? `  (${c.passes} passed, ${c.fails} failed)` : ''}`));
    (g.groups || []).forEach((x) => walk(x, depth + 1));
  };
  L.push('CHECKS / GROUPS'); walk(d.root_group, 0); L.push('');
  const names = Object.keys(d.metrics).filter((k) => k.indexOf('{') < 0 && k !== 'txn_error').sort();
  names.forEach((k) => {
    const m = d.metrics[k], v = m.values;
    if (m.type === 'trend') L.push(dots(k) + ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)'].map((s) => `${s}=${f(v[s])}`).join(' '));
    else if (m.type === 'counter') L.push(dots(k) + `${num(v.count)}  ${f(v.rate)}/s`);
    else if (m.type === 'rate') L.push(dots(k) + `${f(v.rate * 100)}%  ${num(v.passes)} true, ${num(v.fails)} false`);
    else L.push(dots(k) + `value=${f(v.value)} min=${f(v.min)} max=${f(v.max)}`);
  });
  let tTotal = 0, tBad = [];
  Object.keys(d.metrics).forEach((k) => { const th = d.metrics[k].thresholds; if (th) Object.keys(th).forEach((e) => { tTotal++; if (!th[e].ok) tBad.push(`${k} ${e}`); }); });
  L.push('', `THRESHOLDS: ${tTotal - tBad.length}/${tTotal} passed` + (tBad.length ? `, ${tBad.length} crossed:` : ''));
  tBad.slice(0, 40).forEach((x) => L.push('  ✗ ' + x));
  if (tBad.length > 40) L.push(`  ... and ${tBad.length - 40} more`);
  return L.join('\n') + '\n';
}

function handleSummary(d) {
  const m = buildModel(d);
  const base = `${CFG.outDir}/k6-report_${CFG.runId}_${CFG.machine}`;
  const out = { stdout: renderConsole(m) + (CFG.native ? nativeSummary(d) : '') };
  out[base + '.html'] = renderHtml(m);
  out[base + '.json'] = JSON.stringify(m);
  if (CFG.summaryJson) out[`${CFG.outDir}/k6-summary_${CFG.runId}_${CFG.machine}.json`] = JSON.stringify(d);   // k6's own summary data
  return out;
}

/** Record an API call for the Spanner validator. Cheap no-op unless RECORD_CALLS=true. Only successful (2xx) calls, first N iterations per VU.
 *  api = 'POST /programs' (the key in the validator's mapping file); info = { request: body, query: { programId } }. Run k6 with --console-output=<file>. */
const REC_ON = E('RECORD_CALLS', 'false') === 'true', REC_ITER = parseInt(E('RECORD_ITERATIONS_PER_VU', '3'), 10);
function record(api, res, info) {
  if (!REC_ON || res.status < 200 || res.status >= 300 || exec.vu.iterationInInstance >= REC_ITER) return;
  info = info || {};
  let body;
  try { body = res.json(); } catch (e) { body = res.body ? String(res.body).slice(0, 2000) : null; }
  const end = Date.now(), start = end - Math.ceil(res.timings.duration) - 50;
  let req = info.request;
  if (typeof req === 'string') { try { req = JSON.parse(req); } catch (e) { /* keep text */ } }
  try { req = JSON.parse(mask(JSON.stringify(req), 200000)); } catch (e) { /* undefined or not JSON */ }   // passwords / tokens masked
  console.log(JSON.stringify({ _rec: 'spanner', api, name: info.name || `${api} (VU ${exec.vu.idInTest}, iteration ${exec.vu.iterationInInstance + 1})`, machine: CFG.machine, start: new Date(start).toISOString(), end: new Date(end).toISOString(),
    status: res.status, request: req, query: info.query, response: body }));
}

export const fw = { options, handleSummary, track, verify, record, fail, extract, jsonPath: jp, auth, data, faker, utils, cfg: CFG, baseUrl: CFG.baseUrl };
