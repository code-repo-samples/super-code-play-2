// ==================================================
// Script: app/restful_api (native k6, standalone)
// API(s):
//   - app_restful_api_get_objects
//   - app_restful_api_post_objects
//   - app_restful_api_get_objects_by_id
//   - app_restful_api_put_objects_by_id
//   - app_restful_api_delete_objects_by_id
// Generated: 2026-12-25
// ENV VARS (required):
//   - BASE_RESTFUL_API_URL: target base URL, e.g. https://host (https:// is added if omitted)
// ENV VARS (optional):
//   - RESTFUL_API_TEST_PROFILE: smoke | warmup | load | stress | extreme_stress | spike (default smoke)
//   - RESTFUL_API_REQUEST_TIMEOUT_SECONDS: request timeout, default 30
//   - RESTFUL_API_SLA_FILE (or SLA_FILE): SLA JSON, default ./restful_api_sla.json (relative to this script)
//   - RESTFUL_API_ALLOW_NO_SLA: true = smoke only: run without latency SLAs
//   - RESTFUL_API_DATA_FILE: JSON {transaction: body} that overrides the sample payloads
// Load rates are flow iterations per second (arrival rate), not VUs.
// ==================================================
import http from 'k6/http';
import { check, group, sleep } from 'k6';
import { Rate, Trend } from 'k6/metrics';

// ==================================================
// DATA
// ==================================================

// Sample payloads taken from the source. Override per environment with the DATA_FILE variable.
const OVERRIDES = __ENV.RESTFUL_API_DATA_FILE ? JSON.parse(open(__ENV.RESTFUL_API_DATA_FILE)) : {};
const PAYLOADS = {
  'app_restful_api_post_objects': {
    "name": "Apple MacBook Pro 16",
    "data": {
      "year": 2019,
      "price": 1849.99,
      "CPU model": "Intel Core i9",
      "Hard disk size": "1 TB"
    }
  },
  'app_restful_api_put_objects_by_id': {
    "name": "Apple MacBook Pro 16",
    "data": {
      "year": 2019,
      "price": 2049.99,
      "CPU model": "Intel Core i9",
      "Hard disk size": "1 TB",
      "color": "silver"
    }
  },
};
const payload = (api) => OVERRIDES[api] || PAYLOADS[api];

// ==================================================
// CONFIGURATION
// ==================================================

const APIS = [
  'app_restful_api_get_objects',
  'app_restful_api_post_objects',
  'app_restful_api_get_objects_by_id',
  'app_restful_api_put_objects_by_id',
  'app_restful_api_delete_objects_by_id',
];

// — Custom Metrics —
const METRICS = {};
APIS.forEach((api) => {
  METRICS[api] = { duration: new Trend(`${api}_duration`, true), errors: new Rate(`${api}_errors`) };
});

const PROFILES = {
  smoke: { executor: 'per-vu-iterations', vus: 1, iterations: 1, tags: { test_type: 'smoke' } },
  warmup: {
    executor: 'ramping-arrival-rate', startRate: 1, timeUnit: '1s',
    preAllocatedVUs: 10, maxVUs: 20, tags: { test_type: 'warmup' },
    stages: [
      { target: 1, duration: '2m' },
    ],
  },
  load: {
    executor: 'ramping-arrival-rate', startRate: 1, timeUnit: '1s',
    preAllocatedVUs: 30, maxVUs: 60, tags: { test_type: 'load' },
    stages: [
      { target: 2, duration: '2m' },
      { target: 2, duration: '10m' },
    ],
  },
  stress: {
    executor: 'ramping-arrival-rate', startRate: 1, timeUnit: '1s',
    preAllocatedVUs: 60, maxVUs: 150, tags: { test_type: 'stress' },
    stages: [
      { target: 2, duration: '2m' },
      { target: 2, duration: '5m' },
      { target: 4, duration: '2m' },
      { target: 4, duration: '5m' },
      { target: 8, duration: '2m' },
      { target: 8, duration: '5m' },
    ],
  },
  extreme_stress: {
    executor: 'ramping-arrival-rate', startRate: 2, timeUnit: '1s',
    preAllocatedVUs: 100, maxVUs: 300, tags: { test_type: 'extreme_stress' },
    stages: [
      { target: 5, duration: '2m' },
      { target: 5, duration: '5m' },
      { target: 10, duration: '3m' },
      { target: 10, duration: '5m' },
      { target: 20, duration: '3m' },
      { target: 20, duration: '5m' },
    ],
  },
  spike: {
    executor: 'ramping-arrival-rate', startRate: 1, timeUnit: '1s',
    preAllocatedVUs: 60, maxVUs: 150, tags: { test_type: 'spike' },
    stages: [
      { target: 1, duration: '2m' },
      { target: 10, duration: '30s' },
      { target: 10, duration: '1m' },
      { target: 1, duration: '30s' },
      { target: 1, duration: '2m' },
    ],
  },
};

