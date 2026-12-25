"""Static review against the enterprise checklist (A1-D3, 100 pts). Deterministic: no model tokens needed."""
import json, re
from pathlib import Path
from cfg import CFG
import names as fw_names
RC = CFG.get('review', {})

def _bal(t, i, pat=r"[{(]"):
    """text from first opener at/after i to its matching closer"""
    m = re.compile(pat).search(t, i)
    if not m: return ""
    o = m.group(); c = "}" if o == "{" else ")"; d = 0
    for j in range(m.start(), len(t)):
        if t[j] == o: d += 1
        elif t[j] == c:
            d -= 1
            if d == 0: return t[m.start():j + 1]
    return t[m.start():]

FIX = {
 "A1": "Add a top banner with: Script purpose, API(s) list, Generated date (YYYY-MM-DD), ENV VARS section.",
 "A2": "Reorder sections: Banner -> imports -> custom metrics export -> DATA -> CONFIGURATION -> ENV & BASE URL -> TEST FLOW -> SUMMARY.",
 "A3": "Import order: 'k6' -> 'k6/execution' -> load-profiles.js -> performance-framework.js.",
 "A4": "fallbackPath: import.meta.resolve('<relative>/config/<service>_sla.json')",
 "A5": "export function handleSummary(data) { return handleSummaryWrapper(data, SLA_JSON); }",
 "B1": "Every group()/name:/check tag must be an exact APIS[] string and every APIS[] entry must be used.",
 "B2": "const SLA_JSON = resolveSLA({ apis: APIS, fallbackPath: ... }); then APIS.forEach(api => { if (!SLA_JSON[api]) throw new Error(...) });",
 "B3": "const REQUEST_TIMEOUT_SECONDS = resolveRequestTimeoutSeconds(__ENV.<SVC>_REQUEST_TIMEOUT_SECONDS); const sendRequest = createRequestHandler({ sla: SLA_JSON, timeoutSeconds: REQUEST_TIMEOUT_SECONDS }); use sendRequest() for every request; remove direct http.*",
 "B4": "export const options = buildOptions({ apis: APIS, scenarios: SCENARIOS, sla: SLA_JSON, requestPolicy: {...} });",
 "B5": "requestPolicy: { timeoutSeconds: REQUEST_TIMEOUT_SECONDS, requestsPerIteration: <count of sendRequest calls>, thinkTimeSeconds: <sum of sleeps> }",
 "B6": "export { httpErrorRate, slowResponses, requestElapsed } from '<framework path>';",
 "C1": "Use __ENV.<SERVICE>_TEST_PROFILE (service-specific), not TEST_PROFILE.",
 "C2": "selectScenarios must handle: smoke, warmup, load, stress, extreme_stress, spike.",
 "C3": "smoke: executor 'per-vu-iterations', vus: 1, iterations: 1, tags: { test_type: 'smoke' }",
 "D1": "Remove inline secrets; read from __ENV or CSV.",
 "D2": "Use loadCSVData; throw if empty; validate required columns for every row with a descriptive error.",
 "D3": "Strip protocol (.replace(/^https?:\\/\\//i,'')) and trailing slashes; throw if the base host env var is missing.",
}
META = [("A1","A",6,"Banner comment"),("A2","A",6,"Section ordering"),("A3","A",6,"Import ordering"),("A4","A",6,"SLA fallbackPath via import.meta.resolve"),("A5","A",6,"handleSummary exact"),
        ("B1","B",8,"APIS[] single source of truth"),("B2","B",8,"SLA via resolveSLA + enforced"),("B3","B",10,"All HTTP via createRequestHandler"),("B4","B",6,"buildOptions fields"),
        ("B5","B",4,"requestPolicy coherent"),("B6","B",4,"Custom metrics export"),("C1","C",5,"Service-specific profile env var"),("C2","C",6,"Full profile set"),("C3","C",4,"Smoke scenario"),
        ("D1","D",8,"No hardcoded secrets"),("D2","D",4,"CSV load + validation"),("D3","D",3,"Base URL normalisation")]
