# Copilot k6 Toolkit (Windows, user level)

The toolkit supports both PowerShell installation and a CMD/Python manual setup for managed laptops where `.ps1` execution is blocked. No administrator rights are required, but Python/package installation and VS Code MCP must be permitted by your organization. Nothing is written into your repositories, and nothing commits, pushes or deploys.

| Part | What it is | Where it lands |
|---|---|---|
| Instructions + 16 slash commands | Global rules and skills for Copilot Agent mode | `%USERPROFILE%\.copilot\instructions`, `\skills` |
| k6 toolkit (MCP server, Python) | 11 tools that do the mechanical work in code | `%USERPROFILE%\.copilot\k6-toolkit` |

## Install
**If PowerShell is allowed:**
    powershell -ExecutionPolicy Bypass -File .\install.ps1 -WhatIf     # preview
    powershell -ExecutionPolicy Bypass -File .\install.ps1             # add -WithGcp for Spanner support
    powershell -ExecutionPolicy Bypass -File .\verify.ps1

**If PowerShell is blocked:** double-click `setup.cmd`, follow [MANUAL_INSTALL.md](MANUAL_INSTALL.md), then run `verify.cmd`. The CMD helper uses Python and preserves existing toolkit config. If Python/package installation is also blocked, use [NATIVE_K6_ONLY.md](NATIVE_K6_ONLY.md) or request IT provisioning. See [MANUAL_FILE_MAP.md](MANUAL_FILE_MAP.md) for copy destinations.
Needs: VS Code + Copilot (Agent mode, MCP allowed by your org), Python 3.10+, k6. Optional: `gh` CLI (fetch GitHub runs), `gcloud` (Spanner/Cloud Run).
Then edit two files in `%USERPROFILE%\.copilot\k6-toolkit\server\config\`:
- `allowed_hosts.txt` - dev/QA host patterns. **Empty list refuses every k6 run.**
- `standard.json` - framework/profile/SLA paths, profile numbers, naming. Verify the values; they were read from a photo.
Updates keep your edited config (new defaults arrive as `*.new`). Uninstall: `.\install.ps1 -Uninstall`.

## Daily use (Agent mode)
| Command | Does |
|---|---|
| `/create-k6-script` | curl / URL definitions / HAR / Postman / prose API workflows -> verified framework script or standalone native k6 fallback, then reviewed |
| `/review-k6-script` | 100-pt checklist + acceptance gate, your markdown format |
| `/fix-k6` | auto-heal: deterministic fixes to a healed copy + diagnosis of run failures (max 2 rounds) |
| `/create-k6-report` | standard 8-section markdown report from a run + SLA JSON |
| `/analyze-performance`, `/analyze-logs` | compact analysis, run comparison, log digest first |
| `/discover-api`, `/explain-code` | read-only analysis of GCP/Node.js developer code |
| `/create-playwright`, `/create-cucumber`, `/postman-bruno`, `/create-python-utility`, `/analyze-spanner`, `/generate-html-report`, `/create-powershell` | specialist helpers |
| `/handoff` | summary to continue in a fresh chat (manual-only) |

Example: "`/create-k6-script` from `C:\temp\checkout.har`, domain nace, service checkout".


## Prose-based script generation and framework fallback

You can describe an API workflow in plain language, including methods, URLs, payloads and dependencies. The parser normalizes the flow, correlates `{id}`/`:id` from a prior POST response when possible, and URL-encodes the extracted value. Standalone URLs are endpoint definitions, not implicit GET operations; explicitly say `GET`, `read`, `retrieve`, `fetch` or `list` when a read request is intended.

In `generation_mode="auto"`, the toolkit verifies the configured framework module, profile module, capability manifest, service SLA file with valid transaction p90 entries and required exports. If any are missing or incompatible, it reports the exact gap and generates a standalone native-k6 script without unresolved shared imports. Native fallback supports smoke, warmup, load, stress, extreme-stress and spike profiles. Arrival-rate profiles target complete business-flow iterations rather than individual HTTP requests; total request rate depends on requests per iteration. Sample defaults must be tuned; the script enforces functional checks but does not invent latency or transaction-error SLA thresholds. See [FRAMEWORK_COMPATIBILITY.md](FRAMEWORK_COMPATIBILITY.md). See the [prose CRUD input and generated native script](server/samples/PROSE_GENERATION.md).

## Tools (k6-toolkit MCP)
`generate_k6_script` (curl/URL/HAR/Postman/prose; auto framework verification + native fallback), `review_script`, `heal_script`, `validate_script` (1 iteration, compact verdict), `run_k6` (profile + optional vus/duration), `result_summary` (report.md + report.json), `log_digest`, `fetch_runs` + `compare_runs` (last N GitHub runs; needs `gh`), `spanner_stats`, `cloud_run_info`.
Work files go to `%USERPROFILE%\k6-workspace` (runs, healed copies, `audit.log`).

## Safety
Read-only toward developer code and databases (fixed SELECTs on `SPANNER_SYS`; use a read-only role). Host allowlist on every run. Every tool call is audited. No SLA/threshold/check is ever loosened automatically; healed scripts are written as copies; generation refuses to overwrite. Server stays local (stdio, no port).
Keep terminal/file-edit approvals manual in VS Code for the rest of Copilot's own tools.

## Token and credit tips
One task per chat (`/handoff`); Ask mode for explain/review; lightweight model for routine fixes; name files in prompts; never paste logs (use `/analyze-logs`); validate with `validate_script`, not raw runs. Instructions steer behaviour but cannot guarantee a credit reduction or force a model choice. Compare credits per similar task before/after over 1-2 weeks.

## Without optional pieces
No `gh`/token: only `fetch_runs` fails; download artifacts manually into `k6-workspace\runs\gh\<id>\` and `compare_runs` works. No GCP access: only the two GCP tools fail. No Python: skills still work in a plainer, model-only mode.

## Troubleshooting
| Problem | Check |
|---|---|
| Skills/instructions not loading | add the two settings printed by install.ps1; update VS Code; run verify.ps1 |
| MCP tools missing | start `k6-toolkit` from the MCP list; check `mcp.json` / `mcp-snippet.json` paths |
| k6 run refused | host not in `allowed_hosts.txt` |
| Import/path errors in generated scripts | fix `framework_import`, `profiles_import`, `sla_fallback` in `standard.json` (depth differs per folder) |

## Make it yours
`server/config/standard.json` is the one place to adapt the toolkit: framework helper names, import locations (auto-detected inside your repo), naming template, profiles, review strictness and disabled checks. `STANDARD.md` next to it lists the recommended conventions and why. Your own scripts are a sample, not a template.

## Known limits
- Validation performed for this update: Python compilation, six automated prose/native-generation tests, and Node.js syntax checking of generated native scripts. A k6 binary and Windows PowerShell environment were not available here, so actual k6 runtime execution and installer verification remain outstanding.
- Confirmed from your files: `sendRequest(method, url, { name, body, headers, tags })`, import paths, SLA entries need a numeric `p90`. Still assumed: `apiTags(name)` sets the `name` tag (the report reads it), other SLA keys contain p95/p99/error. `validateResponse`/`createdId` helpers are not used by the generator yet.
- Framework compatibility now verifies the explicit capability manifest and source exports, but this is static inspection rather than a k6 runtime import test. The `mcp` package remains pinned below 2.x (API changed).
