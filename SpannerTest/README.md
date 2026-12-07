# Spanner data validator

Checks what API calls really wrote to Cloud Spanner. The API tests (Playwright etc.) only write `expected.json`.

    pip install -r requirements.txt
    gcloud auth application-default login
    python validate_spanner.py --project P --instance I --database D --input expected.json --out report [--strict]

Writes `report.html` and `report.csv`, prints the summary table, exit code 0 = all passed, 1 = something failed, 2 = could not run (bad input, connection, schema read).
Several files work too: `--input expected-*.json` or a folder (parallel Playwright workers each save their own file).

## Simple mode: record the calls, map them once (recommended)
Tests only record each API call (request, query string, response, status, start and end). A mapping file says which table each API call writes and where the row id comes from.
    python validate_spanner.py --project P --instance I --database D --records records.json --mapping mapping.json --out report
Mapping (see `examples/program-demo/`):

    { "defaults": { "expected": { "Status": "ACTIVE", "CreatedBy": "$NOT_NULL" } },
      "POST /releases": [ { "table": "Release", "key": "$response.id", "commitTimestamp": "CreatedAt",
          "expected": { "Name": "$request.name", "ProgramId": "$query.programId" } } ] }

`$request.x`, `$query.x`, `$response.x` (dots and [0] allowed) are read from the recording. An API call with no mapping entry is reported as an error.
**k6:** `fw.record('POST /programs', res, { request: body, query: { programId } })` in the script (see `release-workflow.js`), then run k6 with `RECORD_CALLS=true` and `--console-output=records_runner-0.log`. Only successful calls of the first few iterations per VU are recorded (`RECORD_ITERATIONS_PER_VU`, default 3), so a high-TPS test stays light. `--records` reads that k6 file directly (and, for a folder, every `records*.json|jsonl|log` in it).
Works with any tool that can write the records file: `playwright/spanner-expected.ts` (`CallRecorder`), `spanner_recorder.py` (Python, can also call `validate`), or your own code. Run the validator after the whole test run (one CI step), or from the test's teardown.

## Simplest way: simple_run.py (plain Python, about 60 lines)
Call your APIs with `requests` as you normally would, wrap each call in `rec.call("POST /programs", lambda: requests.post(...), request=body, query={...})`, and put the expected tables in the `MAPPING` dict at the top. Spanner is checked right after each call and one report is written at the end. Copy it and change the URLs, bodies and mapping.
    python simple_run.py pins.csv                    (add --fake-db db.json to try it offline against examples/pincode-demo/mock_api.py)

## Config-driven alternative: run_api_and_check.py
Same idea, but the API calls are described as JSON (with `{{variables}}`, expected replies, values carried between steps) instead of Python code. More features, more to learn.
Put your API calls (method, url, headers, body, what a good reply is, values to carry forward) in the `FLOWS` list at the top, and the tables they write in `MAPPING`. It then runs each flow and checks Spanner after every step.

    export PROGRAM_MGMT_SERVICE=https://host/api/program-mgmt  ENDPOINT=https://host/pcservices/rest/v7  COOKIE='...'  AUTH_USER=u  AUTH_PASS=p
    python run_api_and_check.py --project P --instance I --database D --csv pins.csv --iterations 5

`{{name}}` in a url, header or body is replaced from the flow's `set`, the CSV row, `uuid` / `rand` / `future_date`, or an environment variable (`{{program-mgmt-service}}` reads `PROGRAM_MGMT_SERVICE`, like Postman). A CSV row is used once per run. If an API step fails (wrong status, missing text or value, nothing to save) the flow stops and the database is not checked for that step. `--no-db` only runs the APIs and writes `records.json` for a later `validate_spanner.py` run. Flows that undo their own change (redeem then unredeem) can only be checked step by step, because at the end the first step's data is gone.
Offline try-out: `python examples/pincode-demo/mock_api.py db.json 3300`, then the command above with `--fake-db db.json` and the base URLs `http://127.0.0.1:3300/api/program-mgmt` and `http://127.0.0.1:3300/pcservices/rest/v7`.

## Check each step right after the call (Python, optional)
The run-at-the-end way above is unchanged. In Python you can also check every API call as soon as it is made:

    rec = Recorder.live("mapping.json", project="p", instance="i", database="d", fail_fast=True)   # fail_fast=False: just report
    r = rec.call("POST /programs", lambda: requests.post(url, json=body), request=body)            # prints [Spanner] PASS / FAIL for this step
    r = rec.call("POST /releases", lambda: requests.post(url2, json=b2), request=b2, query={"programId": pid})
    code = rec.finish("spanner-report")                                                            # one HTML + CSV for all steps

