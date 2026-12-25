import json, re, subprocess, tempfile, collections
from pathlib import Path
import digest

def validate(script, env=None, timeout=120, workdir=None):
    """Run ONE iteration with 1 VU, thresholds off, and return a compact verdict."""
    run = Path(tempfile.mkdtemp(prefix="validate_", dir=workdir))
    txt = Path(script).read_text(); pv = re.search(r"__ENV\.([A-Z0-9_]+_TEST_PROFILE)", txt)
    cmd = ["k6", "run", "--no-thresholds", "--out", f"json={run / 'points.json'}", "-e", f"{pv.group(1) if pv else 'TEST_PROFILE'}=smoke"]
    if "scenarios" not in txt: cmd += ["--vus", "1", "--iterations", "1"]
    for k, v in (env or {}).items(): cmd += ["-e", f"{k}={v}"]
    try: r = subprocess.run(cmd + [str(script)], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired: return {"ok": False, "error": f"timeout after {timeout}s"}
    except FileNotFoundError: return {"ok": False, "error": "k6 not found on PATH"}
    console = r.stdout + "\n" + r.stderr
    (run / "console.txt").write_text(console)
    status, failed, passed = collections.defaultdict(collections.Counter), collections.Counter(), 0
    if (run / "points.json").exists():
        for line in open(run / "points.json"):
            try: o = json.loads(line)
            except Exception: continue
            if o.get("type") != "Point": continue
            m, d = o["metric"], o["data"]; t = d.get("tags", {})
            if m == "http_reqs": status[t.get("txn") or t.get("name", "?")][t.get("status", "?")] += 1
            elif m == "checks":
                if d["value"] == 0: failed[t.get("check", "?")] += 1
                else: passed += 1
    return {"ok": r.returncode == 0 and not failed, "exit_code": r.returncode,
            "statuses": {k: dict(v) for k, v in status.items()},
            "failed_checks": dict(failed.most_common(10)), "checks_passed": passed,
            "console_errors": digest.digest_text(console, top=5), "run_dir": str(run)}
