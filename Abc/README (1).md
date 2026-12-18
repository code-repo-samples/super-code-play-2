# Spanner query performance report

Runs your SELECT queries against Cloud Spanner, captures each query's explain plan and timings, and writes an HTML report.

## Is it safe?

- **Read-only.** Queries run in a read-only snapshot. Only `SELECT` or `WITH` queries are run; anything else is skipped.
- It does not change data, schema, statistics or optimizer settings.
- It does use CPU. Each query runs 1 warm-up, `runs` timed runs and 1 profile run per parameter set. Start with a few queries and a low `runs` value on production.
- Grant it a read-only role such as `roles/spanner.databaseReader`.
- `results.json` and `report.html` contain your SQL and parameter values. Don't share them if those are sensitive.

## Setup (once)

```
pip install google-cloud-spanner
gcloud auth application-default login
```

## Run

```
python spanner_report.py queries.txt        # real run -> report.html and results.json
python spanner_report.py --demo             # sample report with made-up data, no database
```

Optional overrides on the command line:

```
--optimizer-version=8          (a number, latest, or default)
--statistics-package=latest    (a package name, latest, or default)
```

Open `report.html` in a browser. Each run overwrites the previous `report.html` and `results.json`, so rename them if you want to keep them.

## Query file

Two formats work. Use one per file.

### Format 1: sections

```
# Settings
project: my-project
instance: my-instance
database: mydb
optimizer_version: latest
statistics_package: latest
runs: 10

group: Audit queries

[audit_by_transaction]
sql:
  SELECT * FROM Audit
  WHERE programId = @programId AND transactionId = @transactionId
types: {"programId":"STRING","transactionId":"STRING"}
params: {"programId":"abc","transactionId":"t1"}
params: {"programId":"def","transactionId":"t2"}
```

- SQL lines are indented under `sql:`.
- Add one `params:` line per set of values. Each set is run and profiled separately.
- `types:` is optional. Without it, types are guessed from the values: text is STRING, whole numbers are INT64, decimals are FLOAT64, true/false is BOOL and lists become arrays.
- `group:` goes on its own line between sections. It applies to every query below it until the next `group:` line.
- You can set `optimizer_version:` or `statistics_package:` inside a section to override the file settings for that query only.

### Format 2: comment style (your existing file)

```
-- project: my-project
-- instance: my-instance
-- database: mydb
-- group: Audit queries
-- name: audit_by_transaction
-- params: {"programId":"abc","transactionId":"t1"}
-- types: {"programId":"STRING"}
SELECT * FROM Audit WHERE programId = @programId AND transactionId = @transactionId;
```

- The SQL ends with `;`.
- `-- enabled: false` skips a query.
- `-- params:` can also be a JSON list of sets.

## Add a new query

1. Copy an existing entry and give it a unique name.
2. Paste the exact SQL your app runs, with its `@parameters` and any hints.
3. Add `params:` lines with values that match **real data**. If rows returned is 0, the plan may not be representative.
4. Add a `group:` line above it if it belongs under a new heading.
5. Run `python spanner_report.py queries.txt`.

Notes:

- Timestamps are passed as ISO text, for example `"2026-12-17T00:00:00Z"`, with type `TIMESTAMP`.
- Dates aren't a supported type. Pass text and use `CAST(@d AS DATE)` in the SQL.
- A value containing `FILL_ME` is skipped and listed as failed.

## Optimizer version and statistics package

- By default the script looks up the **latest** version and statistics package and uses them.
- Command line beats a query section, which beats file settings, which beats the default.
- A hint inside the SQL, such as `@{OPTIMIZER_VERSION=7}`, beats everything.
- The report shows the **used** values from Spanner's query stats, so you can see what was selected.
- Use `default` to match what your app uses if it doesn't set these.
- The `SPANNER_OPTIMIZER_VERSION` and `SPANNER_OPTIMIZER_STATISTICS_PACKAGE` environment variables can also affect what runs.

## Reading the report

- **Summary table:** one row per query and parameter set. Use the filter buttons (All, Slow, Full scan, No rows, Failed, OK) and the search box. Search also matches group names.
- **Status:** Full scan beats Slow. Slow means p95 above 100 ms. No rows means 0 rows returned.
- **Query details:** SQL, latency per run, metrics, optimizer and statistics package used, findings, plus collapsed sections for the explain plan and exact parameters.
- **Exact parameters:** also shows the same query with values filled in as literals, with a Copy button, for validating in Studio. Literal values can produce a different plan from `@parameters`.
- **Explain plan colors:** pink is an operator, teal is a scan, red is a full table scan. A bold name means an index was picked. This is explained once in the report.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `No matching signature for operator =` | A parameter type doesn't match the column. Set `types:` correctly. |
| Rows scanned and returned are both 0 | The parameter values don't match any data. |
| p50, p95 and max are identical | `runs` is 1. Use 10 or more. |
| Optimizer version shows `-` | Spanner's stats didn't include it. Check the plan in Studio. |
| `Missing library` | Run `pip install google-cloud-spanner`. |
| Permission denied | Run `gcloud auth application-default login` and check the role. |
| Plan differs from Studio | Compare the optimizer version and statistics package used, and check Studio ran the same SQL with the same parameter values. |
