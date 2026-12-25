---
applyTo: "**/*k6*/**,**/k6/**,**/*perf*/**,**/*load*/**,**/*.k6.js"
---
# Performance testing
- Native k6 JavaScript; reuse helpers from the team framework file instead of duplicating them.
- Every script: thresholds (p95, error rate), named transactions, env-driven baseUrl/credentials, checks, think time, profiles (smoke/load/stress).
- No console.log in iterations, no hardcoded tokens or hosts.
- Analysis: report p50/p95/p99, error rate, throughput, threshold pass/fail; correlate with backend evidence; rank bottleneck hypotheses with evidence. Use compact tables.