CATS = {"A": "Scaffold & Structure", "B": "Framework Enforcement", "C": "Profiles & Scenarios", "D": "Data & Hygiene"}

def checks(t):
    t = fw_names.to_canonical(t)
    R = {}
    def ln(p): return t[:p].count("\n") + 1
    head = "\n".join(t.splitlines()[:60]).lower()
    R["A1"] = (all(re.search(p, head) for p in (r"script|purpose|this script", r"api", r"generated", r"env\s*vars")), 1, "banner must contain Script, API(s), Generated, ENV VARS")
    mk = {"imports": re.search(r"^import ", t, re.M), "metrics": re.search(r"export\s*\{[^}]*httpErrorRate", t), "data": re.search(r"^//\s*DATA\s*$", t, re.M),
          "config": re.search(r"^//\s*CONFIGURATION\s*$", t, re.M), "env": re.search(r"^//\s*ENV\s*&", t, re.M), "flow": re.search(r"^//\s*TEST FLOW", t, re.M), "summary": re.search(r"^//\s*SUMMARY\s*$", t, re.M)}
    need = ["imports", "metrics", "config", "env", "flow", "summary"] + (["data"] if "loadCSVData(" in t else [])
    pos = [mk[k].start() for k in ["imports", "metrics", "data", "config", "env", "flow", "summary"] if mk[k]]
    R["A2"] = (all(mk[k] for k in need) and pos == sorted(pos), 1, "missing or out-of-order section(s): " + ", ".join(k for k in need if not mk[k]) if not all(mk[k] for k in need) else "sections out of order")
    imps = [(m.group(1), m.start()) for m in re.finditer(r"from\s+['\"]([^'\"]+)['\"]", t)]
    def first(sub): return next((p for s, p in imps if sub in s), None)
    ps = [first("k6") if first("k6") is not None and any(s == "k6" for s, _ in imps) else None]
    order = [next((p for s, p in imps if s == "k6"), None), next((p for s, p in imps if s == "k6/execution"), None), first("load-profiles"), first("performance-framework")]
    R["A3"] = (None not in order and order == sorted(order), 1, "need k6 -> k6/execution -> load-profiles -> performance-framework, in that order")
    R["A4"] = (bool(re.search(r"fallbackPath\s*:\s*import\.meta\.resolve\(\s*['\"]", t)), 1, "fallbackPath must use import.meta.resolve('...')")
    R["A5"] = (bool(re.search(r"function\s+handleSummary\s*\(\s*data\s*\)\s*\{\s*return\s+handleSummaryWrapper\(\s*data\s*,\s*SLA_JSON\s*\)\s*;?\s*\}", t)), 1, "handleSummary must be exactly the wrapper call")
    am = re.search(r"const\s+APIS\s*=\s*\[(.*?)\]", t, re.S); APIS = re.findall(r"['\"]([^'\"]+)['\"]", am.group(1)) if am else []
    groups = re.findall(r"group\(\s*['\"]([^'\"]+)['\"]", t); names = re.findall(r"\bname\s*:\s*['\"]([^'\"]+)['\"]", t)
    labels = re.findall(r"['\"]([^'\"]+)['\"]\s*:\s*\(\s*r\s*\)\s*=>", t)
    bad = [x for x in groups + names if x not in APIS]
    if CFG["check_label_must_equal_api"]: bad += [x for x in labels if x not in APIS]
    else: bad += [x for x in labels if not any(x.startswith(a) for a in APIS)]
    unused = [a for a in APIS if a not in groups]
    R["B1"] = (bool(APIS) and not bad and not unused, 1, f"APIS={len(APIS)}; names not in APIS: {sorted(set(bad))[:3]}; unused APIS: {unused[:3]}")
    R["B2"] = (bool(re.search(r"resolveSLA\(\s*\{[^}]*apis\s*:\s*APIS[^}]*fallbackPath", t, re.S)) and bool(re.search(r"if\s*\(\s*!\s*SLA_JSON\[[^\]]+\]\s*\)\s*\{?\s*throw", t)), 1, "resolveSLA({apis: APIS, fallbackPath}) and throw on missing SLA entry required")
    direct = re.search(r"\bhttp\.(get|post|put|patch|del|request|batch)\(|import\s+http\b", t)
    R["B3"] = (all(re.search(p, t) for p in (r"resolveRequestTimeoutSeconds\(", r"createRequestHandler\(", r"const\s+sendRequest\s*=")) and not direct and "sendRequest(" in t.split("export default", 1)[-1], direct.start() if direct else 1, "direct http.* usage" if direct else "REQUEST_TIMEOUT_SECONDS / sendRequest / createRequestHandler missing")
    bo = _bal(t, t.find("buildOptions(") if "buildOptions(" in t else 0) if "buildOptions(" in t else ""
    R["B4"] = (all(re.search(rf"\b{k}\b", bo) for k in ("apis", "scenarios", "sla", "requestPolicy")), 1, "buildOptions needs apis, scenarios, sla, requestPolicy")
    flow = _bal(t, t.find("export default function"), r"\{") if "export default function" in t else ""
    nreq = len(re.findall(r"sendRequest\(", flow)); think = sum(float(x) for x in re.findall(r"\bsleep\(\s*([\d.]+)", flow))
    rp = re.search(r"requestPolicy\s*:\s*(\{.*?\})\s*,?\s*\}\)", t, re.S); rp = rp.group(1) if rp else ""
    m1 = re.search(r"requestsPerIteration\s*:\s*([\d.]+)", rp); m2 = re.search(r"thinkTimeSeconds\s*:\s*([\d.]+)", rp)
    R["B5"] = (bool(re.search(r"timeoutSeconds\s*:\s*REQUEST_TIMEOUT_SECONDS", rp)) and bool(m1) and float(m1.group(1)) == nreq and bool(m2) and (float(m2.group(1)) == think or not RC.get("strict_think_time", False)), 1,
               f"requestsPerIteration={m1.group(1) if m1 else '?'} (actual {nreq}), thinkTimeSeconds={m2.group(1) if m2 else '?'} (actual {think:g})")
    ex = re.search(r"export\s*\{([^}]*)\}\s*from", t)
    R["B6"] = (bool(ex) and all(n in ex.group(1) for n in ("httpErrorRate", "slowResponses", "requestElapsed")), 1, "export { httpErrorRate, slowResponses, requestElapsed } missing")
    R["C1"] = (bool(re.search(r"__ENV\.[A-Z][A-Z0-9_]*_TEST_PROFILE", t)) and not re.search(r"__ENV\.TEST_PROFILE\b", t), 1, "profile env var must be <SERVICE>_TEST_PROFILE")
    sel = _bal(t, t.find("function selectScenarios"), r"\{") if "function selectScenarios" in t else ""
    miss = [p for p in RC.get("required_profiles", ["smoke", "warmup", "load", "stress", "extreme_stress", "spike"]) if not re.search(rf"case\s+['\"]{p}['\"]", sel)]
    R["C2"] = (not miss, 1, f"missing cases: {miss}")
    sm = re.search(r"case\s+['\"]smoke['\"]:(.*?)(?:case\s|default\s*:)", sel, re.S); sm = sm.group(1) if sm else ""
    R["C3"] = (all(re.search(p, sm) for p in (r"executor\s*:\s*['\"]per-vu-iterations['\"]", r"vus\s*:\s*1\b", r"iterations\s*:\s*1\b", r"test_type\s*:\s*['\"]smoke['\"]")), 1, "smoke scenario deviates")
    sec = None
    for i, line in enumerate(t.splitlines(), 1):
        if "__ENV" in line or re.search(r"\brow\.|program\.", line): continue
        if re.search(r"Bearer\s+[A-Za-z0-9\-_.]{12,}|eyJ[\w\-]{20,}|(password|passwd|secret|token|api[_-]?key)\w*\s*[:=]\s*['\"`][^'\"`$]{4,}['\"`]", line, re.I): sec = i; break
    R["D1"] = (sec is None, sec or 1, "secret-like literal")
    if "loadCSVData(" in t:
        R["D2"] = (bool(re.search(r"\.length\s*===\s*0\)\s*(\{\s*)?throw", t)) and bool(re.search(r"forEach\([^)]*\)\s*=>\s*\{[^}]*throw", t, re.S)), 1, "empty-CSV throw and per-row column validation required")
    else: R["D2"] = (True, 1, "no CSV used (N/A)")
    strip = re.search(r"replace\(\s*/\^https\?:\\/\\/\/i", t) and re.search(r"replace\(\s*/\\/\+\$/", t)
    thr = re.search(r"if\s*\(\s*!\s*BASE_HOST\s*\)\s*\{?\s*throw", t); dflt = CFG["allow_default_base_host"] and re.search(r"DEFAULT_BASE_HOST", t)
    R["D3"] = (bool(strip) and bool(thr or dflt or not RC.get("base_host_must_throw", True)), 1, "strip protocol + trailing slash and throw if base host missing")
    return R, ln

