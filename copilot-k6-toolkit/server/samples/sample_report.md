> **SYNTHETIC SAMPLE** - generated from fake data to show the format only. Not a real test result.

# k6 Performance Report

## 1. Executive Summary
- Overall verdict: **FAIL**
- Profile tested: load (SYNTHETIC DATA) | duration: 9m 59s
- Total requests: 600 | overall error rate: 0.33%
- Risk: shop_web_post_cart - p99 1241ms > 900ms

## 2. Test Configuration
- Script: samples/sample_generated_script.js
- Environment: qa
- Profile: load (SYNTHETIC DATA)
- Transactions (APIS[]): 3
- SLA file: /tmp/sla.json

## 3. Results Overview (Global)
| Metric | Value |
|---|---|
| iterations | 600 |
| http_reqs | 600 |
| http_req_failed | 0.33% |
| checks pass rate | 99.67% |
| p95 duration (ms) | 391 |
| p99 duration (ms) | 1164 |
| data sent / received (MB) | 0.0 / 0.0 |

## 4. Results by Transaction
| Transaction | Count | Error % | p90 | p95 | p99 | SLA | Notes |
|---|---|---|---|---|---|---|---|
| shop_web_get_root | 200 | 0.00 | 228 | 237 | 264 | PASS |  |
| shop_web_post_cart | 200 | 1.00 | 414 | 444 | 1241 | FAIL |  |
| shop_web_get_items | 200 | 0.00 | 175 | 182 | 208 | PASS |  |

## 5. SLA Compliance Detail
- **shop_web_get_root**: thresholds [p90<=300ms, p95<=400ms, p99<=600ms, error<=100.00%]; observed p90/p95/p99 = 228/237/264 ms, error 0.00%; PASS - within all known thresholds
- **shop_web_post_cart**: thresholds [p95<=500ms, p99<=900ms, error<=50.00%]; observed p90/p95/p99 = 414/444/1241 ms, error 1.00%; FAIL - p99 1241ms > 900ms
- **shop_web_get_items**: thresholds [p95<=300ms, p99<=500ms, error<=100.00%]; observed p90/p95/p99 = 175/182/208 ms, error 0.00%; PASS - within all known thresholds

## 6. Failures & Diagnostics
- Failing check: shop_web_post_cart status x2
- Status 500 on shop_web_post_cart: 2
- Timeouts / data exhaustion: Not provided (needs framework log output)

## 7. Recommendations (data-backed)
- shop_web_post_cart: p99 1241ms > 900ms - investigate backend latency / capacity for this transaction.

## 8. Appendix
- Inputs: points=/tmp/points.json, script=samples/sample_generated_script.js, sla=/tmp/sla.json
- Assumptions: per-transaction metrics read from the `name` tag; SLA keys matched by name (p90/p95/p99, *err*/*fail*); error values >1 treated as percent.
