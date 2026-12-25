---
name: analyze-logs
description: Analyze large logs by digesting them first (grouped errors, counts).
---
# /analyze-logs
Never open or paste a large log. Step 1: run log_digest (k6-toolkit MCP) or a grep/aggregate script to get grouped patterns with counts.
Step 2: analyze only those groups; fetch extra lines for one pattern only if needed (use line numbers, max 30 lines).
Output: top causes ranked by count, likely root cause, evidence line refs, next step. Max ~250 words.
