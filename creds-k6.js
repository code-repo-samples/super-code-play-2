
import http from 'k6/http';
import { check, fail } from 'k6';
import { Counter } from 'k6/metrics';

// ----------------------------------------------------
// 1. Load configuration.
// ----------------------------------------------------

const BASE_URL = __ENV.BASE_URL;
const HASH_HEADER = __ENV.HASH_HEADER || 'X-Hash-Id';
const HASH_QUERY_PARAM = __ENV.HASH_QUERY_PARAM || 'hashId';

// All environments provide credentials using the same
// K6_API_KEYS JSON-array environment variable.
const API_KEYS = JSON.parse(__ENV.K6_API_KEYS || '[]');

if (!BASE_URL) {
  throw new Error('BASE_URL is required');
}

if (!Array.isArray(API_KEYS) || API_KEYS.length === 0) {
  throw new Error('K6_API_KEYS must contain a non-empty JSON array');
}

if (API_KEYS.some((key) => typeof key !== 'string' || !key.trim())) {
  throw new Error('Every API key must be a non-empty string');
}

// ----------------------------------------------------
// 2. Test configuration.
// ----------------------------------------------------

export const options = {
  scenarios: {
    seven_api_test: {
      executor: 'constant-vus',
      vus: API_KEYS.length,
      duration: '10m',
    },
  },

  thresholds: {
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<1000'],
  },
};

// ----------------------------------------------------
// 3. Custom metrics.
// ----------------------------------------------------

const completedJourneys = new Counter('completed_journeys');
const failedJourneys = new Counter('failed_journeys');

// ----------------------------------------------------
// 4. Define the seven API calls.
// ----------------------------------------------------

const API_STEPS = [
  { name: 'API_1', method: 'GET', path: '/api/1', body: null },
  { name: 'API_2', method: 'GET', path: '/api/2', body: null },
  { name: 'API_3', method: 'GET', path: '/api/3', body: null },
  { name: 'API_4', method: 'GET', path: '/api/4', body: null },
  { name: 'API_5', method: 'GET', path: '/api/5', body: null },
  { name: 'API_6', method: 'GET', path: '/api/6', body: null },
  { name: 'API_7', method: 'GET', path: '/api/7', body: null },
];

// ----------------------------------------------------
// 5. Add the correlation hash to the query string.
// ----------------------------------------------------

function addHashParameter(path, hashId) {
  /**
   * Adds the correlation hash to an API endpoint.
   *
   * Args:
   *   path: API endpoint path.
   *   hashId: Correlation hash returned by API 1.
   *
   * Returns:
   *   Endpoint path containing the encoded hash parameter.
   */
  const separator = path.includes('?') ? '&' : '?';

  return `${path}${separator}${HASH_QUERY_PARAM}=${encodeURIComponent(hashId)}`;
}

// ----------------------------------------------------
// 6. Execute the seven-API journey.
// ----------------------------------------------------

export default function () {
  // Each VU receives one API key, consistently across iterations.
  const apiKey = API_KEYS[__VU - 1];

  if (!apiKey) {
    fail(`No API key configured for VU ${__VU}`);
  }

  const headers = {
    'X-API-Key': apiKey,
    'Content-Type': 'application/json',
  };

  // Each iteration has its own correlation hash.
  let hashId = null;

  for (let i = 0; i < API_STEPS.length; i++) {
    const step = API_STEPS[i];

    // API 1 starts the journey.
    // APIs 2-7 receive the hash returned by API 1.
    const path = i === 0
      ? step.path
      : addHashParameter(step.path, hashId);

    const response = http.request(
      step.method,
      `${BASE_URL}${path}`,
      step.body === null ? null : JSON.stringify(step.body),
      {
        headers,
        tags: { api: step.name },
      }
    );

    const successful = check(response, {
      [`${step.name} returned HTTP 2xx`]: (r) =>
        r.status >= 200 && r.status < 300,
    });

    if (!successful) {
      failedJourneys.add(1);
      console.error(`${step.name} failed with HTTP ${response.status}`);
      break;
    }

    // Retrieve the correlation hash from API 1.
    if (i === 0) {
      hashId = response.headers[HASH_HEADER];

      if (!hashId) {
        failedJourneys.add(1);
        console.error(`Missing ${HASH_HEADER} response header`);
        break;
      }
    }

    // Count only journeys that successfully complete all seven APIs.
    if (i === API_STEPS.length - 1) {
      completedJourneys.add(1);
    }
  }
}

==============


  
name: Seven API Performance Test

on:
  workflow_dispatch:

jobs:
  performance-test:
    runs-on: ubuntu-latest
    environment: performance-test

    permissions:
      contents: read

    timeout-minutes: 20

    steps:
      - name: Checkout repository
        uses: actions/checkout@v4

      - name: Install k6
        uses: grafana/setup-k6-action@v1

      - name: Run performance test
        env:
          BASE_URL: ${{ vars.BASE_URL }}
          K6_API_KEYS: ${{ secrets.K6_API_KEYS }}

        run: |
          k6 run script.js



===================


          
Hi Team,

Before finalizing the k6 performance test design, I'd like to clarify the authentication and transaction-correlation model.

We currently have three API keys, but I want to confirm whether these represent three different users or three technical credentials associated with the application/client.

Could you please clarify the following?

1. Do the three API keys represent three distinct users, or are they application/client-level credentials?
2. Can multiple concurrent transactions or user journeys execute using the same API key?
3. When API 1 returns the hash ID in its response header, is that hash associated with the API key, the user/session, or an individual transaction?
4. If multiple concurrent transactions use the same API key, can each transaction maintain an independent hash ID without overwriting or affecting another transaction?
5. Is the hash ID returned by API 1 reused by APIs 2–7, or does each API return a new hash ID for the subsequent API?
6. Are there any concurrency limits or rate limits per API key, user, or client?
7. For our target of 10 TPS per API, can we generate concurrent requests using the same API key, or do we need additional user identities or API keys?

The reason for these questions is that we want to simulate realistic concurrent user journeys without introducing hash-correlation conflicts.

Our proposed workflow is seven sequential API calls per journey, with the hash ID used to correlate the subsequent calls.

Once we understand whether the API keys represent users or application-level credentials, we can finalize the correct VU and credential assignment strategy.

Thanks.


1. Questions about the API keys
1. Do the three API keys represent three distinct application users, or are they three credentials for the same application/client?
2. Is each API key associated with a different user identity, customer account, tenant, or service account?
3. Can multiple concurrent requests use the same API key?
4. Are the API keys interchangeable, or does each key have different permissions, access rights, or rate limits?
5. Are these three keys intended for testing only, or are they representative of production users?
2. Questions about the hash ID and correlation
These are particularly important for your seven-API workflow.
6. When API 1 returns a hash ID in its response header, is that hash unique to an individual transaction, session, or API-key identity?
7. Is the hash ID associated with the API key or user on the backend?
8. If two concurrent transactions use the same API key, can each transaction maintain its own independent hash ID?
9. Can one transaction overwrite or invalidate another transaction's hash ID?
10. Should APIs 2–7 all use the hash returned by API 1, or does each API return a new hash that must be passed to the next API?
