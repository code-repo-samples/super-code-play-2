# k6 performance framework

    k6/framework.js          framework: data, fakers, auth, phases, sharding, metrics, SLA, logging, reports
    k6/test.js               plain k6-style script. It declares its own SLA and data (fw.options({ sla, data, ... }))
    k6/redeem.js             PUT redeem -> GET status -> DELETE unredeem, Basic auth, unique csv codes (data/codes.csv), unique consumer/txn ids
    k6/release-workflow.js   program -> release -> lot -> batch -> submit with correlated ids, Cookie auth, random names and future dates
    k6/sla_redeem.json, sla_release.json   SLA + profiles of those two scripts
    k6/sla.json              example SLA: per-transaction limits + load profiles (smoke, load, stress, spike)
    k6/merge.js              merges per-runner reports into one (HTML, JSON, Markdown, with machine + resource tables)
    k6/postman2k6.html       open in a browser: Postman collection (+ environment, + CSV) -> test.js + sla.json
    k6/scripts/machine-info.js, sysmon.js   machine details; CPU / memory sampler
    .github/workflows/k6-load-test.yml      manual workflow: matrix of runners + consolidation job

Needs k6 v0.50+ and Node 18+. Copy k6/ and .github/ into your repo.

## Data and SLA belong to the script
    export const options = fw.options({
      sla: JSON.parse(open('./sla.json')),      // any file you like, one per script
      data: open('./data/users.csv'),           // optional; omit to generate rows with the fakers
      dataMode: 'unique',                       // unique | random
      onExhaust: 'recycle',                     // recycle | abort
    });
Env vars SLA_FILE, DATA_FILE, DATA_MODE, ON_EXHAUST override the script when set. The workflow does not touch them.

## GitHub Actions: Actions tab > "k6 load test" > Run workflow
Inputs: environment, script, profile, runners (1 to 5), test_name, run_name, tps_override (total across runners), errors_to_file.

### Variables and secrets: `<PROJECT_CODE>_<ENVIRONMENT>_<NAME>`
`PROJECT_CODE` is set once at the top of the workflow (`MIX` now). With environment `qa`:

| Defined in GitHub | Reaches the script as |
|---|---|
| variable `MIX_QA_BASE_URL` | `__ENV.BASE_URL` |
| secret `MIX_QA_AUTH_USER` | `__ENV.AUTH_USER` |
| secret `MIX_QA_AUTH_PASS` | `__ENV.AUTH_PASS` |
| any other `MIX_QA_<NAME>` | `__ENV.<NAME>` |

Secrets are masked in the logs. The step "Load variables and secrets" lists what it found.

### Steps on every runner (artifact k6-runner-N)
1. Install k6 (`grafana/setup-k6-action`, version in `K6_VERSION`), then print `which k6` and `k6 version`
2. Load variables and secrets
3. Machine information (also in the job summary)
4. Start CPU and memory monitor: writes `reports/sysmon_runner-N.csv` every 2 s for the whole test
5. Run k6 with the web dashboard exported to `reports/dashboard_runner-N.html`
6. Stop monitor: writes `reports/sysmon_runner-N.json` (avg / p95 / max CPU, memory, k6 share)
7. Upload `reports/`: framework HTML, dashboard HTML, k6 summary JSON, errors log, machine and sysmon files

### Consolidated job (artifact k6-consolidated-report)
Runs after all runners (even if one failed), merges them into one HTML / JSON / Markdown report and writes it to the job summary.
There is no SLA gate in the workflow: the script's own thresholds decide whether k6 exits with an error.

## Running locally
    PROFILE=smoke BASE_URL=https://your-api AUTH_USER=u AUTH_PASS=p k6 run test.js
    TPS=500 PROFILE=load ...                 peak TPS override
    OUT_DIR=./reports RUN_ID=run1 RUN_NAME="my run" TARGET_ENV=qa ...
Several machines by hand: SHARD_COUNT=3 SHARD_INDEX=0|1|2 MACHINE_ID=host-N RUN_ID=run1 on each, then `node k6/merge.js -o out/report ./reports`.

## Notes for high TPS
`maxVUs` is an upper bound; k6 starts only what it needs. If a report shows "Dropped iterations" or the runner table shows
CPU pressure, add runners or use a larger runner (`runs-on` in the workflow). Unique data is used once across all phases and runners.