def review(text):
    if "// Generation mode: native" in text:
        return review_native(text)
    R, _ = checks(text)
    res, cats = [], {c: [0, 0] for c in CATS}
    off = set(RC.get('disabled_checks', []))
    for cid, cat, pts, title in META:
        if cid in off: continue
        ok, line, note = R[cid]; cats[cat][1] += pts
        if ok: cats[cat][0] += pts
        res.append({"id": cid, "cat": cat, "pts": pts, "title": title, "ok": ok, "line": line if not ok else None, "note": note if not ok else ""})
    mx = sum(c[1] for c in cats.values()) or 1
    score = round(100 * sum(c[0] for c in cats.values()) / mx)
    sev = lambda r: "Critical" if r["pts"] >= 8 else "High" if r["pts"] == 6 else "Medium" if r["pts"] >= 4 else "Low"
    fails = [dict(r, severity=sev(r)) for r in res if not r["ok"]]
    crit = [f for f in fails if f["severity"] == "Critical"]
    gate = score >= 85 and not crit and not any(f["id"] in ("B1", "D1") for f in fails)
    band = "Excellent" if score >= 95 else "Good" if score >= 85 else "Fair" if score >= 70 else "Poor"
    return {"score": score, "band": band, "categories": cats, "results": res, "fails": fails, "gate": gate}


