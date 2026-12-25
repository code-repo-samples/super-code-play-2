"""Auto-heal: (1) deterministic code fixes for mechanical checklist failures, (2) rule-based diagnosis of run failures.
Never loosens SLAs/thresholds/checks, never changes hosts, never overwrites the original."""
import difflib, re
import generate, review, names
from cfg import CFG

def _flow_stats(t):
    i = t.find("export default function")
    m = re.compile(r"\{").search(t, i) if i >= 0 else None
    body = review._bal(t, i, r"\{") if m else ""
    return len(re.findall(r"sendRequest\(", body)), sum(float(x) for x in re.findall(r"\bsleep\(\s*([\d.]+)", body))

def _fmt(x): return str(int(x)) if float(x).is_integer() else str(x)

def fix_text(t):
    applied = []
    # A4 plain fallbackPath -> import.meta.resolve
    n = re.sub(r"(fallbackPath\s*:\s*)(['\"][^'\"]+['\"])", r"\1import.meta.resolve(\2)", t)
    if n != t: t = n; applied.append("A4")
    # A5 handleSummary exact
    canon = "export function handleSummary(data) {\n  return handleSummaryWrapper(data, SLA_JSON);\n}"
    n = re.sub(r"export\s+function\s+handleSummary\s*\(\s*data\s*\)\s*\{.*?\n\}", canon, t, count=1, flags=re.S)
    if n != t and not re.search(r"function\s+handleSummary\s*\(\s*data\s*\)\s*\{\s*return\s+handleSummaryWrapper\(\s*data\s*,\s*SLA_JSON\s*\)\s*;?\s*\}", t): t = n; applied.append("A5")
    # B6 custom metrics export
    if not re.search(r"export\s*\{[^}]*httpErrorRate", t):
        m = re.search(r"import\s*\{[^}]*\}\s*from\s*['\"]([^'\"]*performance-framework[^'\"]*)['\"];?", t, re.S)
        if m:
            add = f"\n\n// — Custom Metrics —\nexport {{ httpErrorRate, slowResponses, requestElapsed }} from '{m.group(1)}';"
            t = t[:m.end()] + add + t[m.end():]; applied.append("B6")
    # B5 requestPolicy numbers
    nreq, think = _flow_stats(t)
    if re.search(r"requestPolicy\s*:", t) and nreq:
        n = re.sub(r"(requestsPerIteration\s*:\s*)[\d.]+", lambda m: m.group(1) + str(nreq), t)
        if CFG.get("review", {}).get("strict_think_time"): n = re.sub(r"(thinkTimeSeconds\s*:\s*)[\d.]+", lambda m: m.group(1) + _fmt(think), n)
        if n != t: t = n; applied.append("B5")
    # C1 service-specific profile env var
    sv = re.search(r"BASE_([A-Z0-9_]+)_URL", t)
    if sv and re.search(r"__ENV\.TEST_PROFILE\b", t):
        t = re.sub(r"__ENV\.TEST_PROFILE\b", f"__ENV.{sv.group(1)}_TEST_PROFILE", t); applied.append("C1")
    # C2/C3 missing scenario cases
    i = t.find("function selectScenarios")
    if i >= 0:
        sel = review._bal(t, i, r"\{"); add = ""
        miss = [p for p in CFG.get("review", {}).get("required_profiles", ["smoke", "warmup", "load", "stress", "extreme_stress", "spike"]) if p in ("smoke", "warmup", "load", "stress", "extreme_stress", "spike") and not re.search(rf"case\s+['\"]{p}['\"]", sel)]
        ph = generate.CFG["profiles"]; fn = {"load": "loadProfile", "stress": "stressProfile", "extreme_stress": "stressProfile", "spike": "spikeProfile"}
        for p in miss:
            if p == "smoke": add += "    case 'smoke':\n      return {\n        smoke_test: {\n          executor: 'per-vu-iterations',\n          vus: 1,\n          iterations: 1,\n          tags: { test_type: 'smoke' },\n        },\n      };\n"
            elif p == "warmup": add += "    case 'warmup':\n      return warmupProfile();\n"
            else: add += f"    case '{p}':\n      return {fn[p]}({generate.js(ph[p], 3)});\n"
        d = sel.find("default:")
        if miss and d >= 0:
            pos = i + t[i:].find(sel) + d; t = t[:pos] + add + "    " + t[pos:].lstrip(" "); applied.append("C2" + ("/C3" if "smoke" in miss else ""))
    return t, applied

