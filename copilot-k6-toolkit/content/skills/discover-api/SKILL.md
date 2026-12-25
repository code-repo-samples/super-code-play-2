---
name: discover-api
description: Discover API behaviour from developer GCP/Node.js source: endpoints, auth, payloads, dependencies.
---
# /discover-api
Read-only. Locate route definitions first (grep), then controllers/middleware/validation for those routes only.
Output one compact table: method | path | auth | request payload | response | downstream deps (Spanner, Pub/Sub, APIs) | file:line.
List unknowns separately. Do not edit the dev repo or add files to it.
Suggest next step: /create-k6 or /postman-bruno.
