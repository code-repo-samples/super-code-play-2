---
name: create-k6-script
description: Create a k6 script from a curl command, URL, HAR file or Postman collection in the enterprise scaffold.
disable-model-invocation: true
---
# /create-k6-script
Input: curl text, URL, .har path (UI flows) or Postman collection path. Ask only if truly needed; domain and service are optional (sensible defaults are derived). Optional: CSV file + columns, csv_mode (random|unique|sequential), auth_mode.
If I give no naming, use the recommended convention in k6-toolkit/server/config/STANDARD.md and say which names you chose.
1. Call generate_k6_script (k6-toolkit MCP). It applies the scaffold and removes HAR static assets (keeps document/xhr/fetch).
2. Call review_script on the result; fix any finding by the smallest edit and re-review once.
3. Resolve the tool's `notes` and TODOs (parameterise recorded values, confirm body option name, external hosts).
4. Tell me which SLA entries must be added (`sla_entries_needed`) and the env vars to set.
Do not run the test unless asked. If the MCP is unavailable, follow the scaffold in the closest existing script of the same service folder.
Never print or hardcode secrets.
