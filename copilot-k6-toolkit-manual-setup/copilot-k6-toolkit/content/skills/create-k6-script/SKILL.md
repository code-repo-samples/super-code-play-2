---
name: create-k6-script
description: Generate, review and validate k6 scripts from curl, URL definitions, HAR, Postman collections or conversational API workflows. Uses the shared performance framework only after compatibility verification and otherwise falls back to standalone native k6.
disable-model-invocation: true
---
# /create-k6-script

Accept any of the following inputs:
- curl command(s);
- one or more endpoint URLs;
- HAR file;
- Postman collection JSON;
- conversational/prose API flow, including methods, URLs, payloads, authentication notes, dependencies and expected behavior.

## Prose interpretation rules
1. Extract explicit HTTP methods, URLs, headers and JSON/form bodies.
2. Normalize every input type to one request-flow model before generation.
3. Treat standalone URLs as endpoint definitions only. Do not turn them into GET requests unless the user explicitly says GET/read/retrieve/fetch/list or gives an equivalent unambiguous instruction.
4. If a method is on its own line, associate it with the next URL.
5. Associate a JSON body with the immediately preceding request operation.
6. Detect placeholders such as `{id}` and `:id`. Prefer extracting them from an earlier create/POST response; use `encodeURIComponent` when inserting them into a URL.
7. If no response source exists, report the placeholder as unresolved and do not invent an ID.
8. Use any explicitly supplied expected status codes. Otherwise use a documented 2xx success assumption and report it.
9. Never invent credentials, hosts, test data, business behavior or SLA thresholds.
10. Ask one concise question only when an ambiguity blocks safe script generation.

## Framework selection and fallback
1. Call `generate_k6_script` with `generation_mode="auto"`.
2. Framework mode is permitted only when the repository contains the configured framework file, profiles file, service SLA file and `performance-framework.manifest.json`, and the declared exports are verified against the actual source files.
3. If any required file, manifest entry or export is missing/incompatible, clearly tell the user exactly what is missing. Do not generate unresolved framework imports.
4. In that case, generate a standalone native-k6 script automatically. It must use native k6 modules only and retain compatible naming, transaction groups, checks, metrics, profiles, environment-variable conventions and summary output.
5. Do not fabricate framework implementations or silently overwrite repository files. Explain what repository assets are needed to enable framework mode.
6. Native fallback must not invent SLA values. Return the transaction names for which approved SLA entries are needed and leave thresholds empty until the team supplies them.

## Generation workflow
1. Find the current repository root and choose an output path inside that repository (prefer its existing performance/scripts folder); pass the absolute output path so framework discovery searches the correct repository. Call `generate_k6_script` with the complete source text, `source_type="prose"` for conversational flows, and `generation_mode="auto"` unless native/framework mode was explicitly requested.
2. If the tool reports no requests because it received endpoint definitions only, ask the user to specify the methods or business operations; do not create speculative GET calls.
3. Call `review_script` on the generated script. The reviewer must apply the native-k6 checklist to native fallback scripts and the enterprise checklist to framework scripts.
4. Fix only deterministic, safe findings; re-review once.
5. Report the generated file path, selected mode, framework compatibility result, transactions, correlation variables, environment variables, SLA entries needed, assumptions, unresolved items and validation status.
6. Do not run a load test unless explicitly requested. A one-iteration smoke validation is also opt-in.

If the MCP is unavailable, explain the limitation and generate a standalone native-k6 script following these rules. Never print or hardcode secrets.