def review_native(text):
    """Review standalone native-k6 output without applying framework-only rules."""
    apis_match = re.search(r"const\s+APIS\s*=\s*(\[[^;]*\])", text, re.S)
    apis = re.findall(r"['\"]([^'\"]+)['\"]", apis_match.group(1)) if apis_match else []
    groups = re.findall(r"group\(\s*['\"]([^'\"]+)['\"]", text)
    checks_count = len(re.findall(r"\bcheck\(", text))
    imports = re.findall(r"from\s+['\"]([^'\"]+)['\"]", text)
    required_profiles = ["smoke", "warmup", "load", "stress", "extreme_stress", "spike"]
    tests = [
        ("N1", "Generation banner and API registry", bool("Generated:" in text and "ENV VARS" in text and apis), "Include generated date, environment variables and transaction registry."),
        ("N2", "Portable native imports", bool(imports) and all(x.startswith("k6") for x in imports), "Use only native k6 modules; remove shared framework imports."),
        ("N3", "Transaction naming consistency", bool(apis) and set(groups) == set(apis), "Keep each transaction name consistent across APIS and group names."),
        ("N4", "Response checks", checks_count >= len(apis), "Add at least one response check for every API transaction."),
        ("N5", "Profile coverage", all(re.search(rf"case\s+['\"]{p}['\"]", text) for p in required_profiles), "Provide smoke, warmup, load, stress, extreme_stress and spike profiles."),
        ("N6", "Explicit target configuration", bool(re.search(r"BASE_[A-Z0-9_]+_URL is required", text)), "Require a target base URL through an environment variable."),
        ("N7", "No unresolved literal path placeholders", not re.search(r"/\{(?:id|[A-Za-z_][\w.-]*)\}|(?<![A-Za-z0-9_]):[A-Za-z_][\w.-]*", text), "Correlate path placeholders from a prior response or mark them unresolved."),
        ("N8", "Secret hygiene", not re.search(r"Bearer\s+[A-Za-z0-9._-]{12,}|(password|secret|token|api[_-]?key)\s*[:=]\s*['\"][^'$\"]{4,}['\"]", text, re.I), "Move credentials to environment variables; never embed secret values."),
        ("N9", "SLA transparency", "no latency/error thresholds are invented" in text.lower() and "checks: ['rate==1']" in text, "Keep the functional correctness gate; add only team-approved latency and transaction-error SLA thresholds."),
        ("N10", "Summary output", bool(re.search(r"export\s+function\s+handleSummary", text)) and "stdout" in text, "Emit a machine-readable summary to stdout; toolkit runs also save summary.json."),
    ]
    results, fails = [], []
    for cid, title, ok, fix in tests:
        row = {"id": cid, "cat": "Native k6", "pts": 10, "title": title, "ok": bool(ok), "line": None if ok else 1, "note": "" if ok else fix}
        results.append(row)
        if not ok:
            fails.append(dict(row, severity="High" if cid in ("N2", "N3", "N7", "N8") else "Medium"))
    score = round(100 * (len(tests) - len(fails)) / len(tests))
    return {"score": score, "band": "Excellent" if score >= 95 else "Good" if score >= 85 else "Fair" if score >= 70 else "Poor",
            "categories": {"Native k6": [len(tests) - len(fails), len(tests)]}, "results": results, "fails": fails,
            "gate": score >= 85 and not any(x["id"] in ("N2", "N3", "N7", "N8") for x in fails), "mode": "native"}