`fail_fast=True` raises `SpannerCheckFailed` at the failing step (a pytest test fails there). Step checks retry for `retry_seconds` (default 5) for async writes. `rec.last` is the last step's result.
`python examples/python_live_demo.py` shows it offline.

## expected.json (explicit checks, same engine)
    { "transactions": [ {
        "name": "Create order", "api": "POST /orders",
        "start": "2026-12-04T10:00:00Z", "end": "2026-12-04T10:00:03Z",      // optional, ISO or epoch ms
        "payload": { "customerId": "cus-9", "items": [ { "sku": "A" } ] },
        "checks": [
          { "table": "Orders", "operation": "insert", "key": { "OrderId": "ord-1" }, "commitTimestamp": "CreatedAt",
            "expected": { "CustomerId": "$payload.customerId", "Status": "NEW", "UpdatedAt": "$NOT_NULL" } },
          { "table": "OrderItems", "operation": "insert", "key": ["ord-1", 1], "expected": { "Sku": "$payload.items[0].sku" } },
          { "table": "Payments", "operation": "delete", "key": "pay-1" } ] } ] }

- **key**: only the primary key values. The column names and order come from the Spanner schema, so a dict, a list (in key order) or one value all work. If `key` is left out, key columns found in `expected` are used. A leading part of a composite key is allowed if it matches exactly one row.
- **operation**: `insert`, `update`, `upsert` or `read` (row must exist and match; use `read` for a GET: `"expected": {"Name": "$response.name"}` compares what the API returned with the table) or `delete` (row must be gone).
- **expected values**: JSON values, compared by the column's Spanner type (INT64, FLOAT64, NUMERIC, BOOL, STRING, BYTES as base64, DATE, TIMESTAMP, JSON, ARRAY). Timestamps are compared to the microsecond.
  Special values: `$NOT_NULL`, `$NULL`, `$ANY` (column must exist, any value), `$REGEX:pattern`, `$payload.a.b[0].c` (taken from the transaction payload), `$$text` (literal `$text`).
- **commitTimestamp**: name of a commit-timestamp column. The row passes only if that timestamp is inside `start`..`end` (plus `--window-slack-seconds`, default 5, for clock differences), which shows the row belongs to this call. Without start/end it is only reported as POPULATED.

## What the report shows
Per transaction, per table, per column: Spanner type, expected, actual, result.
MATCH, MISMATCH, NO COLUMN (expected column not in the table), NOT FOUND (row or table missing), POPULATED / EMPTY (columns that were not asserted), ERROR (the check itself is unusable, such as a wrong key).
`--strict` makes EMPTY (NULL in an unasserted column) a failure. A transaction with no checks fails.
Reads are strong. Each transaction re-reads for `--retry-seconds` (default 5, shared by its checks, per transaction override with `"retrySeconds"`) until its checks pass, for asynchronous writes.

## Before and after for updates
    python validate_spanner.py ... --input expected.json --snapshot-before before.json    # before the API call
    python validate_spanner.py ... --input expected.json --before before.json             # after it
The snapshot saves every `update` check's row (or any check with `"captureBefore": true`), so `expected.json` with the keys must exist before the call (write it once from the test with only the keys known, or use a separate keys file in the same format). The report then shows Before and CHANGED / UNCHANGED per column.

## Playwright helper
`playwright/spanner-expected.ts` (see the comment at the top): `rec.begin(...)`, `tx.call(() => request.post(...))` records start and end, `tx.insert/update/delete(table, key, expected, { commitTimestamp })`, `Tx.fromPayload({ Column: 'path.in.payload' })`, `rec.save()`.

## Safety
No user text is placed in SQL. Rows are read with the Spanner Read API; table and column names are matched against INFORMATION_SCHEMA (table names must also match `[A-Za-z_][A-Za-z0-9_]*`); the schema queries use parameters. CSV cells starting with `= + @` are prefixed with `'` so spreadsheets do not run them.

## Limits
GoogleSQL databases only (PostgreSQL dialect stops with a message). Expected and actual values are shown in the report, so do not point it at columns holding secrets.
Self test without Spanner: `python -m unittest tests.test_validator`, or `--fake-db examples/fake_db.json --input examples/expected.json --before examples/before.json`.
