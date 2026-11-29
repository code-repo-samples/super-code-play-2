#!/usr/bin/env python3
"""Pull the queries Spanner itself recorded (top CPU consumers) into queries.json.

python spanner_sys_queries.py --project P --instance I --database D --hours 24 --limit 50
Spanner keeps only the TOP queries by CPU per interval, for a limited retention window,
and stores SQL text with @params but never the parameter values.
"""
import argparse, json
from google.cloud import spanner

SQL = """SELECT text, text_truncated, text_fingerprint,
  SUM(execution_count) AS executions,
  SAFE_DIVIDE(SUM(avg_latency_seconds * execution_count), SUM(execution_count)) AS avg_latency_s,
  SAFE_DIVIDE(SUM(avg_cpu_seconds * execution_count), SUM(execution_count)) AS avg_cpu_s,
  SAFE_DIVIDE(SUM(avg_rows_scanned * execution_count), SUM(execution_count)) AS avg_rows_scanned,
  SAFE_DIVIDE(SUM(avg_rows * execution_count), SUM(execution_count)) AS avg_rows
FROM SPANNER_SYS.QUERY_STATS_TOP_HOUR
WHERE interval_end > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @hours HOUR)
GROUP BY text, text_truncated, text_fingerprint
ORDER BY SUM(avg_cpu_seconds * execution_count) DESC LIMIT @limit"""

ap = argparse.ArgumentParser()
for k in ("project", "instance", "database"):
    ap.add_argument(f"--{k}", required=True)
ap.add_argument("--hours", type=int, default=24)
ap.add_argument("--limit", type=int, default=50)
ap.add_argument("--out", default="queries_from_spanner.json")
a = ap.parse_args()

db = spanner.Client(project=a.project).instance(a.instance).database(a.database)
out = []
with db.snapshot() as snap:  # SPANNER_SYS needs a single-use read-only snapshot
    rows = snap.execute_sql(SQL, params={"hours": a.hours, "limit": a.limit},
                            param_types={"hours": spanner.param_types.INT64,
                                         "limit": spanner.param_types.INT64})
    import re
    for text, trunc, fp, ex, lat, cpu, scanned, nrows in rows:
        names = sorted(set(re.findall(r"@(\w+)", text or "")))
        q = dict(name=f"prod_{fp}", sql=text, enabled=bool(text) and not trunc and
                 (text or "").lstrip().upper().startswith(("SELECT", "WITH")),
                 prod=dict(executions=ex, avg_latency_ms=round((lat or 0) * 1000, 1),
                           avg_cpu_ms=round((cpu or 0) * 1000, 1),
                           avg_rows_scanned=scanned, avg_rows=nrows))
        if names:
            q["param_sets"] = [{k: "FILL_ME" for k in names}]
        out.append(q)
json.dump(out, open(a.out, "w"), indent=2, default=str)
print(f"{len(out)} queries -> {a.out}")
