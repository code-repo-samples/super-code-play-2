# How to use the Spanner validator

The validator answers one question after an API call: **did the data really land in Spanner, and is it what we sent or got back?**
It never calls your APIs. Your test tool (Python, Playwright, k6, anything) calls them, hands each call to the validator, and the validator reads Spanner.

## 1. What you have to give it

Two things, and no SQL.

**A. The call.** The tool you test with records, for every call: an `api` label (`"PUT /pincodes/{promo}"`), the request body, the values in the URL (`query`), the response, the HTTP status, and when the call started and ended. Each tool has a one-line helper for this (sections 3 to 5).

**B. A mapping file** (JSON, written once): for each `api` label, which table(s) the call writes and how to find the row.

```json
{
  "defaults": { "expected": { "CreatedBy": "$NOT_NULL" } },

  "POST /programs": [
    { "table": "Program", "operation": "insert", "key": "$response.id", "commitTimestamp": "CreatedAt",
      "expected": { "Name": "$request.programSummary.name", "Country": "$request.programSummary.country" } },
    { "table": "ProgramAudit", "operation": "insert", "key": ["$response.id", 1], "expected": { "Action": "CREATED" } }
  ],

  "PUT /pincodes/{promo}": [
    { "table": "Pincode", "operation": "update", "key": "$query.promo",
      "expected": { "Status": "REDEEMED", "ConsumerId": "$query.consumerId" } }
  ]
}
```

| Field | Meaning |
|---|---|
| `table` | Spanner table. Its columns, types and primary key are read from Spanner, so you do not list them. |
| `operation` | `insert`, `update`, `upsert` (row must exist and match), `read` (for a GET: the reply must equal the table), `delete` (row must be gone) |
| `key` | Only the primary key **values**, such as `"$response.id"`. Use a list for a composite key, in key order. The column names come from Spanner. |
| `expected` | The columns you want to assert. All other columns are still shown as POPULATED or EMPTY. |
| `commitTimestamp` | Optional. A commit-timestamp column. The row must have been written between the call's start and end, which proves it belongs to that call. |

Values in `expected` and `key`:

| Write | Means |
|---|---|
| `"$request.a.b[0].c"` | a value from the body you sent |
| `"$response.id"` | a value from the reply (the ids the API generated) |
| `"$query.consumerId"` | a value you passed as `query` (URL values, path values) |
| `"REDEEMED"`, `10`, `true` | a fixed value |
| `"$NOT_NULL"`, `"$NULL"`, `"$ANY"`, `"$REGEX:^PIN"` | generated values, timestamps, patterns |

One API call that writes several tables is several entries in its list. A call with no entry shows as an error in the report, so a forgotten mapping is not silent.

**Do I need SQL or table lists?** No. Table name plus key is enough, and every column of the row is read and shown. SQL would only be needed to find a row by something other than its primary key, or to join tables. That optional query form is not built yet. Say so if you need it.

## 2. One-time setup
1. `pip install google-cloud-spanner` (plus `requests` for the Python example).
2. Sign in with application default credentials: `gcloud auth application-default login` locally, or workload identity in GitHub Actions. The account needs read access only (`roles/spanner.databaseReader`). Reads are strong reads.
3. Put `validate_spanner.py` and `spanner_recorder.py` in one folder.

## 3. Python
Check each step right after the call (best when a flow undoes itself, like redeem then unredeem):
```python
from spanner_recorder import Recorder
rec = Recorder.live("mapping.json", project="p", instance="i", database="d", fail_fast=True)
r = rec.call("PUT /pincodes/{promo}", lambda: requests.put(url, params=p, auth=a), query={**p, "promo": promo})
assert r.status_code == 200
...
sys.exit(rec.finish("spanner-report"))            # one HTML + CSV for all steps
```
Or record now and validate at the end: `rec = Recorder("records.json")`, `rec.call(...)`, then `rec.validate(mapping="mapping.json", project=..., instance=..., database=...)`.
A full example is `simple_run.py`. Offline try-out: add `fake_db=` instead of project/instance/database and use `examples/pincode-demo/mock_api.py`.

## 4. Playwright (JavaScript)
Your tests stay native `@playwright/test`. Copy `playwright/spanner.js` next to them (see `playwright/example.spec.js`). After any API call add one line:
```js
const { checkSpanner } = require('./spanner');

const put = await request.put(url, { params, headers });
expect(put.status()).toBe(200);
await checkSpanner('PUT /pincodes/{promo}', put, { query });   // throws (test fails) if Spanner does not match
```
The first argument is the label used in your mapping file. `{ request }` is the body you sent, `{ query }` the values the mapping refers to as `$query.x`. Each check writes `spanner-reports/step-*.html` and `.csv`.

Settings are environment variables: `MAPPING` (mapping json), `VALIDATOR` (path to `validate_spanner.py`), `SPANNER_PROJECT`, `SPANNER_INSTANCE`, `SPANNER_DATABASE`, optional `FAKE_DB` for a dry run, `PYTHON`. Run with `npm install` then `npx playwright test`. It needs Python 3 and `validate_spanner.py` on the machine. The time window of a check starts at the previous check, so call it right after each API call. Keep `workers: 1` (as in the config) or give each worker its own mapping/report folder.

## 5. k6
In the script, after each call: `fw.record('PUT /pincodes/{promo}', res, { query })` (needs the k6 framework, `framework.js`). Run with `RECORD_CALLS=true` and `--console-output=records_runner-0.log`. Only successful calls of the first few iterations per virtual user are recorded (`RECORD_ITERATIONS_PER_VU`, default 3). After the test, validate:
```
python validate_spanner.py --project p --instance i --database d --records records_runner-0.log --mapping mapping.json --out report
```
k6 cannot call Python itself, so k6 always validates after the run. In GitHub Actions, tick `spanner_validate` and the workflow does it. For flows that undo themselves, set `UNREDEEM=false` in `pincode.js` for validation runs, or check them per step with Python or Playwright.

## 6. Any other tool, or CI
Anything that can write a JSON file works. Format:
```json
{ "records": [ { "api": "POST /programs", "start": "2026-12-07T10:00:00Z", "end": "2026-12-07T10:00:01Z", "status": 201,
                 "request": {"..": ".."}, "query": null, "response": {"id": "abc"} } ] }
```
then `python validate_spanner.py --project p --instance i --database d --records records.json --mapping mapping.json --out report [--strict]`.

## 7. Reading the result
Per call, per table, per column: Spanner type, expected, actual, result.
`MATCH`, `MISMATCH` (wrong value), `NO COLUMN` (expected column not in the table), `NOT FOUND` (row or table missing), `ERROR` (the check itself is unusable, such as a missing mapping or id), `POPULATED` / `EMPTY` (columns you did not assert).
`--strict` makes EMPTY a failure. Exit code 0 = all passed, 1 = a check failed, 2 = could not run. By default each call is re-read for up to 5 seconds, for APIs that write asynchronously (`--retry-seconds`).
