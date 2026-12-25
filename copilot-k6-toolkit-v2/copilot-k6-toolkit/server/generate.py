"""Render a k6 script in the enterprise scaffold (see config/standard.json)."""
import json, re, time
from pathlib import Path
from urllib.parse import urlparse

import os
from cfg import CFG
import names
from jsgen import template, json_literal, pad, has_header

def js(v, ind=0, inline_ok=False):
    pad = "  " * ind
    if isinstance(v, dict):
        if inline_ok and all(not isinstance(x, (dict, list)) for x in v.values()):
            return "{ " + ", ".join(f"{k}: {js(x)}" for k, x in v.items()) + " }"
        return "{\n" + "".join(f"{pad}  {k}: {js(x, ind + 1)},\n" for k, x in v.items()) + pad + "}"
    if isinstance(v, list):
        if all(not isinstance(x, (dict, list)) for x in v): return "[" + ", ".join(js(x) for x in v) + "]"
        return "[\n" + "".join(f"{pad}  {js(x, ind + 1, True)},\n" for x in v) + pad + "]"
    if isinstance(v, bool): return "true" if v else "false"
    if isinstance(v, str): return "'" + v.replace("\\", "\\\\").replace("'", "\\'") + "'"
    return str(v)

def q(s): return "'" + s.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n") + "'"
SEP = "// " + "=" * 50

def _action(spec, used):
    if spec.get("title"): base = spec["title"]
    else:
        path = urlparse(re.sub(r"\{\{.*?\}\}", "", spec["url"])).path
        segs = [x for x in path.split("/") if x and not re.fullmatch(r"[\d.\-]+|[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}", x)]
        by = ""
        while segs and re.fullmatch(r"\{\w+\}", segs[-1]):
            by = by or "_by_" + segs[-1][1:-1]
            segs.pop()
        seg = re.sub(r"\.\w+$", "", segs[-1]) if segs else "root"
        base = f"{spec['method'].lower()}_{seg}{by}"
    base = re.sub(r"[^A-Za-z0-9]+", "_", base).strip("_").lower()
    n, name = 1, base
    while name in used: n += 1; name = f"{base}_{n}"
    used.add(name); return name

def transaction_names(specs, domain, service):
    used, out = set(), []
    for i, s in enumerate(specs):
        act = _action(s, used)
        if CFG.get("number_steps"): act = f"t{i + 1:02d}_{act}"
        out.append(CFG["action_name_template"].format(domain=domain, service=service.lower(), action=act).lower())
    return out

def _rel(frm, target):
    p = os.path.relpath(target, frm).replace("\\", "/")
    return p if p.startswith(".") else "./" + p

def _up(d, rel, is_dir=False):
    for a in [d, *list(d.parents)[:8]]:
        t = a / rel
        if (t.is_dir() if is_dir else t.is_file()): return a, t
    return None, None

def resolve_paths(out_dir, sl):
    P = CFG.get("paths", {}); r = {"framework": CFG["framework_import"], "profiles": CFG["profiles_import"], "sla": CFG["sla_fallback"].format(service=sl),
                                   "data": CFG["data_dir_default"].format(service=sl), "detected": False}
    if not out_dir: return r
    d = Path(out_dir).resolve()
    a, t = _up(d, P.get("framework_file", "")) if P.get("framework_file") else (None, None)
    if t: r["framework"] = _rel(d, t); r["detected"] = True
    a, t = _up(d, P.get("profiles_file", "")) if P.get("profiles_file") else (None, None)
    if t: r["profiles"] = _rel(d, t)
    a, t = _up(d, P.get("sla_dir", "config"), True)
    if t: r["sla"] = _rel(d, t / f"{sl}_sla.json")
    a, t = _up(d, P.get("data_dir", "data"), True)
    if t: r["data"] = _rel(d, t / P.get("data_subdir", "{service}").format(service=sl))
    return r

