## Overall Score
Score: 20/100 - Band: Poor

## Category Scores
| Category | Score | Max |
|---|---|---|
| Scaffold & Structure | 0 | 30 |
| Framework Enforcement | 8 | 40 |
| Profiles & Scenarios | 0 | 15 |
| Data & Hygiene | 12 | 15 |

## Findings by Severity

**Critical**
- File+line: scripts/legacy_style.js:L1
  - Rule violated: B2 - SLA via resolveSLA + enforced
  - Why it matters: resolveSLA({apis: APIS, fallbackPath}) and throw on missing SLA entry required
  - Fix: const SLA_JSON = resolveSLA({ apis: APIS, fallbackPath: ... }); then APIS.forEach(api => { if (!SLA_JSON[api]) throw new Error(...) });
- File+line: scripts/legacy_style.js:L111
  - Rule violated: B3 - All HTTP via createRequestHandler
  - Why it matters: direct http.* usage
  - Fix: const REQUEST_TIMEOUT_SECONDS = resolveRequestTimeoutSeconds(__ENV.<SVC>_REQUEST_TIMEOUT_SECONDS); const sendRequest = createRequestHandler({ sla: SLA_JSON, timeoutSeconds: REQUEST_TIMEOUT_SECONDS }); use sendRequest() for every request; remove direct http.*

**High**
- File+line: scripts/legacy_style.js:L1
  - Rule violated: A1 - Banner comment
  - Why it matters: banner must contain Script, API(s), Generated, ENV VARS
  - Fix: Add a top banner with: Script purpose, API(s) list, Generated date (YYYY-MM-DD), ENV VARS section.
- File+line: scripts/legacy_style.js:L1
  - Rule violated: A2 - Section ordering
  - Why it matters: missing or out-of-order section(s): metrics, config, env, flow, summary
  - Fix: Reorder sections: Banner -> imports -> custom metrics export -> DATA -> CONFIGURATION -> ENV & BASE URL -> TEST FLOW -> SUMMARY.
- File+line: scripts/legacy_style.js:L1
  - Rule violated: A3 - Import ordering
  - Why it matters: need k6 -> k6/execution -> load-profiles -> performance-framework, in that order
  - Fix: Import order: 'k6' -> 'k6/execution' -> load-profiles.js -> performance-framework.js.
- File+line: scripts/legacy_style.js:L1
  - Rule violated: A4 - SLA fallbackPath via import.meta.resolve
  - Why it matters: fallbackPath must use import.meta.resolve('...')
  - Fix: fallbackPath: import.meta.resolve('<relative>/config/<service>_sla.json')
- File+line: scripts/legacy_style.js:L1
  - Rule violated: A5 - handleSummary exact
  - Why it matters: handleSummary must be exactly the wrapper call
  - Fix: export function handleSummary(data) { return handleSummaryWrapper(data, SLA_JSON); }
- File+line: scripts/legacy_style.js:L1
  - Rule violated: B4 - buildOptions fields
  - Why it matters: buildOptions needs apis, scenarios, sla, requestPolicy
  - Fix: export const options = buildOptions({ apis: APIS, scenarios: SCENARIOS, sla: SLA_JSON, requestPolicy: {...} });
- File+line: scripts/legacy_style.js:L1
  - Rule violated: C2 - Full profile set
  - Why it matters: missing cases: ['smoke', 'warmup', 'load', 'stress', 'extreme_stress', 'spike']
  - Fix: selectScenarios must handle: smoke, warmup, load, stress, extreme_stress, spike.

**Medium**
- File+line: scripts/legacy_style.js:L1
  - Rule violated: B5 - requestPolicy coherent
  - Why it matters: requestsPerIteration=? (actual 0), thinkTimeSeconds=? (actual 1)
  - Fix: requestPolicy: { timeoutSeconds: REQUEST_TIMEOUT_SECONDS, requestsPerIteration: <count of sendRequest calls>, thinkTimeSeconds: <sum of sleeps> }
