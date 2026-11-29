# k6 performance framework

| File | Purpose |
|---|---|
| framework.js | Everything reusable: CSV/faker data, auth, phase profiles, TPS sharding across machines, metrics, SLA, error logging, HTML/console/JSON reports |
| test.js | Plain k6-style script (group / http / check / tags) that calls the framework |
| sla.json | SLA per transaction + load profiles (smoke, load, stress, spike) |
| merge.js | Node helper: consolidates per-machine report JSONs into one report |
| postman2k6.html | Open in a browser: converts a Postman collection (+ optional environment) into test.js / sla.json |

Requires k6 v0.50+ and Node (merge.js only).

## Run
    PROFILE=smoke BASE_URL=https://your-api AUTH_USER=u AUTH_PASS=p k6 run test.js
    PROFILE=load|stress|spike ...                      # profiles live in sla.json
    OUT_DIR=./reports RUN_ID=run1 ...                  # report files: k6-report_<RUN_ID>_<MACHINE_ID>.html/.json
    --log-output=file=errors.log                       # failed-transaction detail as JSON lines

## Data
    DATA_FILE=users.csv  DATA_MODE=unique|random  ON_EXHAUST=recycle|abort
    (no DATA_FILE: rows are generated with the fakers)

## Several machines (TPS in sla.json is the TOTAL; each machine takes its share)
    machine 1: SHARD_COUNT=3 SHARD_INDEX=0 MACHINE_ID=host-1 RUN_ID=run1 ...
    machine 2: SHARD_COUNT=3 SHARD_INDEX=1 MACHINE_ID=host-2 RUN_ID=run1 ...
    machine 3: SHARD_COUNT=3 SHARD_INDEX=2 MACHINE_ID=host-3 RUN_ID=run1 ...
    then, with all JSON files in one folder:  node merge.js ./reports

Merged report: count, pass, fail, min, max and avg are exact; p90/p95 are count-weighted approximations.
All settings are documented at the top of framework.js.
