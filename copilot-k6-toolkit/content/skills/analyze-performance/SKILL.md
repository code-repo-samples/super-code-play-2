---
name: analyze-performance
description: Analyze k6 results: percentiles, errors, throughput, bottlenecks, run comparison.
---
# /analyze-performance
Input: summary/points/report path. Never read raw points; use analyze_results / compare_runs (or aggregate with a script).
Output: verdict vs thresholds; per-transaction p95/p99/error% table; throughput; ranked bottleneck hypotheses with evidence; next actions.
Max ~300 words plus one table.