const TEST_PROFILE = __ENV.RESTFUL_API_TEST_PROFILE || 'smoke';
if (!PROFILES[TEST_PROFILE]) {
  throw new Error(`Unsupported RESTFUL_API_TEST_PROFILE "${TEST_PROFILE}". Use ${Object.keys(PROFILES).join(', ')}`);
}

const TIMEOUT = `${Number(__ENV.RESTFUL_API_REQUEST_TIMEOUT_SECONDS) || 30}s`;

// SLA values are never invented: fill them in the SLA file.
const SLA_FILE = __ENV.RESTFUL_API_SLA_FILE || __ENV.SLA_FILE || './restful_api_sla.json';
const ALLOW_NO_SLA = __ENV.RESTFUL_API_ALLOW_NO_SLA === 'true' && TEST_PROFILE === 'smoke';
let slaText = null;
try {
  slaText = open(SLA_FILE);
} catch (e) {
  if (!ALLOW_NO_SLA) throw new Error(`Cannot read SLA file ${SLA_FILE}`);
}
const SLA = slaText ? JSON.parse(slaText) : {};

const thresholds = {};
if (TEST_PROFILE === 'smoke') thresholds.checks = ['rate==1.0'];
APIS.forEach((api) => {
  const sla = SLA[api] || {};
  const complete = typeof sla.p95_ms === 'number' && typeof sla.error_rate === 'number';
  if (!complete && !ALLOW_NO_SLA) {
    throw new Error(`Missing SLA for ${api}: need numeric p95_ms and error_rate in ${SLA_FILE}`);
  }
  const latency = [];
  if (typeof sla.p90_ms === 'number') latency.push(`p(90)<${sla.p90_ms}`);
  if (typeof sla.p95_ms === 'number') latency.push(`p(95)<${sla.p95_ms}`);
  if (latency.length) thresholds[`${api}_duration`] = latency;
  if (typeof sla.error_rate === 'number') thresholds[`${api}_errors`] = [`rate<=${sla.error_rate}`];
});

export const options = {
  scenarios: { [TEST_PROFILE]: PROFILES[TEST_PROFILE] },
  thresholds,
};

// ==================================================
// ENV & HEADERS
// ==================================================

function baseUrl(name) {
  const raw = (__ENV[name] || '').trim().replace(/\/+$/, '');
  if (!raw) throw new Error(`${name} is required`);
  return /^https?:\/\//i.test(raw) ? raw : `https://${raw}`;
}
const BASE_URL = baseUrl('BASE_RESTFUL_API_URL');

// ==================================================
// HELPERS
// ==================================================

function send(api, method, url, body, headers, expected) {
  const res = http.request(method, url, body, {
    headers,
    timeout: TIMEOUT,
    tags: { name: api },
    responseCallback: http.expectedStatuses(...expected),
  });
  const ok = check(res, { [`${api} status`]: (r) => expected.includes(r.status) }, { name: api });
  METRICS[api].duration.add(res.timings.duration);
  METRICS[api].errors.add(!ok);
  return res;
}

function readField(res, path) {
  try {
    const value = res.json(path);
    return value === undefined || value === null ? '' : String(value);
  } catch (e) {
    return '';
  }
}

// ==================================================
// TEST FLOW
// ==================================================

export default function () {
  let objectId = '';

  group('app_restful_api_get_objects', () => {
    const url = `${BASE_URL}/objects`;
    const res = send('app_restful_api_get_objects', 'GET', url, null, {}, [200]);
  });
  sleep(1);

  group('app_restful_api_post_objects', () => {
    const url = `${BASE_URL}/objects`;
    const res = send('app_restful_api_post_objects', 'POST', url, JSON.stringify(payload('app_restful_api_post_objects')), { 'Content-Type': `application/json` }, [200, 201]);
    objectId = readField(res, 'id');
    check(res, { 'app_restful_api_post_objects returns id': () => objectId !== '' }, { name: 'app_restful_api_post_objects' });
  });
  sleep(1);

  if (objectId) {
    group('app_restful_api_get_objects_by_id', () => {
      const url = `${BASE_URL}/objects/${encodeURIComponent(objectId)}`;
      const res = send('app_restful_api_get_objects_by_id', 'GET', url, null, {}, [200]);
    });
    sleep(1);
  }

  if (objectId) {
    group('app_restful_api_put_objects_by_id', () => {
      const url = `${BASE_URL}/objects/${encodeURIComponent(objectId)}`;
      const res = send('app_restful_api_put_objects_by_id', 'PUT', url, JSON.stringify(payload('app_restful_api_put_objects_by_id')), { 'Content-Type': `application/json` }, [200, 201, 204]);
    });
    sleep(1);
  }

  if (objectId) {
    group('app_restful_api_delete_objects_by_id', () => {
      const url = `${BASE_URL}/objects/${encodeURIComponent(objectId)}`;
      const res = send('app_restful_api_delete_objects_by_id', 'DELETE', url, null, {}, [200, 202, 204]);
    });
    sleep(1);
  }
}
