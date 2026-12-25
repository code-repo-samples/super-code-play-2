---
applyTo: "**/src/**,**/routes/**,**/controllers/**,**/services/**,**/server/**,**/api/**,**/Dockerfile,**/cloudbuild*.y*ml,**/package.json"
---
# Developer code analysis (GCP / Node.js) - separate from test work
- Strictly read-only. Do not edit, refactor, add tests, or add files in developer repos.
- Start from entry points (routes/controllers/middleware); follow only the imports needed.
- Capture: method + path, auth, request/response payloads, validation, downstream calls (Spanner, Pub/Sub, other APIs), config/env vars.
- Report facts with file:line references; mark unknowns instead of guessing.
- Put any generated test assets (k6, Postman, etc.) in the test repo or workspace, never in the dev repo.
