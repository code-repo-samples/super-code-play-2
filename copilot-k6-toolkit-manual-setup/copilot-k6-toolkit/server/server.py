import json, os, re, subprocess, time
from pathlib import Path
from urllib.parse import urlparse
from mcp.server.fastmcp import FastMCP
import heal, specs, generate, native, framework, review, report, report_md, gcp, runs, guard, digest, validate
import validate as validate_mod

BASE = Path(__file__).parent
WORK = Path(os.environ.get("K6_WORKDIR", BASE / "workspace")); WORK.mkdir(exist_ok=True, parents=True)
mcp = FastMCP("k6-toolkit")

def _p(path): p = Path(path); return p if p.is_absolute() else WORK / p

def _source_input(source):
    """Resolve a short file-path argument without treating multiline prose as a filename."""
    if not isinstance(source, str) or len(source) > 240 or "\n" in source or "\r" in source or "\x00" in source:
        return source
    try:
        candidate = Path(source)
        if not candidate.is_absolute():
            candidate = WORK / candidate
        return str(candidate) if candidate.is_file() else source
    except OSError:
        return source

@mcp.tool()
@guard.audit
def generate_k6_script(source: str, domain: str = "", service: str = "", output_path: str = "script.js", overwrite: bool = False, source_type: str = "auto",
                       har_keep: str = "document,xhr,fetch", csv_file: str = "", csv_columns: list[str] | None = None, think_seconds: float = -1,
                       csv_mode: str = "random", auth_mode: str = "", generation_mode: str = "auto") -> str:
    """Generate k6 from curl, URL, HAR, Postman or prose. Auto uses the enterprise framework only after manifest/file/export/SLA verification; otherwise it generates portable native k6."""
    src = _source_input(source)
    sp, kind, dropped, notes, metadata = specs.load(src, source_type, tuple(x.strip() for x in har_keep.split(",")))
    if not sp:
        return json.dumps({"error": "No HTTP operations were generated.", "source": kind, "dropped": dropped,
                           "notes": notes, "endpoint_definitions": metadata.get("endpoints", []),
                           "action_required": "Standalone URLs are endpoint definitions by default. Add an HTTP method or an explicit read/retrieve/fetch/list instruction."}, separators=(",", ":"))
    out = _p(output_path)
    if generation_mode not in ("auto", "framework", "native"):
        return json.dumps({"error": "generation_mode must be auto, framework, or native"})
    if not service:
        labels = (urlparse(sp[0]["url"]).hostname or "service").split(".")
        if len(labels) > 1 and labels[0].lower() in ("api", "www", "app"):
            labels = labels[1:]
        service = re.sub(r"[^A-Za-z0-9]+", "_", "_".join(labels)).strip("_").lower() or "service"
    if think_seconds < 0:
        think_seconds = float(generate.CFG.get("default_think_seconds", 0))
    has_basic_auth = auth_mode == "csv_basic" and any(any(k.lower() == "authorization" for k in (item.get("headers") or {})) for item in sp)
    compatibility = framework.inspect(out.parent, service, needs_csv=bool(csv_file), needs_basic_auth=has_basic_auth)
    use_framework = generation_mode != "native" and compatibility["compatible"]
    framework_candidate = None
    if use_framework:
        try:
            framework_candidate = generate.generate(sp, domain, service, csv_file, csv_columns, think_seconds, csv_mode, auth_mode or None, out.parent)
            missing_sla = framework.missing_sla_entries(compatibility.get("sla_file"), framework_candidate["sla_entries_needed"])
            if missing_sla:
                compatibility["compatible"] = False
                compatibility["mode"] = "native"
                compatibility["errors"].append("Service SLA file is missing or has invalid transaction entries (numeric p90 required): " + ", ".join(missing_sla))
                compatibility["message"] = "Framework assets were found, but required SLA entries are missing; standalone native k6 will be generated instead."
                framework_candidate = None
                use_framework = False
        except Exception as exc:
            compatibility["compatible"] = False
            compatibility["mode"] = "native"
            compatibility["errors"].append(f"Framework generation could not be completed: {exc}")
            compatibility["message"] = "Framework generation failed compatibility checks; standalone native k6 will be generated instead."
            framework_candidate = None
            use_framework = False
    if use_framework and framework_candidate is not None:
        r = framework_candidate
    else:
        try:
            r = native.generate(sp, domain or "api", service, think_seconds, metadata)
        except Exception as exc:
            return json.dumps({"error": f"Native k6 fallback could not safely generate the request body: {type(exc).__name__}: {exc}",
                               "framework_compatibility": compatibility,
                               "action_required": "Use a valid JSON body or replace secret-like values with environment-variable placeholders."}, separators=(",", ":"))
        r["notes"].extend(compatibility["errors"])
        if csv_file:
            r["notes"].append("CSV parameterization was requested, but this native fallback does not consume CSV data yet. The script was generated without CSV-driven values; do not assume the CSV was applied.")
        if auth_mode == "csv_basic":
            r["notes"].append("CSV-based Basic authentication is not available in native fallback. Use environment-based credentials or enable a compatible framework with its CSV helpers.")
        if generation_mode == "framework" and not compatibility["compatible"]:
            r["notes"].append("Framework mode was requested, but compatibility could not be verified. A standalone native script was generated instead to avoid unresolved imports.")
    if out.exists() and not overwrite: return json.dumps({"refused": True, "reason": f"{out} exists; pass overwrite=true or choose another output_path"})
    out.parent.mkdir(parents=True, exist_ok=True); out.write_text(r["script"])
    return json.dumps({"written": str(out), "source": kind, "generation_mode": r.get("mode", "framework" if use_framework else "native"),
                       "requests": len(sp), "dropped_assets": dropped, "transactions": r["transactions"], "env_vars": r["env_vars"],
                       "sla_entries_needed": r["sla_entries_needed"], "framework_compatibility": compatibility,
                       "notes": notes + r["notes"], "assumptions": ["Standalone URLs are not converted into GET requests unless a read/retrieve/fetch/list operation is explicit.",
                       "Unspecified successful response status is treated as any 2xx response."] if kind == "prose" else []}, separators=(",", ":"))

@mcp.tool()
@guard.audit
def review_script(script_path: str, as_json: bool = False) -> str:
    """Run the framework checklist for enterprise scripts or a native-k6-specific checklist for standalone fallback scripts."""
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
        target = Path(out.get("healed_copy", src)); bad = guard.check_urls(target.read_text() + "\n" + guard.target_text_from_env(extra_env))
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
    """Run k6 with profile smoke|warmup|load|stress|extreme_stress|spike (optional vus/duration/iterations override simple scripts). Refuses missing or non-allowlisted target hosts. Saves points + summary JSON in a unique run folder."""
    script_text = _p(script_path).read_text() + "\n" + guard.target_text_from_env(extra_env)
    bad = guard.check_urls(script_text)
    if bad: return json.dumps({"refused": True, "reason": "Hosts not on allowlist (config/allowed_hosts.txt)", "hosts": bad})
    run = WORK / "runs" / (time.strftime("%Y%m%d_%H%M%S") + f"_{time.time_ns() % 1_000_000_000:09d}"); run.mkdir(parents=True, exist_ok=False)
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
    text = _p(script_path).read_text() + "\n" + guard.target_text_from_env(extra_env)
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
