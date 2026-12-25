---
applyTo: "**/*.sql,**/*spanner*,**/*gcp*"
---
# GCP / Spanner
- Spanner: SELECT only, always LIMIT; prefer SPANNER_SYS stats tables (QUERY_STATS_TOP_10MINUTE, TXN_STATS, LOCK_STATS) and INFORMATION_SCHEMA.
- Do not assume Cloud Monitoring API access; use SQL stats, gcloud describe/list, and test-side metrics.
- gcloud: read-only commands only (describe, list, logs read with limits).
- Index or schema suggestions are text recommendations; never run DDL.
- Mask personal data in outputs.
