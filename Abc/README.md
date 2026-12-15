# Commands

Keep `gcp_metrics.py`, `gcp-config.json` and `null_columns.py` in one folder. Run commands from that folder.
Use `python3` if `python` is not found.

## One-time setup

Install Python 3.9+ and the gcloud CLI, then:

    gcloud auth login
    pip install tzdata        (Windows only)

In `gcp-config.json`, replace every `YOUR_...` value and check `region`.

## Script 1: performance report

Check access only:

    python gcp_metrics.py --config gcp-config.json --check-only

Last 1 hour (or the `last` value in the config):

    python gcp_metrics.py --config gcp-config.json

Other look-back:

    python gcp_metrics.py --config gcp-config.json --last 30m

Exact Eastern time:

    python gcp_metrics.py --config gcp-config.json --from "2026-12-14 15:00" --to "2026-12-14 16:00"

Without a config file (repeat `--service` for each service):

    python gcp_metrics.py --project P --region us-central1 --service SVC1 --service SVC2 --spanner-instance I --database D

Output: `gcp-report.html`

| Option | Meaning |
|---|---|
| `--config FILE` | Settings file; options below override it |
| `--project P` | Google Cloud project |
| `--region R` | Cloud Run region |
| `--service S` | Cloud Run service, repeatable |
| `--spanner-instance I` | Spanner instance |
| `--database D` | Spanner database |
| `--env NAME` | Label in the report, e.g. GAMMA |
| `--last 1h` | Look back: `30m`, `1h`, `2d` |
| `--from "..."` `--to "..."` | Exact window; use both, without `--last` |
| `--tz ZONE` | Default `America/New_York` |
| `--top 10` | Number of queries |
| `--logs` / `--no-logs` | Include or leave out logs |
| `--output FILE` | Report file name |
| `--check-only` | Check access, create nothing |

Log search and thresholds are set only in `gcp-config.json`.

## Script 2: null columns

Does not use `gcp-config.json`.

Quick sample:

    python null_columns.py --project P --instance I --database D

One table first:

    python null_columns.py --project P --instance I --database D --table Orders

Full-check columns that look empty (run off-peak):

    python null_columns.py --project P --instance I --database D --verify

Output: `null-columns.html` and `null-columns.csv`

| Option | Meaning |
|---|---|
| `--project P` | Required |
| `--instance I` | Required (not `--spanner-instance`) |
| `--database D` | Required |
| `--table T` | Only this table, repeatable |
| `--rows 1000000` | Rows sampled per table |
| `--sparse 5` | Flag columns filled below this percent |
| `--verify` | Full-table check of empty-looking columns |
| `--output FILE.csv` | Report name; the HTML uses the same name |

## If something fails

| Message | Fix |
|---|---|
| `gcloud ... not found` | Install the gcloud CLI and reopen the terminal |
| `gcloud login` skipped or failed | `gcloud auth login` |
| `SKIP ... need roles/...` | Ask your admin for that role |
| `No access, nothing was scanned` | Need `roles/spanner.databaseReader` |
| `invalid name` | Replace the `YOUR_...` values in the config |
| Time zone not available | `pip install tzdata` |