def _data_section(loads, svc, sl, paths):
    """loads: [(var, file, cols)] -> DATA section in the enterprise pattern (cloud prefix, empty + per-row validation)."""
    o = f"\n{SEP}\n// DATA\n{SEP}\n\nconst DATA_DIR = __ENV.{svc}_DATA_DIR || import.meta.resolve({q(paths['data'])});\n"
    pre = ""
    if CFG.get("cloud_csv_prefix"):
        cl = CFG.get("clouds", ["aws", "gcp"])
        o += (f"const TEST_CLOUD = (__ENV.{svc}_TEST_CLOUD || __ENV.TEST_CLOUD || '{cl[-1]}').trim().toLowerCase();\n"
              f"if (!{js(cl)}.includes(TEST_CLOUD)) {{\n  throw new Error(`Unsupported {svc}_TEST_CLOUD \"${{TEST_CLOUD}}\". Use {' or '.join(cl)}`);\n}}\n"
              "const CSV_PREFIX = `${TEST_CLOUD}_`;\n")
        pre = "${CSV_PREFIX}"
    o += "\n"
    for var, f, cols in loads:
        o += "const " + var + " = loadCSVData(`" + pre + f + "`, {\n  columns: " + js(cols) + ",\n  dataDir: DATA_DIR,\n});\n"
    o += "\n"
    for var, f, cols in loads:
        o += f"if ({var}.length === 0) {{\n  throw new Error('{f} must contain at least one data row');\n}}\n"
    for var, f, cols in loads:
        cond = " || ".join(f"!row.{c}" for c in cols)
        o += (f"\n{var}.forEach((row, index) => {{\n  if ({cond}) {{\n    throw new Error(`{f} row ${{index + 2}} must contain non-empty {' and '.join(cols)} values`);\n  }}\n}});\n")
    return o

