import json, os, re, subprocess, time
from pathlib import Path
from mcp.server.fastmcp import FastMCP
import heal, specs, generate, review, report, report_md, gcp, runs, guard, digest, validate
import validate as validate_mod

BASE = Path(__file__).parent
WORK = Path(os.environ.get("K6_WORKDIR", BASE / "workspace")); WORK.mkdir(exist_ok=True, parents=True)
mcp = FastMCP("k6-toolkit")

def _p(path): p = Path(path); return p if p.is_absolute() else WORK / p

@mcp.tool()
@guard.audit
def generate_k6_script(source: str, domain: str = "", service: str = "", output_path: str = "script.js", overwrite: bool = False, source_type: str = "auto",
                       har_keep: str = "document,xhr,fetch", csv_file: str = "", csv_columns: list[str] | None = None, think_seconds: float = -1, csv_mode: str = "random", auth_mode: str = "") -> str:
    """Generate a k6 script in the enterprise scaffold from a curl command, URL, HAR file (static assets removed), or Postman collection. source = curl text, URL, or file path."""
    src = str(_p(source)) if (WORK / source).exists() else source
    sp, kind, dropped, notes = specs.load(src, source_type, tuple(x.strip() for x in har_keep.split(",")))
    if not sp: return json.dumps({"error": "no requests found (check har_keep / source)", "dropped": dropped})
    out = _p(output_path)
    r = generate.generate(sp, domain, service, csv_file, csv_columns, think_seconds, csv_mode, auth_mode or None, out.parent)
    if out.exists() and not overwrite: return json.dumps({"refused": True, "reason": f"{out} exists; pass overwrite=true or choose another output_path"})
    out.parent.mkdir(parents=True, exist_ok=True); out.write_text(r["script"])
    return json.dumps({"written": str(out), "source": kind, "requests": len(sp), "dropped_assets": dropped, "transactions": r["transactions"], "env_vars": r["env_vars"],
                       "sla_entries_needed": r["sla_entries_needed"], "notes": notes + r["notes"]}, separators=(",", ":"))

@mcp.tool()
@guard.audit
def review_script(script_path: str, as_json: bool = False) -> str:
    """Strict static review against the enterprise checklist (A1-D3, 100 pts, acceptance gate). Returns the review in the standard markdown format."""
    rv = review.review(_p(script_path).read_text())
    return json.dumps({k: rv[k] for k in ("score", "band", "gate")} | {"fails": [f["id"] for f in rv["fails"]]}) if as_json else review.render_md(rv, script_path)

@mcp.tool()
@guard.audit
def heal_script(script_path: str, validate: bool = False, extra_env: dict[str, str] | None = None) -> str:
    """Auto-heal a k6 script: deterministic fixes for mechanical checklist failures (written to workspace/healed/, original untouched) and, if validate=true, a one-iteration run with a rule-based diagnosis of failures. Never loosens SLAs/checks."""
    src = _p(script_path); r = heal.heal(src.read_text()); out = {"before": r["before"], "after": r["after"], "applied": r["applied"], "remaining_manual": r["remaining"]}
    if r["applied"]:
        dst = WORK / "healed" / src.name; dst.parent.mkdir(parents=True, exist_ok=True); dst.write_text(r["text"]); out["healed_copy"] = str(dst); out["diff"] = r["diff"]
    if validate:
        target = Path(out.get("healed_copy", src)); bad = guard.check_urls(target.read_text() + " ".join((extra_env or {}).values()))
        if bad: out["validate"] = {"refused": True, "hosts": bad}
        else:
            v = validate_mod.validate(target, extra_env, workdir=WORK); out["validate"] = {"ok": v.get("ok"), "run_dir": v.get("run_dir"), "diagnosis": heal.diagnose(v)}
    return json.dumps(out, separators=(",", ":"))

@mcp.tool()
@guard.audit
def result_summary(run_dir: str, script_path: str, sla_path: str = "", profile: str = "", environment: str = "") -> str:
    """Create the standard markdown report (report.md, plus report.json/html used by compare_runs) from a run folder, the script and the SLA JSON. Returns verdict + path only."""
    d = _p(run_dir)
    out = report_md.build(d / "points.json", str(_p(script_path)), str(_p(sla_path)) if sla_path else "", profile, environment, str(d / "report.md"))
    res = report.build_report(d / "points.json", d / "summary.json" if (d / "summary.json").exists() else None, str(d / "report.html"))  # also feeds compare_runs
    (d / "report.json").write_text(json.dumps(res))
    return json.dumps(out, separators=(",", ":"))

