# k6 load test on GitHub Actions

Copy `.github/` and `perf/` into the root of your repository (default branch).

## One-time setup (Settings > Secrets and variables > Actions)
- Variable `<PREFIX>_BASE_URL`, e.g. `ORDERS_BASE_URL`
- Secret `<PREFIX>_API_TOKEN` (optional)

## Run
Actions > k6 load test > Run workflow. `secret_prefix` is the `<PREFIX>` above.

## Use your own k6 script
Point `test_script` at it. It needs:
- a fixed `name` tag on each request
- a `handleSummary` that writes `__ENV.SUMMARY_JSON` with runId, workerId, sla and options.scenarios (see `perf/sample-test.js`)
- to divide the total rate by `__ENV.RUNNERS`
Edit `perf/sla.json` to match your request names.

## Downloaded artifact
    consolidated/   report.html (with Export to Excel), report-model.json
    runners/        runner-1 ... runner-4: report.html, raw results, system.csv, k6.log

## Limits
If a runner machine itself dies (out of memory, lost connection), its files cannot be uploaded.
The other runners are still merged and the report is marked partial.
