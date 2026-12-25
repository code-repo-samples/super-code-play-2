// ============================================================================
// Script: api/restful_api_dev - generated from 3 API operation(s)
// Generation mode: native (standalone k6; no shared framework files required)
// API transactions:
//   - api_restful_api_dev_post_objects
//   - api_restful_api_dev_put_objects
//   - api_restful_api_dev_delete_objects
// Generated: 2026-12-25
// ENV VARS:
//   - TEST_PROFILE: smoke | warmup | load | stress | extreme_stress | spike (default smoke)
//   - TARGET_ITERATIONS_PER_SECOND: business-flow iteration rate; default 10 (tune for your test)
//   - TEST_DURATION: load duration; default 5m
//   - PREALLOCATED_VUS / MAX_VUS: arrival-rate generator capacity (defaults 20 / 100)
//   - REQUEST_TIMEOUT_SECONDS: optional request timeout in seconds; default 30
//   - BASE_RESTFUL_API_DEV_URL: approved target base URL (protocol optional)
// SLA: no latency/error thresholds are invented; add approved SLA thresholds before performance acceptance.
// ============================================================================

import { check, group, sleep } from 'k6';
import http from 'k6/http';
import { Rate, Trend } from 'k6/metrics';

const transactionDuration = new Trend('transaction_duration', true);
const transactionErrors = new Rate('transaction_errors');
const REQUEST_TIMEOUT = `${__ENV.REQUEST_TIMEOUT_SECONDS || 30}s`;

function selectScenarios() {
  const profile = (__ENV.TEST_PROFILE || 'smoke').toLowerCase();
  const targetRate = Math.max(1, Math.floor(Number(__ENV.TARGET_ITERATIONS_PER_SECOND || 10)));
  const duration = __ENV.TEST_DURATION || '5m';
  const warmupDuration = __ENV.WARMUP_DURATION || '1m';
  const preAllocatedVUs = Math.max(1, Number(__ENV.PREALLOCATED_VUS || 20));
  const maxVUs = Math.max(preAllocatedVUs, Number(__ENV.MAX_VUS || 100));
  const arrival = (executor, rate, stages) => ({
    executor,
    startRate: rate,
    timeUnit: '1s',
    stages,
    preAllocatedVUs,
    maxVUs,
    gracefulStop: '30s',
  });
  switch (profile) {
    case 'smoke':
      return { smoke: { executor: 'per-vu-iterations', vus: 1, iterations: 1, maxDuration: '2m', tags: { test_type: 'smoke' } } };
    case 'warmup':
      return { warmup: { executor: 'constant-arrival-rate', rate: Math.max(1, Math.round(targetRate * 0.25)), timeUnit: '1s', duration: warmupDuration, preAllocatedVUs, maxVUs } };
    case 'load':
      return { load: { executor: 'constant-arrival-rate', rate: targetRate, timeUnit: '1s', duration, preAllocatedVUs, maxVUs } };
    case 'stress':
      return { stress: arrival('ramping-arrival-rate', targetRate, [{ target: targetRate * 2, duration: '2m' }, { target: targetRate * 3, duration: '2m' }]) };
    case 'extreme_stress':
      return { extreme_stress: arrival('ramping-arrival-rate', targetRate, [{ target: targetRate * 2, duration: '2m' }, { target: targetRate * 3, duration: '2m' }, { target: targetRate * 4, duration: '2m' }]) };
    case 'spike':
      return { spike: arrival('ramping-arrival-rate', targetRate, [{ target: targetRate, duration: '2m' }, { target: targetRate * 5, duration: '10s' }, { target: targetRate, duration: '2m' }]) };
    default:
      throw new Error(`Unsupported TEST_PROFILE "${profile}". Use smoke, warmup, load, stress, extreme_stress, or spike.`);
  }
}

export const options = {
  scenarios: selectScenarios(),
  // Functional correctness only: fail the run if any response/correlation check fails.
  // Add approved latency and transaction-error thresholds here; none are invented.
  thresholds: { checks: ['rate==1'] },
};

// API transaction registry (single source of truth for generated transaction names).
const APIS = ["api_restful_api_dev_post_objects","api_restful_api_dev_put_objects","api_restful_api_dev_delete_objects"];

// ENV & BASE URLS
const BASE_RESTFUL_API_DEV_URL_RAW = (__ENV.BASE_RESTFUL_API_DEV_URL || '').trim().replace(/\/+$/, '');
if (!BASE_RESTFUL_API_DEV_URL_RAW) throw new Error('BASE_RESTFUL_API_DEV_URL is required');
const BASE_RESTFUL_API_DEV_URL_NORMALIZED = /^https?:\/\//i.test(BASE_RESTFUL_API_DEV_URL_RAW) ? BASE_RESTFUL_API_DEV_URL_RAW : `https://${BASE_RESTFUL_API_DEV_URL_RAW}`;

