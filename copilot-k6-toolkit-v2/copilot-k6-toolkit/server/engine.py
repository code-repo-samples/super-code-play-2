"""One pipeline for every input type and both clients (MCP server and CLI):
load -> normalise/correlate -> verify framework -> render -> static review -> k6 syntax check."""
import json, os, re, shutil, subprocess
from pathlib import Path
from urllib.parse import urlparse
import specs, prose, correlate, framework, generate, native, review
from cfg import CFG

SKIP_LABELS = {"api", "www", "dev", "qa", "uat", "test", "stage", "staging", "sit", "perf"}

def _service(url):
    host = urlparse(url).hostname or ""
    if host == "relative.invalid" or re.fullmatch(r"[\d.]+|localhost|\[?[0-9a-f:]+\]?", host): return "svc"
    labels = [x for x in host.split(".")[:-1] if x not in SKIP_LABELS] or ["svc"]
    return re.sub(r"[^A-Za-z0-9]+", "_", labels[0]).strip("_").lower() or "svc"

def syntax_check(path, required_env, svc):
    """'k6 inspect' with dummy values: parses and runs the init context only, sends no requests."""
    if not shutil.which("k6"): return "not run (k6 not found)"
    cmd = ["k6", "inspect", "-e", f"{svc}_ALLOW_NO_SLA=true", "-e", f"{svc}_TEST_PROFILE=smoke"]
    for k in required_env: cmd += ["-e", f"{k}={'https://placeholder.invalid' if k.startswith('BASE_') else 'placeholder'}"]
    try: r = subprocess.run(cmd + [str(path)], capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired: return "not run (k6 inspect timed out)"
    return "passed" if r.returncode == 0 else "failed: " + (r.stderr or r.stdout).strip()[-400:]

def create(source, out, domain="", service="", source_type="auto", mode="auto", overwrite=False, har_keep=("document", "xhr", "fetch"),
           csv_file="", csv_columns=None, think=-1, csv_mode="random", auth_mode=""):
    out = Path(out).resolve()
    if mode not in ("auto", "framework", "native"): return {"error": "mode must be auto, framework or native"}
    try: sp, kind, dropped, notes = specs.load(source, source_type, tuple(har_keep))
    except prose.NeedsInput as e: return {"needs_input": e.questions, "written": None}
    if not sp: return {"error": "no requests found (check har_keep / source)", "dropped": dropped}
    service = service or _service(sp[0]["url"]); domain = domain or "app"
    svc = re.sub(r"[^A-Za-z0-9]+", "_", service).upper()
    flow = correlate.prepare(sp, svc, kind, tuple(csv_columns or ()))
    tx = generate.transaction_names(flow["specs"], domain, service)

    fw = framework.check(out.parent, csv=bool(csv_file), basic=auth_mode == "csv_basic")
    if mode == "framework" and not fw["available"]:
        return {"error": "framework mode requested but the framework is not usable; nothing was written", "framework_missing": fw["missing"],
                "options": ["add the missing framework files/exports, or fix 'paths'/'names' in config/standard.json", "run again with mode=native"]}
    selected = "framework" if mode != "native" and fw["available"] else "native"
    if out.exists() and not overwrite: return {"refused": True, "reason": f"{out} exists; pass overwrite=true or choose another output_path"}

    extra = {}
    if selected == "framework":
        r = generate.generate(flow, tx, domain, service, csv_file, csv_columns, think, csv_mode, auth_mode or None, out.parent)
    else:
        r = native.render(flow, tx, domain, service, think, csv_file, csv_columns, csv_mode)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(r["script"], encoding="utf-8")

    if selected == "native":
        sla = out.parent / f"{svc.lower()}_sla.json"
        if not sla.exists(): sla.write_text(json.dumps(r["sla_template"], indent=2) + "\n", encoding="utf-8")
        extra = {"sla_file": str(sla), "syntax_validation": syntax_check(out, r["required_env"], svc)}
        sla_needed = [{"transaction": t, "fields": {"p95_ms": "milliseconds", "error_rate": "fraction 0-1"}, "status": "not provided"} for t in tx]
    else:
        extra = {"syntax_validation": "not run (framework imports need your repo; use validate)"}
        sla_needed = [{"transaction": t, "fields": {"p90": "milliseconds"}, "status": "check your SLA file"} for t in tx]
    rv = review.review(r["script"])
    if selected == "framework": fw_info = {"status": "used"}
    elif mode == "native": fw_info = {"status": "not used (mode=native)"}
    else:
        fw_info = {"status": "NOT PRESENT - generated a standalone native k6 script instead", "missing": fw["missing"],
                   "options": ["keep the native script", "add the missing files/exports (or write the script inside the repo that has them) and run again with overwrite=true"]}
    steps = [f"{s['method']} {urlparse(s['url']).path or '/'}" + "".join(f" -> {v}" for v in s["produces"]) for s in flow["specs"]]
    hosts = sorted({urlparse(s["url"]).hostname for s in flow["specs"]} - {None, "relative.invalid"})
    res = {"written": str(out), "mode": selected, "source": kind, "framework": fw_info, "flow": steps, "transactions": tx,
           "assumptions": notes + flow["assumptions"], "unresolved": flow["unresolved"], "env_vars": r["env_vars"],
           "sla_entries_needed": sla_needed, "external_hosts": hosts,
           "static_review": {"score": rv["score"], "gate": "PASS" if rv["gate"] else "FAIL", "fails": [f["id"] for f in rv["fails"]]},
           "runtime_smoke": "not run", "notes": r["notes"], **extra}
    if dropped: res["dropped_assets"] = dropped
    return res