@mcp.tool()
@guard.audit
def run_k6(script_path: str, profile: str = "smoke", extra_env: dict[str, str] | None = None, vus: int = 0, duration: str = "", iterations: int = 0) -> str:
    """Run k6 with profile smoke|load|spike|ramping|stress (optional vus/duration/iterations override the profile). Refuses hosts not on the allowlist. Saves points + summary JSON in a run folder."""
    script_text = _p(script_path).read_text() + " ".join((extra_env or {}).values())
    bad = guard.check_urls(script_text)
    if bad: return json.dumps({"refused": True, "reason": "Hosts not on allowlist (config/allowed_hosts.txt)", "hosts": bad})
    run = WORK / "runs" / time.strftime("%Y%m%d_%H%M%S"); run.mkdir(parents=True)
    stext = _p(script_path).read_text(); pv = re.search(r"__ENV\.([A-Z0-9_]+_TEST_PROFILE)", stext); cmd = ["k6", "run", "-e", f"{pv.group(1) if pv else 'TEST_PROFILE'}={profile}", "--out", f"json={run/'points.json'}",
           "--summary-export", str(run / "summary.json")]
    for k, v in (extra_env or {}).items(): cmd += ["-e", f"{k}={v}"]
    if "scenarios" not in stext:
        if vus: cmd += ["--vus", str(vus)]
        if duration: cmd += ["--duration", duration]
        if iterations: cmd += ["--iterations", str(iterations)]
    try: r = subprocess.run(cmd + [str(_p(script_path))], capture_output=True, text=True)
    except FileNotFoundError: return json.dumps({"error": "k6 not found on PATH - install k6 (https://k6.io) and restart VS Code"})
    (run / "console.txt").write_text(r.stdout + r.stderr)
    return json.dumps({"run_dir": str(run), "exit_code": r.returncode, "tail": (r.stdout + r.stderr)[-1500:]}, indent=2)

@mcp.tool()
@guard.audit
def spanner_stats(kind: str = "top_queries") -> str:
    """Spanner SPANNER_SYS stats (no Monitoring API needed). kind: top_queries | lock_waits | txn_stats."""
    return json.dumps(gcp.spanner_query(gcp.QUERIES[kind]), indent=2)

@mcp.tool()
@guard.audit
def cloud_run_info(service: str, region: str) -> str:
    """Cloud Run service config (concurrency, CPU/memory, scaling) via gcloud."""
    return json.dumps(gcp.cloud_run_describe(service, region), indent=2)

@mcp.tool()
@guard.audit
def validate_script(script_path: str, extra_env: dict[str, str] | None = None) -> str:
    """Run ONE iteration (1 VU, thresholds off) and return a compact verdict: status codes per transaction, failed checks, top errors. Use this instead of running k6 and reading raw output."""
    text = _p(script_path).read_text() + " ".join((extra_env or {}).values())
    bad = guard.check_urls(text)
    if bad: return json.dumps({"refused": True, "hosts": bad})
    return json.dumps(validate.validate(_p(script_path), extra_env, workdir=WORK), separators=(",", ":"))

@mcp.tool()
@guard.audit
def log_digest(file_path: str, top: int = 10) -> str:
    """Condense a large log: groups similar error/warn lines, masks secrets, returns counts and one sample each. Use before analysing any log."""
    return json.dumps(digest.digest_file(_p(file_path), min(top, 20)), separators=(",", ":"))

@mcp.tool()
@guard.audit
def fetch_runs(repo: str, workflow: str, n: int = 5, artifact: str = "k6-results", branch: str = "", run_ids: list[str] | None = None) -> str:
    """Download k6 artifacts of the last n GitHub Actions runs (or specific run_ids) using the gh CLI. repo = owner/name."""
    return json.dumps(runs.fetch_runs(repo, workflow, WORK / "runs" / "gh", n, artifact, branch or None, run_ids), indent=2)

@mcp.tool()
@guard.audit
def compare_runs(run_dirs: list[str] | None = None, last_n: int = 5, tolerance_pct: float = 10.0) -> str:
    """Compare the latest run against the mean of earlier runs (per transaction p95 and error %). Defaults to downloaded GitHub runs."""
    dirs = [str(_p(d)) for d in run_dirs] if run_dirs else [str(d) for d in sorted((WORK / "runs" / "gh").glob("*")) if (d / "report.json").exists()][-last_n:]
    return json.dumps(runs.compare_runs(dirs, tolerance_pct, str(WORK / "runs" / "comparison.html")), indent=2)

if __name__ == "__main__":
    mcp.run()