// TEST FLOW
export default function () {
  let flowOk = true;
  let id = ''; 

  group("api_restful_api_dev_post_objects", () => {
    const request1Started = Date.now();
    const request1Url = `${BASE_RESTFUL_API_DEV_URL_NORMALIZED}/objects`;
    const request1 = http.request("POST", request1Url, JSON.stringify({
  "name": "Apple MacBook Pro 16",
  "data": {
    "year": 2019,
    "price": 1849.99,
    "CPU model": "Intel Core i9",
    "Hard disk size": "1 TB"
  }
}), {
      headers: { "Content-Type": "application/json" },
      tags: { name: "api_restful_api_dev_post_objects", transaction: "api_restful_api_dev_post_objects" },
      timeout: REQUEST_TIMEOUT,
    });
    const request1Ok = check(request1, {
      "api_restful_api_dev_post_objects status": (r) => r.status >= 200 && r.status < 300,
    });
    transactionDuration.add(Date.now() - request1Started, { transaction: "api_restful_api_dev_post_objects" });
    transactionErrors.add(!request1Ok, { transaction: "api_restful_api_dev_post_objects" });
    if (!request1Ok) flowOk = false;
    let responseJson = null;
    try { responseJson = request1.json(); } catch (_) { responseJson = null; }
    id = responseJson && responseJson["id"] != null ? String(responseJson["id"]) : '';
    const idOk = check(id, { "api_restful_api_dev_post_objects extracted id": (value) => value.length > 0 });
    transactionErrors.add(!idOk, { transaction: "api_restful_api_dev_post_objects_correlation" });
    if (!idOk) flowOk = false;
  });
  if (!flowOk) return;

  group("api_restful_api_dev_put_objects", () => {
    if (!id) {
      transactionErrors.add(true, { transaction: "api_restful_api_dev_put_objects" });
      check(null, { "api_restful_api_dev_put_objects correlation available": () => false });
      flowOk = false;
      return;
    }
    const request2Started = Date.now();
    const request2Url = `${BASE_RESTFUL_API_DEV_URL_NORMALIZED}/objects/${encodeURIComponent(id)}`;
    const request2 = http.request("PUT", request2Url, JSON.stringify({
  "name": "Apple MacBook Pro 16",
  "data": {
    "year": 2019,
    "price": 2049.99,
    "CPU model": "Intel Core i9",
    "Hard disk size": "1 TB",
    "color": "silver"
  }
}), {
      headers: { "Content-Type": "application/json" },
      tags: { name: "api_restful_api_dev_put_objects", transaction: "api_restful_api_dev_put_objects" },
      timeout: REQUEST_TIMEOUT,
    });
    const request2Ok = check(request2, {
      "api_restful_api_dev_put_objects status": (r) => r.status >= 200 && r.status < 300,
    });
    transactionDuration.add(Date.now() - request2Started, { transaction: "api_restful_api_dev_put_objects" });
    transactionErrors.add(!request2Ok, { transaction: "api_restful_api_dev_put_objects" });
    if (!request2Ok) flowOk = false;
  });
  if (!flowOk) return;

  group("api_restful_api_dev_delete_objects", () => {
    if (!id) {
      transactionErrors.add(true, { transaction: "api_restful_api_dev_delete_objects" });
      check(null, { "api_restful_api_dev_delete_objects correlation available": () => false });
      flowOk = false;
      return;
    }
    const request3Started = Date.now();
    const request3Url = `${BASE_RESTFUL_API_DEV_URL_NORMALIZED}/objects/${encodeURIComponent(id)}`;
    const request3 = http.request("DELETE", request3Url, null, {
      headers: {  },
      tags: { name: "api_restful_api_dev_delete_objects", transaction: "api_restful_api_dev_delete_objects" },
      timeout: REQUEST_TIMEOUT,
    });
    const request3Ok = check(request3, {
      "api_restful_api_dev_delete_objects status": (r) => r.status >= 200 && r.status < 300,
    });
    transactionDuration.add(Date.now() - request3Started, { transaction: "api_restful_api_dev_delete_objects" });
    transactionErrors.add(!request3Ok, { transaction: "api_restful_api_dev_delete_objects" });
    if (!request3Ok) flowOk = false;
  });
  if (!flowOk) return;
}

// SUMMARY
export function handleSummary(data) {
  const summary = JSON.stringify(data, null, 2);
  return { 'stdout': summary };
}