def generate(flow_model, tx, domain, service, csv_file="", csv_columns=None, think=None, csv_mode="random", auth_mode=None, out_dir=None):
    cfg = CFG
    specs = flow_model["specs"]
    paths = resolve_paths(out_dir, re.sub(r"[^A-Za-z0-9]+", "_", service).lower())
    svc = re.sub(r"[^A-Za-z0-9]+", "_", service).upper(); sl = service.lower()
    think = cfg["default_think_seconds"] if think is None or think < 0 else think
    auth_mode = auth_mode or cfg.get("auth_mode", "env")
    notes, env_vars = [], set()
    first = specs[0]["url"]
    m = re.match(r"\{\{\s*[\w.\-]+\s*\}\}", first)
    base_prefix = m.group(0) if m else f"{urlparse(first).scheme}://{urlparse(first).netloc}"
    tpl = lambda s, url_vars=None: template(s, base_prefix, "BASE_URL", svc, env_vars, url_vars)
    env_ids = {v["var"]: v["env"] for v in flow_model["variables"] if v["source"] == "env"}
    made = [v["var"] for v in flow_model["variables"] if v["source"] == "response"]
    correlated = bool(made or env_ids)
    secret_hdrs = {}
    multi = len(specs) > 1
    uses_basic = False
    flow = []
    for i, (s, name) in enumerate(zip(specs, tx)):
        url = s["url"]
        if not url.startswith(base_prefix): notes.append(f"{name}: different host kept literal - parameterise it")
        url_vars = {n: (f"row.{n}" if v["source"] == "csv" else v["var"]) for n, v in s["requires"].items()}
        headers = {}
        for k, v in s["headers"].items():
            if k.lower() == "authorization" and auth_mode == "csv_basic": headers[k] = ("RAW", "basicAuth"); uses_basic = True
            elif re.search(r"(authorization|token|secret|key|auth|session)", k, re.I):
                var = re.sub(r"[^A-Z0-9]+", "_", k.upper()); secret_hdrs[var] = k; headers[k] = ("RAW", var)
            else: headers[k] = ("LIT", v)
        body = None
        if s.get("body") and s["method"] not in ("GET", "HEAD"):
            try:
                body = f"JSON.stringify({pad(json_literal(s['body'], svc, env_vars), 4)})"
                if not has_header(headers, "content-type"): headers["Content-Type"] = ("LIT", "application/json")
            except ValueError: body = tpl(s["body"])
        hl = ", ".join(f"{q(k)}: {v[1] if v[0] == 'RAW' else tpl(v[1])}" for k, v in headers.items())
        last = i == len(specs) - 1
        gate = multi and not last and not correlated
        L = []
        if gate: L.append(f"  let passed{i + 1} = false;")
        L += [f"  group({q(name)}, () => {{", f"    const url = {tpl(url, url_vars)};",
              f"    const headers = {{ {hl} }};" if hl else "    const headers = {};"]
        opt = "headers"
        if body:
            L += ["    // TODO: parameterise recorded values from CSV/env", f"    const body = {body};"]; opt += ", body"
        L += [f"    const res = sendRequest({q(s['method'])}, url, {{ {opt}, name: {q(name)} }});", ""]
        st = s["statuses"]
        cond = f"r.status === {st[0]}" if len(st) == 1 else f"{st}.includes(r.status)"
        L += [f"    {'passed' + str(i + 1) + ' = ' if gate else ''}check(", "      res,", "      {", f"        {q(name + ' status')}: (r) => {cond},", "      },",
              f"      {{ name: {q(name)}, phase: exec.scenario.name }}", "    );"]
        for var, field in s["produces"].items():
            L.append(f"    {var} = readField(res, {q(field)});")
        L.append("  });")
        if gate: L.append(f"  if (!passed{i + 1}) return;")
        t_s = s.get("think", think)
        if t_s: L.append(f"  sleep({_n(t_s)});")
        need = sorted({v["var"] for v in s["requires"].values() if v["source"] == "response"})
        if need: L = [f"  if ({' && '.join(need)}) {{"] + ["  " + pad(x, 2) for x in L] + ["  }"]
        flow += L + [""]
    if made: flow.insert(0, "".join(f"  let {v} = '';\n" for v in made))
    env_vars -= set(flow_model["secrets"])
    pre = []
    loads = []
    mode_opts = {"random": "'random', { recycle: true, abortOnExhaustion: false }", "unique": "'unique', { recycle: false, abortOnExhaustion: true }", "sequential": "'sequential'"}
    if csv_file:
        loads.append(("csvData", csv_file, csv_columns or []))
        pre.append(f"  const row = readParameterFileRow(csvData, {mode_opts.get(csv_mode, mode_opts['random'])});\n  // TODO: use row.<column> values in the requests below")
    if uses_basic:
        loads.append(("programData", "program_details.csv", ["program_id", "program_secret"]))
        pre.append("  const program = readParameterFileRow(programData, 'sequential');\n  const basicAuth = `Basic ${encodeBasicAuth(program.program_id, program.program_secret)}`;")
    if pre: flow.insert(0, "\n".join(pre) + "\n")
    ph = cfg["profiles"]; prof_env = f"{svc}_TEST_PROFILE"
    def case(n, fn): return f"    case {q(n)}:\n      return {fn}({js(ph[n], 3)});\n"
    sel = ("function selectScenarios(profile) {\n  switch (profile) {\n    case 'smoke':\n      return {\n        smoke_test: {\n          executor: 'per-vu-iterations',\n          vus: 1,\n          iterations: 1,\n          tags: { test_type: 'smoke' },\n        },\n      };\n    case 'warmup':\n      return warmupProfile();\n"
           + case("load", "loadProfile") + case("stress", "stressProfile") + case("extreme_stress", "stressProfile") + case("spike", "spikeProfile") +
           "    default:\n      throw new Error(\n        `Unsupported " + prof_env + " \"${profile}\". Use smoke, warmup, load, stress, extreme_stress, or spike`\n      );\n  }\n}\n")
    csvs = _data_section(loads, svc, sl, paths) if loads else ""
    total_think = sum(s.get("think", think) for s in specs)
    for n, what in flow_model["secrets"].items(): secret_hdrs.setdefault(n[len(svc) + 1:], what)
    env_vars -= {f"{svc}_{v}" for v in secret_hdrs}
    env_vars |= set(env_ids.values())
    envs = [prof_env, f"BASE_{svc}_URL", f"{svc}_REQUEST_TIMEOUT_SECONDS"] + [f"{svc}_{v}" for v in secret_hdrs] + sorted(env_vars) + ([f"{svc}_DATA_DIR (optional)"] + ([f"{svc}_TEST_CLOUD ({'|'.join(CFG.get('clouds', []))})"] if CFG.get("cloud_csv_prefix") else []) if loads else [])
    banner = "\n".join([SEP, f"// Script: {domain}/{service} - {', '.join(tx[:3])}{' ...' if len(tx) > 3 else ''}", "// API(s):"] + [f"//   - {t}" for t in tx] +
                       [f"// Generated: {time.strftime('%Y-%m-%d')}", "// ENV VARS:", f"//   - {prof_env}: smoke | warmup | load | stress | extreme_stress | spike (default {cfg['default_profile']})",
                        f"//   - BASE_{svc}_URL: target host (protocol and trailing slash are stripped)", f"//   - {svc}_REQUEST_TIMEOUT_SECONDS: optional request timeout"] +
                       [f"//   - {svc}_{v}: full value of the {h} header" for v, h in secret_hdrs.items()] + [f"//   - {v}: required value" for v in sorted(env_vars)] +
                       (["//   - TEST_CLOUD / " + svc + "_TEST_CLOUD: CSV prefix"] if loads and CFG.get("cloud_csv_prefix") else []) + [SEP])
    imports_fw = ["createRequestHandler", "resolveRequestTimeoutSeconds", "buildOptions", "handleSummaryWrapper", "resolveSLA"] + (["loadCSVData", "readParameterFileRow"] if loads else []) + (["encodeBasicAuth"] if uses_basic else [])
    sleep_imp = ", sleep" if total_think else ""
    sec = "".join(f"const {v} = __ENV.{svc}_{v};\nif (!{v}) throw new Error('{svc}_{v} is required');\n" for v in secret_hdrs)
    sec += "".join(f"const {var} = __ENV.{env};\nif (!{var}) throw new Error('{env} is required');\n" for var, env in env_ids.items())
    if made: sec += "\nfunction readField(res, path) {\n  try {\n    const value = res.json(path);\n    return value === undefined || value === null ? '' : String(value);\n  } catch (e) {\n    return '';\n  }\n}\n"
    n_req = len(specs)
    unique = "  uniqueData: csvData,\n" if csv_file and csv_mode == "unique" else ""
    script = f"""{banner}
import {{ check, group{sleep_imp} }} from 'k6';
import exec from 'k6/execution';

import {{ loadProfile, stressProfile, spikeProfile, warmupProfile }} from {q(paths['profiles'])};

import {{
{''.join(f'  {n},{chr(10)}' for n in imports_fw)}}} from {q(paths['framework'])};

// — Custom Metrics —
export {{ httpErrorRate, slowResponses, requestElapsed }} from {q(paths['framework'])};
{csvs}
{SEP}
// CONFIGURATION
{SEP}

const APIS = [
{''.join(f'  {q(t)},{chr(10)}' for t in tx)}];

const SLA_JSON = resolveSLA({{
  apis: APIS,
  fallbackPath: import.meta.resolve({q(paths['sla'])}),
}});
APIS.forEach((api) => {{
  if (!SLA_JSON[api]) {{
    throw new Error(`Missing SLA for ${{api}}. Check SLA_FILE or {sl}_sla.json`);
  }}
}});

const TEST_PROFILE = __ENV.{prof_env} || {q(cfg['default_profile'])};

{sel}
const SCENARIOS = selectScenarios(TEST_PROFILE);
const REQUEST_TIMEOUT_SECONDS = resolveRequestTimeoutSeconds(__ENV.{svc}_REQUEST_TIMEOUT_SECONDS);
const sendRequest = createRequestHandler({{ sla: SLA_JSON, timeoutSeconds: REQUEST_TIMEOUT_SECONDS }});

export const options = buildOptions({{
  apis: APIS,
  scenarios: SCENARIOS,
  sla: SLA_JSON,
{unique}  requestPolicy: {{ timeoutSeconds: REQUEST_TIMEOUT_SECONDS, requestsPerIteration: {n_req}, thinkTimeSeconds: {_n(total_think)} }},
}});

{SEP}
// ENV & HEADERS
{SEP}

const BASE_HOST = (__ENV.BASE_{svc}_URL || '')
  .trim()
  .replace(/^https?:\\/\\//i, '')
  .replace(/\\/+$/, '');
if (!BASE_HOST) {{
  throw new Error('BASE_{svc}_URL is required');
}}
const BASE_URL = `https://${{BASE_HOST}}`;
{sec}
{SEP}
// TEST FLOW
{SEP}

export default function () {{
{chr(10).join(flow).rstrip()}
}}

{SEP}
// SUMMARY
{SEP}

export function handleSummary(data) {{
  return handleSummaryWrapper(data, SLA_JSON);
}}
"""
    if paths["detected"]: notes.append("import paths detected from your repo layout")
    else: notes.append("import paths are the defaults from config/standard.json - write the script inside your repo (or fix standard.json) so they resolve")
    notes.append("each SLA entry needs a numeric p90 (createRequestHandler throws 'Missing or invalid P90 SLA' otherwise)")
    script = names.from_canonical(script)
    return {"script": script, "env_vars": envs, "notes": sorted(set(notes))}

def _n(x): return str(int(x)) if float(x).is_integer() else str(x)
