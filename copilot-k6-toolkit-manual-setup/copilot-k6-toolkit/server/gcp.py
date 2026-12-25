import json, subprocess, os

def spanner_query(sql):
    from google.cloud import spanner
    c = spanner.Client(project=os.environ["GCP_PROJECT"])
    db = c.instance(os.environ["SPANNER_INSTANCE"]).database(os.environ["SPANNER_DATABASE"])
    with db.snapshot() as s:
        rs = s.execute_sql(sql)
        rows = list(rs)
        cols = [f.name for f in rs.fields]
    return [dict(zip(cols, [str(x) for x in r])) for r in rows]

QUERIES = {
    "top_queries": "SELECT TEXT, EXECUTION_COUNT, AVG_LATENCY_SECONDS, AVG_CPU_SECONDS, AVG_ROWS FROM SPANNER_SYS.QUERY_STATS_TOP_10MINUTE ORDER BY INTERVAL_END DESC, AVG_CPU_SECONDS * EXECUTION_COUNT DESC LIMIT 15",
    "lock_waits": "SELECT ROW_RANGE_START_KEY, LOCK_WAIT_SECONDS FROM SPANNER_SYS.LOCK_STATS_TOP_10MINUTE ORDER BY INTERVAL_END DESC, LOCK_WAIT_SECONDS DESC LIMIT 15",
    "txn_stats": "SELECT FPRINT, COMMIT_ATTEMPT_COUNT, COMMIT_ABORT_COUNT, AVG_TOTAL_LATENCY_SECONDS FROM SPANNER_SYS.TXN_STATS_TOP_10MINUTE ORDER BY INTERVAL_END DESC, AVG_TOTAL_LATENCY_SECONDS DESC LIMIT 15",
}

def cloud_run_describe(service, region):
    out = subprocess.run(["gcloud", "run", "services", "describe", service, "--region", region,
                          "--project", os.environ.get("GCP_PROJECT", ""), "--format=json"],
                         capture_output=True, text=True)
    if out.returncode: return {"error": out.stderr}
    d = json.loads(out.stdout); t = d["spec"]["template"]
    return {"containerConcurrency": t["spec"].get("containerConcurrency"),
            "annotations": t["metadata"].get("annotations", {}),
            "resources": t["spec"]["containers"][0].get("resources")}
