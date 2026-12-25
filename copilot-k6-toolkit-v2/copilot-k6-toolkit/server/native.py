"""Render a standalone native-k6 script (no framework imports) that follows the same conventions."""
import json, re, time
from urllib.parse import urlparse
from cfg import CFG
from jsgen import q, template, json_literal, pad, has_header
from correlate import env_name

SEP = "// " + "=" * 50
PROFILES = ["smoke", "warmup", "load", "stress", "extreme_stress", "spike"]

def render(flow, tx, domain, service, think=None, csv_file="", csv_columns=None, csv_mode="random"):
    specs = flow["specs"]; svc = re.sub(r"[^A-Za-z0-9]+", "_", service).upper(); sl = svc.lower()
    think = CFG.get("native_think_seconds", 1) if think is None or think < 0 else think
    env_vars, notes = set(), []
    first = specs[0]["url"]
    m = re.match(r"\{\{\s*[\w.\-]+\s*\}\}", first)
    prefix = m.group(0) if m else f"{urlparse(first).scheme}://{urlparse(first).netloc}"
    hosts = {prefix: "BASE_URL"}
    for s in specs:
        if not s["url"].startswith(prefix):
            p = f"{urlparse(s['url']).scheme}://{urlparse(s['url']).netloc}"
            hosts.setdefault(p, f"BASE_URL_{len(hosts) + 1}")
    base_env = {p: f"BASE_{svc}_URL" if v == "BASE_URL" else f"BASE_{svc}_HOST{v[-1]}_URL" for p, v in hosts.items()}
    secret_hdrs, payloads, blocks = {}, [], []
    env_ids = {v["var"]: v["env"] for v in flow["variables"] if v["source"] == "env"}
    made = [v["var"] for v in flow["variables"] if v["source"] == "response"]
    for i, (s, name) in enumerate(zip(specs, tx)):
        p = next((p for p in hosts if s["url"].startswith(p)), prefix)
        url_vars = {n: (f"row.{n}" if v["source"] == "csv" else v["var"]) for n, v in s["requires"].items()}
        headers = dict(s["headers"]); body = None
        if s.get("body") and s["method"] not in ("GET", "HEAD"):
            try:
                lit = json_literal(s["body"], svc, env_vars)
                payloads.append((name, lit)); body = f"JSON.stringify(payload('{name}'))"
                if not has_header(headers, "content-type"): headers["Content-Type"] = "application/json"
            except ValueError: body = template(s["body"], prefix, "BASE_URL", svc, env_vars)
        hl = []
        for k, v in headers.items():
            if re.search(r"(authorization|token|secret|key|auth|session|cookie)", k, re.I):
                var = env_name(svc, k); secret_hdrs[var] = f"full value of the {k} header"; hl.append(f"{q(k)}: __ENV.{var}")
            else: hl.append(f"{q(k)}: {template(v, None, '', svc, env_vars)}")
        L = [f"group({q(name)}, () => {{",
             f"  const url = {template(s['url'], p, hosts[p], svc, env_vars, url_vars)};",
             f"  const res = send({q(name)}, {q(s['method'])}, url, {body or 'null'}, {('{ ' + ', '.join(hl) + ' }') if hl else '{}'}, {json.dumps(s['statuses'])});"]
        for var, field in s["produces"].items():
            L += [f"  {var} = readField(res, {q(field)});", f"  check(res, {{ {q(name + ' returns ' + field)}: () => {var} !== '' }}, {{ name: {q(name)} }});"]
        L.append("});")
        t = s.get("think", think)
        if t: L.append(f"sleep({t:g});")
        need = sorted({v["var"] for v in s["requires"].values() if v["source"] == "response"})
        if need: L = [f"if ({' && '.join(need)}) {{"] + ["  " + pad(x, 2) for x in L] + ["}"]
        blocks.append("\n".join("  " + pad(x, 2) for x in L))
    secrets = dict(flow["secrets"]); secrets.update(secret_hdrs)
    env_vars -= set(secrets)

    req = [(base_env[p], "target base URL, e.g. https://host (https:// is added if omitted)") for p in hosts]
    req += [(k, v) for k, v in sorted(secrets.items())]
    req += [(v, "existing record id") for v in env_ids.values()]
    req += [(v, "value for a {{...}} variable") for v in sorted(env_vars)]
    opt = [(f"{svc}_TEST_PROFILE", "smoke | warmup | load | stress | extreme_stress | spike (default smoke)"),
           (f"{svc}_REQUEST_TIMEOUT_SECONDS", "request timeout, default 30"),
           (f"{svc}_SLA_FILE (or SLA_FILE)", f"SLA JSON, default ./{sl}_sla.json (relative to this script)"),
           (f"{svc}_ALLOW_NO_SLA", "true = smoke only: run without latency SLAs")]
    if payloads: opt.append((f"{svc}_DATA_FILE", "JSON {transaction: body} that overrides the sample payloads"))
    banner = "\n".join([SEP, f"// Script: {domain}/{service} (native k6, standalone)", "// API(s):"] + [f"//   - {t}" for t in tx] +
                       [f"// Generated: {time.strftime('%Y-%m-%d')}", "// ENV VARS (required):"] + [f"//   - {k}: {v}" for k, v in req] +
                       ["// ENV VARS (optional):"] + [f"//   - {k}: {v}" for k, v in opt] +
                       ["// Load rates are flow iterations per second (arrival rate), not VUs.", SEP])

    data = ""
    if payloads or csv_file:
        data = f"\n{SEP}\n// DATA\n{SEP}\n\n"
        if payloads:
            data += ("// Sample payloads taken from the source. Override per environment with the DATA_FILE variable.\n"
                     f"const OVERRIDES = __ENV.{svc}_DATA_FILE ? JSON.parse(open(__ENV.{svc}_DATA_FILE)) : {{}};\n"
                     "const PAYLOADS = {\n" + "".join(f"  {q(n)}: {pad(l, 2)},\n" for n, l in payloads) + "};\n"
                     "const payload = (api) => OVERRIDES[api] || PAYLOADS[api];\n")
        if csv_file:
            cols = list(csv_columns or [])
            data += (f"\nconst CSV = new SharedArray('csv', () => {{\n  // simple CSV only: no quoted commas\n"
                     f"  const [head, ...lines] = open({q(csv_file)}).split(/\\r?\\n/).filter((l) => l.trim());\n"
                     "  const keys = head.split(',').map((h) => h.trim());\n"
                     "  const rows = lines.map((l) => Object.fromEntries(l.split(',').map((v, i) => [keys[i], v.trim()])));\n"
                     f"  if (!rows.length) throw new Error({q(csv_file + ' must contain at least one data row')});\n"
                     f"  rows.forEach((row, index) => {{\n    {json.dumps(cols)}.forEach((c) => {{\n"
                     f"      if (!row[c]) throw new Error(`row ${{index + 2}}: column ${{c}} is empty`);\n    }});\n  }});\n  return rows;\n}});\n")

    flow_head = []
    if csv_file:
        pick = {"random": "CSV[Math.floor(Math.random() * CSV.length)]", "sequential": "CSV[exec.scenario.iterationInTest % CSV.length]", "unique": "CSV[exec.scenario.iterationInTest]"}.get(csv_mode, "CSV[0]")
        flow_head.append(f"  const row = {pick};")
        if csv_mode == "unique": flow_head.append("  if (!row) exec.test.abort('CSV data exhausted');")
    flow_head += [f"  let {v} = '';" for v in made]

    native_profiles = CFG["native_profiles"]
    prof = "const PROFILES = {\n  smoke: { executor: 'per-vu-iterations', vus: 1, iterations: 1, tags: { test_type: 'smoke' } },\n"
    for n in PROFILES[1:]:
        c = native_profiles[n]
        stages = "".join(f"      {{ target: {t}, duration: {q(d)} }},\n" for t, d in c["stages"])
        prof += (f"  {n}: {{\n    executor: 'ramping-arrival-rate', startRate: {c['startRate']}, timeUnit: '1s',\n"
                 f"    preAllocatedVUs: {c['preAllocatedVUs']}, maxVUs: {c['maxVUs']}, tags: {{ test_type: '{n}' }},\n    stages: [\n{stages}    ],\n  }},\n")
    prof += "};"

    ids = "".join(f"const {var} = __ENV.{env};\nif (!{var}) throw new Error('{env} is required');\n" for var, env in env_ids.items())
    needed = "".join(f"if (!__ENV.{k}) throw new Error('{k} is required');\n" for k in sorted(set(secrets) | env_vars))
    bases = "".join(f"const {v} = baseUrl('{base_env[p]}');\n" for p, v in hosts.items())
    imports = ["import http from 'k6/http';", "import { check, group" + (", sleep" if any(s.get("think", think) for s in specs) else "") + " } from 'k6';", "import { Rate, Trend } from 'k6/metrics';"]
    if csv_file: imports += ["import exec from 'k6/execution';", "import { SharedArray } from 'k6/data';"]
    nl = "\n"

    script = f"""{banner}
{nl.join(imports)}
{data}
{SEP}
// CONFIGURATION
{SEP}

const APIS = [
{''.join(f"  {q(t)},{nl}" for t in tx)}];

// — Custom Metrics —
const METRICS = {{}};
APIS.forEach((api) => {{
  METRICS[api] = {{ duration: new Trend(`${{api}}_duration`, true), errors: new Rate(`${{api}}_errors`) }};
}});

{prof}

const TEST_PROFILE = __ENV.{svc}_TEST_PROFILE || 'smoke';
if (!PROFILES[TEST_PROFILE]) {{
  throw new Error(`Unsupported {svc}_TEST_PROFILE "${{TEST_PROFILE}}". Use ${{Object.keys(PROFILES).join(', ')}}`);
}}

const TIMEOUT = `${{Number(__ENV.{svc}_REQUEST_TIMEOUT_SECONDS) || 30}}s`;

// SLA values are never invented: fill them in the SLA file.
const SLA_FILE = __ENV.{svc}_SLA_FILE || __ENV.SLA_FILE || './{sl}_sla.json';
const ALLOW_NO_SLA = __ENV.{svc}_ALLOW_NO_SLA === 'true' && TEST_PROFILE === 'smoke';
let slaText = null;
try {{
  slaText = open(SLA_FILE);
}} catch (e) {{
  if (!ALLOW_NO_SLA) throw new Error(`Cannot read SLA file ${{SLA_FILE}}`);
}}
const SLA = slaText ? JSON.parse(slaText) : {{}};

const thresholds = {{}};
if (TEST_PROFILE === 'smoke') thresholds.checks = ['rate==1.0'];
APIS.forEach((api) => {{
  const sla = SLA[api] || {{}};
  const complete = typeof sla.p95_ms === 'number' && typeof sla.error_rate === 'number';
  if (!complete && !ALLOW_NO_SLA) {{
    throw new Error(`Missing SLA for ${{api}}: need numeric p95_ms and error_rate in ${{SLA_FILE}}`);
  }}
  const latency = [];
  if (typeof sla.p90_ms === 'number') latency.push(`p(90)<${{sla.p90_ms}}`);
  if (typeof sla.p95_ms === 'number') latency.push(`p(95)<${{sla.p95_ms}}`);
  if (latency.length) thresholds[`${{api}}_duration`] = latency;
  if (typeof sla.error_rate === 'number') thresholds[`${{api}}_errors`] = [`rate<=${{sla.error_rate}}`];
}});

export const options = {{
  scenarios: {{ [TEST_PROFILE]: PROFILES[TEST_PROFILE] }},
  thresholds,
}};

{SEP}
// ENV & HEADERS
{SEP}

function baseUrl(name) {{
  const raw = (__ENV[name] || '').trim().replace(/\\/+$/, '');
  if (!raw) throw new Error(`${{name}} is required`);
  return /^https?:\\/\\//i.test(raw) ? raw : `https://${{raw}}`;
}}
{bases}{needed}{ids}
{SEP}
// HELPERS
{SEP}

function send(api, method, url, body, headers, expected) {{
  const res = http.request(method, url, body, {{
    headers,
    timeout: TIMEOUT,
    tags: {{ name: api }},
    responseCallback: http.expectedStatuses(...expected),
  }});
  const ok = check(res, {{ [`${{api}} status`]: (r) => expected.includes(r.status) }}, {{ name: api }});
  METRICS[api].duration.add(res.timings.duration);
  METRICS[api].errors.add(!ok);
  return res;
}}
""" + ("""
function readField(res, path) {
  try {
    const value = res.json(path);
    return value === undefined || value === null ? '' : String(value);
  } catch (e) {
    return '';
  }
}
""" if made else "") + f"""
{SEP}
// TEST FLOW
{SEP}

export default function () {{
{(nl.join(flow_head) + nl + nl) if flow_head else ''}{(nl + nl).join(blocks)}
}}
"""
    envs = [k for k, _ in req] + [k for k, _ in opt]
    return {"script": script, "env_vars": envs, "required_env": [k for k, _ in req], "notes": notes,
            "external_hosts": sorted({urlparse(p).hostname for p in hosts if urlparse(p).hostname not in (None, "relative.invalid")}),
            "sla_template": {t: {"p95_ms": None, "error_rate": None} for t in tx}}