def render_md(rv, path="script"):
    o = [f"## Overall Score\nScore: {rv['score']}/100 - Band: {rv['band']}\n", "## Category Scores", "| Category | Score | Max |", "|---|---|---|"]
    o += [f"| {CATS.get(c, c)} | {s} | {m} |" for c, (s, m) in rv["categories"].items()]
    o.append("\n## Findings by Severity")
    for sv in ("Critical", "High", "Medium", "Low"):
        o.append(f"\n**{sv}**")
        items = [f for f in rv["fails"] if f["severity"] == sv]
        if not items: o.append("None"); continue
        for f in items:
            o += [f"- File+line: {path}:L{f['line']}", f"  - Rule violated: {f['id']} - {f['title']}", f"  - Why it matters: {f['note']}", f"  - Fix: {FIX.get(f['id'], f['note'])}"]
    steps = sorted(rv["fails"], key=lambda f: -f["pts"])
    o.append("\n## Patch Plan (to reach >= 85)")
    o += [f"{i}. [{f['id']}] {FIX.get(f['id'], f['note'])}" for i, f in enumerate(steps, 1)] or ["No patches needed."]
    o.append("\n## Fast Wins")
    o += [f"- [{f['id']}] +{f['pts']} pts: {FIX.get(f['id'], f['note'])}" for f in steps[:2]] or ["None"]
    first3 = steps[:3]
    o.append(f"\n## Acceptance Gate\n{'PASS' if rv['gate'] else 'FAIL'}")
    if not rv["gate"]: o += ["First fixes required: " + ", ".join(f["id"] for f in first3)]
    if rv.get("mode") == "native":
        o.append("\n_Native-k6 static review only; no k6 runtime validation was performed._")
    else:
        o.append("\n_Static review: framework exports and reference-script parity are not verified by this review step._")
    return "\n".join(o)
