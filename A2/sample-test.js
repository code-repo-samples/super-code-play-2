import http from 'k6/http';
import { check } from 'k6';

const BASE_URL = __ENV.BASE_URL;
if (!BASE_URL) throw new Error('BASE_URL is empty: add the <PREFIX>_BASE_URL repository variable');

const RUNNERS = Number(__ENV.RUNNERS || 4);
const RATE = Math.max(1, Math.round(Number(__ENV.TOTAL_RATE || 40) / RUNNERS)); // this runner's share
const RAMP = __ENV.RAMP_DURATION || '1m';
const LOAD = __ENV.LOAD_DURATION || '8m';
const SLA = JSON.parse(open('./sla.json'));

const secs = (d) => [...d.matchAll(/(\d+)(h|m|s)/g)].reduce((t, [, n, u]) => t + n * { h: 3600, m: 60, s: 1 }[u], 0);
const vus = { preAllocatedVUs: RATE * 2, maxVUs: RATE * 10 };

// kept in its own constant: k6 empties options.scenarios before handleSummary runs
const SCENARIOS = {
  warmup: { executor: 'ramping-arrival-rate', startRate: 1, timeUnit: '1s', stages: [{ duration: RAMP, target: RATE }], ...vus },
  load: { executor: 'constant-arrival-rate', rate: RATE, timeUnit: '1s', duration: LOAD, startTime: RAMP, ...vus },
  rampdown: { executor: 'ramping-arrival-rate', startRate: RATE, timeUnit: '1s', stages: [{ duration: RAMP, target: 0 }], startTime: `${secs(RAMP) + secs(LOAD)}s`, ...vus },
};

// a copy, so k6 cannot change the original
export const options = { discardResponseBodies: true, scenarios: JSON.parse(JSON.stringify(SCENARIOS)) };

export default function () {
  const headers = __ENV.API_TOKEN ? { Authorization: `Bearer ${__ENV.API_TOKEN}` } : {};
  // "name" groups requests in the report: keep it fixed, without IDs
  const res = http.get(`${BASE_URL}/`, { headers, tags: { name: 'get_home' } });
  check(res, { 'status is 200': (r) => r.status === 200 });
}

// The report reads run details, target rates and SLAs from this file
export function handleSummary() {
  return {
    [__ENV.SUMMARY_JSON || 'results-summary.json']: JSON.stringify({
      metrics: {},
      runId: __ENV.RUN_ID, workerId: __ENV.WORKER_ID, workflow: __ENV.APP_NAME || 'k6 test',
      environment: __ENV.ENVIRONMENT, workloadType: __ENV.WORKLOAD, timeZone: 'America/New_York',
      reporting: { appName: __ENV.APP_NAME, title: `${__ENV.APP_NAME || 'k6'} performance report` },
      sla: SLA, options: { scenarios: SCENARIOS },
    }),
  };
}