DIAG = [
 (r"Missing SLA for ([\w.\-]+): need numeric", "SLA entry not filled in", "Put the agreed p95_ms and error_rate for '{0}' in the SLA JSON, or for a smoke run set <SVC>_ALLOW_NO_SLA=true."),
 (r"Missing or invalid P90 SLA for ([\w.\-]+)", "SLA entry missing a numeric p90", "Add a numeric p90 (ms) for '{0}' to the SLA JSON; the request handler requires it. Value must come from the agreed SLA."),
 (r"Missing SLA for ([\w.\-]+)", "SLA entry missing", "Add an SLA entry for '{0}' to the SLA JSON (values must come from the agreed SLA - not guessed)."),
 (r"([A-Z0-9_]+) is required", "Required env var not set", "Set env var {0} for the run."),
 (r"must contain at least one data row|must contain non-empty", "CSV empty or column missing", "Check the CSV file name (cloud prefix aws_/gcp_), data dir and required columns."),
 (r"no such host|lookup .* on|dial tcp: lookup", "Host does not resolve", "Check BASE_<SVC>_URL spelling, VPN/DNS, and that it is on the allowlist."),
 (r"connection refused|connect: connection", "Connection refused", "Target not reachable from this runner/VPN; check host, port, firewall."),
 (r"x509|certificate", "TLS/certificate problem", "Install the corporate CA on the runner or use the correct host; do not disable verification silently."),
 (r"(?i)request timeout|i/o timeout|context deadline", "Request timeouts", "Raise <SVC>_REQUEST_TIMEOUT_SECONDS for a one-off check; if consistently slow it is a backend finding, not a script bug."),
 (r"Unsupported .*_TEST_PROFILE", "Profile name not supported", "Use smoke, warmup, load, stress, extreme_stress or spike."),
 (r"SyntaxError|ReferenceError|TypeError|GoError|is not a function|not defined", "Script/runtime error", "Read the first error line; likely a typo, missing import, or a framework export name that differs."),
 (r"could not (open|resolve)|cannot find module|no such file", "Import path wrong", "Fix the relative path for the framework/profiles/SLA import (depends on folder depth)."),
]

def diagnose(v):
    out = []
    for name, st in (v.get("statuses") or {}).items():
        for code, n in st.items():
            c = str(code)
            if c in ("401", "403"): out.append({"where": name, "symptom": f"HTTP {c} x{n}", "cause": "auth missing/expired or wrong env var", "proposed_fix": "Refresh/verify the Authorization env var value; confirm the account has access.", "auto": False})
            elif c == "404": out.append({"where": name, "symptom": f"HTTP 404 x{n}", "cause": "wrong path, version or base URL", "proposed_fix": "Compare the URL with the source curl/HAR; check BASE host and path params.", "auto": False})
            elif c in ("400", "422"): out.append({"where": name, "symptom": f"HTTP {c} x{n}", "cause": "payload/params rejected", "proposed_fix": "Re-record the request; check recorded IDs/dates are still valid.", "auto": False})
            elif c.startswith("5"): out.append({"where": name, "symptom": f"HTTP {c} x{n}", "cause": "server-side error - NOT a script bug", "proposed_fix": "Report to the service team with the request details; do not change the script.", "auto": False})
            elif c == "0": out.append({"where": name, "symptom": f"no response x{n}", "cause": "timeout/DNS/connection failure", "proposed_fix": "See console diagnosis below.", "auto": False})
    for k, n in (v.get("failed_checks") or {}).items():
        out.append({"where": k, "symptom": f"check failed x{n}", "cause": "response differs from expectation", "proposed_fix": "Compare the expected status/field with a real response; update the check only if the API contract legitimately changed (never to hide a failure).", "auto": False})
    for g in (v.get("console_errors") or {}).get("top", []):
        for pat, cause, fix in DIAG:
            m = re.search(pat, g["sample"])
            if m: out.append({"where": "console", "symptom": g["sample"][:120], "cause": cause, "proposed_fix": fix.format(*(m.groups() or ("",))), "auto": False}); break
    return out

def heal(text):
    before = review.review(text)
    if review.is_native(text):
        return {"text": text, "applied": [], "before": before["score"], "after": before["score"], "remaining": [f["id"] for f in before["fails"]], "diff": ""}
    new, applied = fix_text(names.to_canonical(text)); new = names.from_canonical(new)
    after = review.review(new)
    ok = after["score"] >= before["score"] and applied
    diff = "".join(difflib.unified_diff(text.splitlines(1), new.splitlines(1), "original", "healed", n=1))
    return {"text": new if ok else text, "applied": applied if ok else [], "before": before["score"], "after": after["score"] if ok else before["score"],
            "remaining": [f["id"] for f in (after if ok else before)["fails"]], "diff": diff[:3000]}
