# Spanner SQL Performance Runner

Runs a list of SQL queries against a Google Cloud Spanner database, several times and with
different parameter values, and produces **one self-contained HTML report** (latency p50/p95/max,
server time, CPU, rows scanned/returned, explain plan, findings, glossary).

`spanner_perf_dashboard.py` is the only program you need. The only input is a **queries file**.
How you got the queries (copied from a developer, extracted from code, exported from Spanner)
does not matter.

## Which file do I use?

| File | Use it for |
|---|---|
| `simple_spanner_test.py` | 60-line starting point: times queries and prints the plan to the console. Good for showing someone the basics |
| `simple_spanner_report.py` + `simple_config.json` | Same idea, queries read from a JSON config, result written to a simple HTML report |
| `spanner_perf_dashboard.py` + `queries.txt` / `queries.json` | The full report: percentiles, findings, glossary, grouping, multiple parameter values |
| `extract_sql.py` | Optional: pull queries out of Node.js repos, grouped by file/folder/repo |
| `spanner_sys_queries.py` | Optional: pull the heaviest queries Spanner itself recorded |
| `samples/` | Example reports showing what the output looks like |

## 1. One-time setup

```bash
pip install google-cloud-spanner
gcloud auth application-default login      # or set GOOGLE_APPLICATION_CREDENTIALS
```

The account needs read access to the database (for example `roles/spanner.databaseReader`).
Python 3.9+.

## 2. Write a queries file

Plain text (easiest) - see `queries.txt`:

```sql
-- name: get_orders_by_customer
-- params: {"id": "C001"}
-- params: {"id": "C482"}
-- runs: 15
SELECT * FROM Orders WHERE CustomerId = @id;

-- name: top_products
SELECT ProductId, COUNT(*) AS c
FROM OrderItems
GROUP BY ProductId
ORDER BY c DESC
LIMIT 20;
```

Rules:
- A query ends with `;`, or at the next `-- name:` line. SQL can span many lines.
- Only `SELECT`/`WITH` queries are supported (no INSERT/UPDATE/DELETE).
- `--` or `#` lines that are not settings are comments.
- Use `@name` placeholders and supply values with `-- params:`.

| Setting | Meaning |
|---|---|
| `-- name: x` | Label shown in the report (optional, auto-named if missing) |
| `-- params: {"id":"C1"}` | One parameter set. Repeat the line for more sets, or give a list: `[{"id":"C1"},{"id":"C2"}]` |
| `-- types: {"start":"TIMESTAMP"}` | Override a parameter type. Defaults are inferred: text=STRING, whole number=INT64, decimal=FLOAT64, true/false=BOOL. Use this for DATE, TIMESTAMP, NUMERIC |
| `-- runs: 20` | Timed runs for this query (default comes from `--runs`) |
| `-- plan_runs: 1` | Profiled runs (explain plan) for this query |
| `-- mode: random` | Pick parameter sets at random. Default `rotate` cycles through them in order |
| `-- enabled: false` | Keep the query in the file but skip it |

JSON works too (`queries.json`): a list of objects with `name`, `sql`, and optional `param_sets`
(list of objects), `types`, `runs`, `plan_runs`, `param_mode`, `enabled`.

**Connection settings can go in the same file** (so you can run with only `--queries`).
Text file, at the top:

```sql
-- project: my-project
-- instance: my-instance
-- database: my-db
```

JSON file: use an object instead of a list:
`{"project": "...", "instance": "...", "database": "...", "runs": 10, "queries": [ ... ]}`
(JSON may also set `runs`, `plan_runs`, `slow_ms`). Command-line flags and environment variables
override the file.

## 3. Check the file, then run

```bash
# Validate the file (no Spanner connection needed)
python spanner_perf_dashboard.py --queries queries.txt --check

# Run
python spanner_perf_dashboard.py --queries queries.txt \
    --project MY_PROJECT --instance MY_INSTANCE --database MY_DB \
    --runs 10 --plan-runs 2 --out report.html
```

Instead of flags you can set `SPANNER_PROJECT`, `SPANNER_INSTANCE`, `SPANNER_DATABASE`.