- File+line: scripts/legacy_style.js:L1
  - Rule violated: B6 - Custom metrics export
  - Why it matters: export { httpErrorRate, slowResponses, requestElapsed } missing
  - Fix: export { httpErrorRate, slowResponses, requestElapsed } from '<framework path>';
- File+line: scripts/legacy_style.js:L1
  - Rule violated: C1 - Service-specific profile env var
  - Why it matters: profile env var must be <SERVICE>_TEST_PROFILE
  - Fix: Use __ENV.<SERVICE>_TEST_PROFILE (service-specific), not TEST_PROFILE.
- File+line: scripts/legacy_style.js:L1
  - Rule violated: C3 - Smoke scenario
  - Why it matters: smoke scenario deviates
  - Fix: smoke: executor 'per-vu-iterations', vus: 1, iterations: 1, tags: { test_type: 'smoke' }

**Low**
- File+line: scripts/legacy_style.js:L1
  - Rule violated: D3 - Base URL normalisation
  - Why it matters: strip protocol + trailing slash and throw if base host missing
  - Fix: Strip protocol (.replace(/^https?:\/\//i,'')) and trailing slashes; throw if the base host env var is missing.

## Patch Plan (to reach >= 85)
1. [B3] const REQUEST_TIMEOUT_SECONDS = resolveRequestTimeoutSeconds(__ENV.<SVC>_REQUEST_TIMEOUT_SECONDS); const sendRequest = createRequestHandler({ sla: SLA_JSON, timeoutSeconds: REQUEST_TIMEOUT_SECONDS }); use sendRequest() for every request; remove direct http.*
2. [B2] const SLA_JSON = resolveSLA({ apis: APIS, fallbackPath: ... }); then APIS.forEach(api => { if (!SLA_JSON[api]) throw new Error(...) });
3. [A1] Add a top banner with: Script purpose, API(s) list, Generated date (YYYY-MM-DD), ENV VARS section.
4. [A2] Reorder sections: Banner -> imports -> custom metrics export -> DATA -> CONFIGURATION -> ENV & BASE URL -> TEST FLOW -> SUMMARY.
5. [A3] Import order: 'k6' -> 'k6/execution' -> load-profiles.js -> performance-framework.js.
6. [A4] fallbackPath: import.meta.resolve('<relative>/config/<service>_sla.json')
7. [A5] export function handleSummary(data) { return handleSummaryWrapper(data, SLA_JSON); }
8. [B4] export const options = buildOptions({ apis: APIS, scenarios: SCENARIOS, sla: SLA_JSON, requestPolicy: {...} });
9. [C2] selectScenarios must handle: smoke, warmup, load, stress, extreme_stress, spike.
10. [C1] Use __ENV.<SERVICE>_TEST_PROFILE (service-specific), not TEST_PROFILE.
11. [B5] requestPolicy: { timeoutSeconds: REQUEST_TIMEOUT_SECONDS, requestsPerIteration: <count of sendRequest calls>, thinkTimeSeconds: <sum of sleeps> }
12. [B6] export { httpErrorRate, slowResponses, requestElapsed } from '<framework path>';
13. [C3] smoke: executor 'per-vu-iterations', vus: 1, iterations: 1, tags: { test_type: 'smoke' }
14. [D3] Strip protocol (.replace(/^https?:\/\//i,'')) and trailing slashes; throw if the base host env var is missing.

## Fast Wins
- [B3] +10 pts: const REQUEST_TIMEOUT_SECONDS = resolveRequestTimeoutSeconds(__ENV.<SVC>_REQUEST_TIMEOUT_SECONDS); const sendRequest = createRequestHandler({ sla: SLA_JSON, timeoutSeconds: REQUEST_TIMEOUT_SECONDS }); use sendRequest() for every request; remove direct http.*
- [B2] +8 pts: const SLA_JSON = resolveSLA({ apis: APIS, fallbackPath: ... }); then APIS.forEach(api => { if (!SLA_JSON[api]) throw new Error(...) });

## Acceptance Gate
FAIL
First fixes required: B3, B2, A1

_Static review: framework exports and reference-script parity are not verified here._