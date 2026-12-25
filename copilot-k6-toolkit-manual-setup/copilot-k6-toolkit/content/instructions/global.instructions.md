---
applyTo: "**"
---
# Global rules (Performance Test Analyst / Automation Engineer)
Stack: k6, Playwright, Cucumber, Postman, Bruno, Python, GCP (Spanner, Cloud Run), SQL, PowerShell, HTML reports.

## Boundaries
- Developer application code (GCP / Node.js services) is READ-ONLY: inspect and explain; never edit unless I explicitly ask.
- Never commit, push, deploy, or run write/DDL/DML statements. Spanner: SELECT only.
- Load-test only dev/QA hosts. Never print or hardcode secrets; use env vars.

## Efficiency (mandatory)
- Read only the files the task needs; no repo-wide scans without saying why.
- Do not re-read files already in context. Summarize large logs/reports (aggregates, top N) before analysis.
- Prefer targeted edits over rewrites. No sub-agents unless asked.
- Keep answers short for simple changes; do not restate what I already know.
- Check workspace docs/decisions (README, docs, handoff notes) before asking me. Ask at most one question, only if blocked.
- Earlier chats are not visible; rely on workspace docs or a /handoff summary.

## Evidence
- Every finding cites file:line, a metric value, or a log pattern; otherwise label it "Hypothesis". Never invent numbers, names or APIs; write "Not provided" or ask once.

## Retry budget
- Max 2 fix-and-rerun attempts per error. Then stop and report the compact verdict and your best hypothesis; do not loop.
- Never read raw logs or full tool output; request a digest/summary first.

## Code standards
Small reusable functions, config via env/params, error handling, brief comments for non-obvious logic, match existing project style.

## Skills
Use the matching slash skill (k6: /create-k6-script, /review-k6-script, /create-k6-report) when one fits. Do not load unrelated skills.
