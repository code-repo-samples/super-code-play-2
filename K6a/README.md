# Codes k6-native performance framework

## Package structure

- `program_lifecycle.js`: Program -> Promotion -> Release -> Lots -> Batch -> Dispatch.
- `code_lifecycle.js`: create/get/redeem/unredeem code lifecycle.
- `framework.js`: the one shared k6-native helper and user extension point (CSV, uniqueness, randomization, custom functions, request helpers, console/HTML reporting).
- `config/*.json`: workload phases, endpoints, request bodies, transaction weights, SLA thresholds and report graph flags.
- `merge_reports.js`: optional Node.js multi-worker raw-data merger. Not required for normal k6 execution.
- `spanner/spanner_diagnostics.py`: separate read-only Python GCP Spanner utility.

## Normal single-worker execution

Complete the exact API request contracts in the config files, then run:

```bash
export BASE_URL="https://your-codes-api-host"
export API_TOKEN="your-token"
export RUN_ID="codes-perf-2026-12-10-01"
export WORKER_ID="worker-1"
export ENVIRONMENT="beta"

k6 run --out json=results/program-raw.json program_lifecycle.js
# or
k6 run --out json=results/code-raw.json code_lifecycle.js
```

k6 writes raw metric points while the test runs. `handleSummary()` prints the transaction summary and writes the HTML and JSON summary when k6 finalizes normally or via supported graceful shutdown. SIGKILL, process crash, machine loss, or disk failure cannot guarantee summary generation.

## Workload phases and TPS

The example phases (5, 20, 50 business iterations/sec) are placeholders. Change them to your required targets (500, 1,000, 2,000) and durations. Confirm whether the target means business transactions/sec or HTTP requests/sec: a business transaction can issue multiple HTTP calls.

`startTime` values are offsets from the test start. Keep phases non-overlapping unless you intentionally want concurrent scenarios. For example, if phase 1 lasts 2m, phase 2 should start at 2m.

## Transaction mix

The Program Lifecycle config currently has one transaction with weight 100. If you want the 30/60/10 mix, define the three actual transaction variants and their weights. Do not assign a meaning to 30/60/10 until you specify what each portion represents.

## API contract notes

Confirmed:
- Program: `POST /api/program-mgmt/programs`; response identifier is lowercase `id`.
- Promotion: `POST /api/program-mgmt/programs/{programId}/promotions`; response identifier is lowercase `id`.
- Release body includes `programId`.
- Lot body includes `programId`, `promotionId`, `releaseId`.
- Batch body includes `programId`, `releaseId`.
- Dispatch happens once per Batch and must not include Lot IDs.

Release/Lot/Batch/Dispatch endpoint paths and exact bodies were not provided in the confirmed contract; config entries are intentionally marked `REPLACE...`. The Program create body is also a placeholder because the screenshot request was partial. Fill those with the real payloads rather than guessing.

Observed code lifecycle endpoints:
- POST `/pcservices/rest/v7/pincodes`
- GET `/pcservices/rest/v7/pincodes/{code}.json`
- PUT `/pcservices/rest/v7/pincodes/{code}.json`
- DELETE `/pcservices/rest/v7/pincodes/{code}.json`

Verify exact body/query parameters and expected response behavior before load testing.

## CSV and custom functions

Edit only `framework.js` for shared data helpers:
- `pickCsvRecord()` and `parseCsvLine()` load CSV test data.
- `userFunctions()` is the single extension point for random values, unique identifiers, or custom functions.
- Replace random row selection in either flow with your preferred VU/iteration strategy if uniqueness is required.
- CSV files are loaded into memory during k6 init; avoid huge CSV files.

## Reports

The report uses the required sections and phase/overall transaction table columns:
Transaction | SLA | Min | Max | Avg | P90 | P95 | Total | Pass | Fail

Important limitation: k6 `handleSummary()` receives aggregated summary metrics, not the complete timestamped raw JSON stream. It can generate summary tables, but exact actual phase wall-clock boundaries and interval graphs require reconstructing from the raw JSON output. The bundled HTML currently labels phase start/duration as configured and calls out this limitation instead of inventing actual timing or graph data. The optional merger is a raw-point merge baseline; it does not yet render the full graph catalogue.

## Multi-machine merge (optional)

Use the same RUN_ID, workload config, phase plan and synchronized clocks on all workers, with unique WORKER_ID values. Save each worker's `results/` directory. Then:

```bash
node merge_reports.js --input worker-a/results --input worker-b/results --output merged
```

Each worker must retain `raw.jsonl` or the matching raw output filename expected by the merger (rename/copy to `raw.jsonl`). The merger recomputes percentiles from all raw samples; it never averages worker percentiles. Missing summary files cause PARTIAL / INTERRUPTED status.

## Spanner diagnostics (separate utility)

```bash
pip install -r spanner/requirements.txt
gcloud auth application-default login
python spanner/spanner_diagnostics.py --project PROJECT --instance INSTANCE --database DATABASE
```

This utility is not imported by k6 and is not required to execute performance tests.

## Security

Supply credentials through environment variables or Google ADC. Never commit bearer tokens, Basic credentials, cookies, service-account keys, or secrets. The helper redacts secret-like request fields in failure diagnostics.
