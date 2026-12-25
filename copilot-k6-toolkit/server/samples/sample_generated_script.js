// ==================================================
// Script: shop/web - shop_web_get_root, shop_web_post_cart, shop_web_get_items
// API(s):
//   - shop_web_get_root
//   - shop_web_post_cart
//   - shop_web_get_items
// Generated: 2026-12-20
// ENV VARS:
//   - WEB_TEST_PROFILE: smoke | warmup | load | stress | extreme_stress | spike (default warmup)
//   - BASE_WEB_URL: target host (protocol and trailing slash are stripped)
//   - WEB_REQUEST_TIMEOUT_SECONDS: optional request timeout
//   - WEB_AUTHORIZATION: full value of the Authorization header
// ==================================================
import { check, group } from 'k6';
import exec from 'k6/execution';

import { loadProfile, stressProfile, spikeProfile, warmupProfile } from '../../config/profiles/load-profiles.js';

import {
  createRequestHandler,
  resolveRequestTimeoutSeconds,
  buildOptions,
  handleSummaryWrapper,
  resolveSLA,
} from '../../../../common-functionalities-k6/performance-framework.js';

// — Custom Metrics —
export { httpErrorRate, slowResponses, requestElapsed } from '../../../../common-functionalities-k6/performance-framework.js';

// ==================================================
// CONFIGURATION
// ==================================================

const APIS = [
  'shop_web_get_root',
  'shop_web_post_cart',
  'shop_web_get_items',
];

const SLA_JSON = resolveSLA({
  apis: APIS,
  fallbackPath: import.meta.resolve('../../config/web_sla.json'),
});
APIS.forEach((api) => {
  if (!SLA_JSON[api]) {
    throw new Error(`Missing SLA for ${api}. Check SLA_FILE or web_sla.json`);
  }
});

const TEST_PROFILE = __ENV.WEB_TEST_PROFILE || 'warmup';

function selectScenarios(profile) {
  switch (profile) {
    case 'smoke':
      return {
        smoke_test: {
          executor: 'per-vu-iterations',
          vus: 1,
          iterations: 1,
          tags: { test_type: 'smoke' },
        },
      };
    case 'warmup':
      return warmupProfile();
    case 'load':
      return loadProfile({
        warmupStartRate: 1,
        warmupTargetRate: 4,
        loadRate: 20,
        warmupDuration: '2m',
        loadDuration: '10m',
        warmupVUs: [40, 100],
        loadVUs: [100, 500],
        enableDataOffsets: true,
      });
    case 'stress':
      return stressProfile({
        warmupRate: 4,
        warmupDuration: '2m',
        levels: [4, 8, 12, 20, 32, 50, 100],
        rampDuration: ['2m', '2m', '2m', '2m', '2m', '2m', '2m'],
        holdDuration: ['15m', '10m', '10m', '10m', '10m', '10m', '10m'],
        vuPreFactor: 12,
        vuMaxFactor: 20,
        vuMaxCap: 600,
        enableDataOffsets: true,
      });
    case 'extreme_stress':
      return stressProfile({
        warmupRate: 10,
        warmupDuration: '2m',
        levels: [20, 50, 100],
        rampDuration: ['2m', '3m', '3m'],
        holdDuration: ['15m', '10m', '10m'],
        vuPreFactor: 12,
        vuMaxFactor: 20,
        vuMaxCap: 200,
        enableDataOffsets: true,
      });
    case 'spike':
      return spikeProfile({
        warmupRate: 4,
        warmupDuration: '2m',
        baseRate: 4,
        baseDuration: '10m',
        spikeRamp: '30s',
        spikes: [
          { rate: 6, duration: '1m' },
          { rate: 10, duration: '1m' },
          { rate: 15, duration: '1m' },
          { rate: 30, duration: '1m' },
          { rate: 40, duration: '3m' },
        ],
        vuPreFactor: 12,
        vuMaxFactor: 20,
        vuMaxCap: 200,
        enableDataOffsets: true,
      });
    default:
      throw new Error(
        `Unsupported WEB_TEST_PROFILE "${profile}". Use smoke, warmup, load, stress, extreme_stress, or spike`
      );
  }
}

const SCENARIOS = selectScenarios(TEST_PROFILE);
const REQUEST_TIMEOUT_SECONDS = resolveRequestTimeoutSeconds(__ENV.WEB_REQUEST_TIMEOUT_SECONDS);
const sendRequest = createRequestHandler({ sla: SLA_JSON, timeoutSeconds: REQUEST_TIMEOUT_SECONDS });

export const options = buildOptions({
  apis: APIS,
  scenarios: SCENARIOS,
  sla: SLA_JSON,
  requestPolicy: { timeoutSeconds: REQUEST_TIMEOUT_SECONDS, requestsPerIteration: 3, thinkTimeSeconds: 0 },
});

// ==================================================
// ENV & BASE URL
// ==================================================

const BASE_HOST = (__ENV.BASE_WEB_URL || '')
  .trim()
  .replace(/^https?:\/\//i, '')
  .replace(/\/+$/, '');
if (!BASE_HOST) {
  throw new Error('BASE_WEB_URL is required');
}
const BASE_URL = `https://${BASE_HOST}`;
const AUTHORIZATION = __ENV.WEB_AUTHORIZATION;
if (!AUTHORIZATION) throw new Error('WEB_AUTHORIZATION is required');

// ==================================================
// TEST FLOW
// ==================================================

export default function () {
  group('shop_web_get_root', () => {
    const url = `${BASE_URL}/`;
    const headers = { 'Accept': `*/*`, 'Authorization': AUTHORIZATION };
    const res = sendRequest('GET', url, { headers, name: 'shop_web_get_root' });

    check(
      res,
      {
        'shop_web_get_root status': (r) => r.status === 200,
      },
      { name: 'shop_web_get_root', phase: exec.scenario.name }
    );
  });

  group('shop_web_post_cart', () => {
    const url = `${BASE_URL}/api/v1/cart`;
    const headers = { 'Accept': `*/*`, 'Authorization': AUTHORIZATION };
    // TODO: parameterise recorded values from CSV/env
    const body = JSON.stringify({
      "sku": "A1",
      "qty": 2
    });
    const res = sendRequest('POST', url, { headers, body, name: 'shop_web_post_cart' });

    check(
      res,
      {
        'shop_web_post_cart status': (r) => r.status === 200,
      },
      { name: 'shop_web_post_cart', phase: exec.scenario.name }
    );
  });

  group('shop_web_get_items', () => {
    const url = `${BASE_URL}/api/v1/cart/items/998`;
    const headers = { 'Accept': `*/*`, 'Authorization': AUTHORIZATION };
    const res = sendRequest('GET', url, { headers, name: 'shop_web_get_items' });

    check(
      res,
      {
        'shop_web_get_items status': (r) => r.status === 200,
      },
      { name: 'shop_web_get_items', phase: exec.scenario.name }
    );
  });
}

// ==================================================
// SUMMARY
// ==================================================

export function handleSummary(data) {
  return handleSummaryWrapper(data, SLA_JSON);
}
