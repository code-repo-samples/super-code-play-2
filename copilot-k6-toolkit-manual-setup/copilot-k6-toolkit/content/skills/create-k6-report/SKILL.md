---
name: create-k6-report
description: Create the standard markdown performance report from a k6 run (points JSON, script, SLA JSON).
disable-model-invocation: true
---
# /create-k6-report
Call result_summary (k6-toolkit MCP) with the run folder, script path and SLA JSON path; add profile/environment if known.
Present the verdict and open report.md. Never invent numbers: sections without data stay 'Not provided'.
If the SLA JSON or per-transaction metrics are missing, say exactly which artifact is needed.
