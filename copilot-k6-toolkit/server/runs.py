import json, shutil, statistics, subprocess
from pathlib import Path
import report

def _gh(args):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if r.returncode: raise RuntimeError(r.stderr.strip())
    return r.stdout

def _ensure_report(d: Path):
    if (d / "report.json").exists(): return True
    if (d / "points.json").exists():
        res = report.build_report(d / "points.json", d / "summary.json" if (d / "summary.json").exists() else None, str(d / "report.html"))
        (d / "report.json").write_text(json.dumps(res)); return True
    return False

def fetch_runs(repo, workflow, dest, n=5, artifact="k6-results", branch=None, run_ids=None):
    """Download k6 artifacts for the last n completed runs (or explicit run_ids) via gh CLI."""
    dest = Path(dest); dest.mkdir(parents=True, exist_ok=True)
    if run_ids:
        runs = [{"databaseId": int(i), "createdAt": "", "conclusion": "", "headSha": "", "headBranch": ""} for i in run_ids]
    else:
        args = ["run", "list", "-R", repo, "--workflow", workflow, "--limit", str(n), "--status", "completed",
                "--json", "databaseId,conclusion,createdAt,headSha,headBranch"]
        if branch: args += ["--branch", branch]
        runs = json.loads(_gh(args))
    out = []
    for r in runs:
        d = dest / str(r["databaseId"])
        if not d.exists():
            try: _gh(["run", "download", str(r["databaseId"]), "-R", repo, "-n", artifact, "-D", str(d)])
            except RuntimeError as e:
                out.append({"run": r["databaseId"], "error": str(e)}); shutil.rmtree(d, ignore_errors=True); continue
        (d / "meta.json").write_text(json.dumps(r))
        out.append({"run": r["databaseId"], "dir": str(d), "has_report": _ensure_report(d), "conclusion": r["conclusion"]})
    return out

def _load(d: Path):
    rep = json.loads((d / "report.json").read_text())
    meta = json.loads((d / "meta.json").read_text()) if (d / "meta.json").exists() else {}
    return {"name": d.name, "created": meta.get("createdAt", d.name), "meta": meta,
            "tx": {t["txn"]: t for t in rep["transactions"]}, "total": rep["total_requests"]}

def compare_runs(run_dirs, tolerance_pct=10.0, out_html=None):
    runs = [_load(Path(d)) for d in run_dirs]
    runs.sort(key=lambda r: r["created"])
    if len(runs) < 2: return {"error": "Need at least 2 runs with report.json"}
    latest, prev = runs[-1], runs[:-1]
    rows, regressions = [], []
    for name, t in latest["tx"].items():
        hist = [r["tx"][name] for r in prev if name in r["tx"]]
        if not hist: rows.append({"txn": name, "note": "new transaction"}); continue
        base_p95 = statistics.mean(h["p95"] for h in hist); base_err = statistics.mean(h["error_pct"] for h in hist)
        delta = 100 * (t["p95"] - base_p95) / base_p95 if base_p95 else 0
        row = {"txn": name, "p95_latest": round(t["p95"]), "p95_baseline": round(base_p95), "p95_delta_pct": round(delta, 1),
               "err_latest": round(t["error_pct"], 2), "err_baseline": round(base_err, 2)}
        row["regression"] = delta > tolerance_pct or t["error_pct"] - base_err > 0.5
        rows.append(row)
        if row["regression"]: regressions.append(name)
    trend = [{"run": r["name"], "created": r["created"], "requests": r["total"],
              "worst_p95": round(max((t["p95"] for t in r["tx"].values()), default=0))} for r in runs]
    res = {"latest": latest["name"], "baseline_runs": [r["name"] for r in prev], "tolerance_pct": tolerance_pct,
           "regressions": regressions, "transactions": rows, "trend": trend}
    if out_html:
        h = ["<html><body style='font-family:sans-serif;margin:24px'><h1>k6 run comparison</h1>",
             f"<p>Latest run <b>{latest['name']}</b> vs mean of {len(prev)} previous. Tolerance {tolerance_pct}%</p>",
             "<table border=1 cellpadding=6 style='border-collapse:collapse'><tr><th>Transaction</th><th>P95 now</th><th>P95 base</th><th>Delta %</th><th>Err now</th><th>Err base</th><th></th></tr>"]
        for r in rows:
            if "note" in r: h.append(f"<tr><td>{r['txn']}</td><td colspan=6>{r['note']}</td></tr>"); continue
            c = "background:#fdd" if r["regression"] else ""
            h.append(f"<tr style='{c}'><td>{r['txn']}</td><td>{r['p95_latest']}</td><td>{r['p95_baseline']}</td><td>{r['p95_delta_pct']}</td><td>{r['err_latest']}</td><td>{r['err_baseline']}</td><td>{'REGRESSION' if r['regression'] else 'ok'}</td></tr>")
        h.append("</table><h2>Trend (worst P95 per run)</h2><table border=1 cellpadding=6 style='border-collapse:collapse'><tr><th>Run</th><th>Created</th><th>Requests</th><th>Worst P95 ms</th></tr>")
        for t in trend: h.append(f"<tr><td>{t['run']}</td><td>{t['created']}</td><td>{t['requests']}</td><td>{t['worst_p95']}</td></tr>")
        h.append("</table></body></html>")
        Path(out_html).write_text("".join(h)); res["report"] = out_html
    return res
