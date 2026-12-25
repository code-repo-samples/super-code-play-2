---
name: create-k6-script
description: Create a k6 script from a plain-language/prose API flow, curl, URL(s), HAR file or Postman collection. Uses the team framework when present, else standalone native k6.
disable-model-invocation: true
---
# /create-k6-script
Input: prose or METHOD + URL lines with JSON bodies, curl text, URL(s), a .har path or a Postman collection path. Domain and service are optional (derived). Optional: CSV file + columns, csv_mode, auth_mode, mode (auto|framework|native).

## 1. Prepare the input
- curl, URL, HAR, Postman, or METHOD/URL lines: pass it through unchanged.
- Free prose ("log in, then create an order..."): rewrite it first as one block per step (`METHOD URL`, then the JSON body; optional `expect: 201`, `extract: data.id`), show me that block, then use it.
- Never invent a URL, method, body field, credential or id. If one is missing and the flow cannot be correct without it, ask ONE short question.
- Replace any real token or password with a placeholder before writing it to a file.

## 2. Generate (first route that works)
Set the output path inside the open repo, so the framework can be detected.
- **A. MCP:** call `generate_k6_script` (k6-toolkit).
- **B. No MCP:** save the input to a temporary text file, run in the terminal, then delete the file:
  `py -3 "$env:USERPROFILE\.copilot\k6-toolkit\server\cli.py" create --file <input.txt> --out <script.js>`
  Also available: `cli.py review|validate|heal <script.js>`.
- **C. No Python or no terminal:** write the script yourself, following `native-template.js` in this skill folder exactly (same section order, APIS[] list, `send()` helper, SLA rules, profiles, id correlation). Say that it was model-written: not statically reviewed, not syntax checked.

## 3. Report
- `needs_input` in the result: ask me those questions; nothing was written.
- Framework status `NOT PRESENT`: say so first, list the missing files/exports, and offer both options (keep the native script, or add the files and regenerate). Never write imports to files that do not exist.
- Then: mode, request order, assumptions, unresolved items, env vars, SLA entries to fill in (never fill them with guessed values), external hosts, static review and syntax results.
- Runtime smoke stays "not run" unless I ask. Never run load without my explicit request and an approved host.