| Option | Default | Meaning |
|---|---|---|
| `--queries` | required | Queries file (.txt/.sql or .json) |
| `--runs` | 10 | Timed runs per query (after 1 warm-up run) |
| `--plan-runs` | 2 | Profiled runs per query: these give the explain plan, server time, CPU, rows |
| `--slow-ms` | 100 | A query is flagged Slow if its p95 exceeds this |
| `--out` | spanner_perf_report.html | Report file; open in any browser or email it |
| `--check` | off | Only parse and print the queries file |

How runs work: 1 warm-up run (not counted), then `--runs` timed runs cycling through the
parameter sets, then `--plan-runs` profiled runs using the first parameter sets. Different
values can produce different plans, so put your most important value first.

Queries that fail (for example a wrong table name) or are skipped (`FILL_ME` still present) are listed
in a **Failed or skipped queries** section of the report with the reason; the run continues.

## 4. Reading the report

The report ends with a glossary. In short: **p50** is the typical run, **p95** is near worst case,
**server elapsed** is Spanner's own time (no network), **rows scanned vs. returned** shows how much
work the query does for its result, and **FULL SCAN** means a table is read completely.
In the explain plan, faded lines are small expression steps; each step shows scan type, table or
index, join type, rows and time.
Findings marked *Observed* come straight from the plan and stats. *Suggestion* lines are
heuristics: verify them by changing the query or index and re-running.

For realistic numbers, run from a machine in the same region as the Spanner instance, and use real
production-like parameter values (performance depends on data distribution).

## 5. Getting the list of queries (optional helpers)

You do not need these if you already have the queries.

**A. From Node.js/TypeScript code in one or many repos** (download or clone them into folders):

```bash
python extract_sql.py --root ./repo-a ./repo-b ./repo-c --out queries.txt --group-by file
```

It finds SQL in single-line strings, multi-line template literals, and `"..." + "..." + var`
concatenations, skips `node_modules` and test files, and writes the queries grouped:

| `--group-by` | Groups queries by | Example group |
|---|---|---|
| `file` (default) | source file | `repo-a/src/orders.js` |
| `folder` | folder | `repo-a/src` |
| `repo` | top-level folder you passed to `--root` | `repo-a` |

- `--out queries.txt` writes the plain-text format (with `-- group:` headings); any other name,
  such as `queries.json`, writes JSON. Both run directly with `spanner_perf_dashboard.py`.
- Identical SQL found in several places appears once, with `also found in:` listing the other
  locations. Use `--no-dedupe` to keep one entry per occurrence.
- Each query is named `path/inside/repo/file.js:LINE`, so you can find it in the code.
- The report shows the groups as headings in both the summary table and the query details.
  You can also write `-- group: My heading` by hand in any text queries file.

Then open the generated file:
- replace every `FILL_ME` with a real value (queries still containing it are skipped),
- check entries marked `REVIEW` (an inline value was converted to an `@param`),
- entries with `-- enabled: false` are DML or look like plain text; enable by hand if wrong.

It cannot see queries built piece by piece across statements (`sql += ...`) or by an ORM.

**B. From Spanner itself:**

```bash
python spanner_sys_queries.py --project P --instance I --database D --hours 24 --limit 50
```

Spanner records the queries that used the most CPU in `SPANNER_SYS.QUERY_STATS_TOP_*` tables
(also shown in the console under Query Insights). It stores query text with `@param`
placeholders but not parameter values, only the top CPU queries (not every query), and only for a
limited time. Output is `queries_from_spanner.json`, which you can edit and run the same way.

**C. From a developer or analyst:** ask for a text file in the format of section 2.

## Troubleshooting

| Problem | Fix |
|---|---|
| `Missing library: pip install google-cloud-spanner` | Install the library (section 1) |
| `403` / permission denied | The account needs read access to the database |
| `Default credentials` error | Run `gcloud auth application-default login` |
| `SKIPPED: replace FILL_ME` | Fill in real parameter values |
| Type mismatch error on a parameter | Add `-- types:` for it (for example DATE or TIMESTAMP) |
| Query skipped or missing from the report | It failed; the console prints `FAILED: <reason>` |
