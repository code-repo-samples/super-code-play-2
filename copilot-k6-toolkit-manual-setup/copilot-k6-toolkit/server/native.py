"""Generate portable standalone k6 scripts without shared framework imports."""
import json
import re
import time
from urllib.parse import urlparse
import security

def _slug(value, fallback="item"):
    value = re.sub(r"[^A-Za-z0-9]+", "_", str(value)).strip("_").lower()
    return value or fallback


def _js(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _url_parts(url):
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}", (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")
    return "", url if url.startswith("/") else "/" + url


def _safe_env_name(value):
    return re.sub(r"[^A-Z0-9]+", "_", value.upper()).strip("_")


def _status_expr(spec):
    statuses = spec.get("expectedStatuses") or ([spec["status"]] if spec.get("status") else [])
    if statuses:
        return " || ".join(f"r.status === {int(s)}" for s in statuses)
    return "r.status >= 200 && r.status < 300"


def _path_expr(path, variables):
    # Convert {id} and :id to safely encoded runtime values.
    def replace_brace(match):
        name = match.group(1)
        if name not in variables:
            return match.group(0)
        return "${encodeURIComponent(" + variables[name] + ")}"
    path = re.sub(r"\{([A-Za-z_][\w.-]*)\}", replace_brace, path)
    for name, jsvar in variables.items():
        path = re.sub(rf"(?<![A-Za-z0-9_])(?<!\$):{re.escape(name)}\b", "${encodeURIComponent(" + jsvar + ")}", path)
    # Escape template-literal delimiters while retaining generated ${...} expressions.
    path = path.replace("`", "\\`").replace("${", "\x00INTERP\x00")
    path = path.replace("${", "\\${") if "${" in path else path
    path = path.replace("\x00INTERP\x00", "${")
    return path


def generate(specs, domain="api", service="service", think_seconds=0, source_metadata=None):
    if not specs:
        raise ValueError("No HTTP requests were identified. Add an explicit method (GET/POST/PUT/DELETE) or a read/retrieve/list instruction.")
    domain = _slug(domain or "api")
    first_host = urlparse(specs[0]["url"]).netloc
    service = _slug(service or (first_host.split(":")[0].split(".")[0] if first_host else "service"))
    svc = _safe_env_name(service)
    used, transactions, hosts = set(), [], []
    for spec in specs:
        host, path = _url_parts(spec["url"])
        if host and host not in hosts:
            hosts.append(host)
        segments = [x for x in path.split("?")[0].split("/") if x and not re.fullmatch(r"\{[^}]+\}|:[A-Za-z_][\w.-]*", x)]
        resource = _slug(segments[-1] if segments else "root")
        action = _slug(spec.get("title") or f"{spec['method'].lower()}_{resource}")
        base = f"{domain}_{service}_{action}"
        name, index = base, 2
        while name in used:
            name = f"{base}_{index}"; index += 1
        used.add(name); transactions.append(name)

    host_env = {}
    if any(not _url_parts(spec["url"])[0] for spec in specs):
        host_env[""] = f"BASE_{svc}_URL"
    for idx, host in enumerate(hosts):
        if host not in host_env:
            host_env[host] = f"BASE_{svc}_URL" if not host_env else f"BASE_{svc}_{_safe_env_name(urlparse(host).hostname or f'HOST{idx}')}_URL"

    # Correlation variables come from the parser's explicit dependency model.
    variables = {}
    for spec in specs:
        for item in spec.get("variablesToExtract", []):
            var = item.get("name") or item.get("variable")
            if var:
                variables[var] = _slug(var, "value")
        for var in spec.get("variablesRequired", []):
            variables.setdefault(var, _slug(var, "value"))

    body = []
    body_env_vars = set()
    secret_header_envs = set()
    body.append("  let flowOk = true;")
    for var in variables.values():
        body.append(f"  let {var} = ''; ")
    body.append("")

    notes = ["Native k6 fallback generated; no shared framework imports are used."]
    if source_metadata and source_metadata.get("base_url"):
        notes.append("Base URL was detected from the prose input; set the generated BASE_*_URL environment variable to the approved target.")
    if hosts and len(hosts) > 1:
        notes.append("Multiple hosts were detected; each host has a separate BASE_*_URL environment variable.")
    notes.append("Expected status defaults to any 2xx response when no explicit status was supplied.")
    notes.append(f"Arrival-rate profiles control complete business-flow iterations; one iteration contains {len(specs)} request(s), so total HTTP request rate can be up to {len(specs)} times the iteration rate.")
    notes.append("No performance SLA thresholds were invented. Add approved transaction thresholds before treating a run as pass/fail.")

    for i, (spec, txn) in enumerate(zip(specs, transactions)):
        host, path = _url_parts(spec["url"])
        base_env_name = host_env.get(host, f"BASE_{svc}_URL")
        path = _path_expr(path, variables)
        headers = dict(spec.get("headers") or {})
        for key, value in list(headers.items()):
            if re.search(r"authorization|token|secret|api.?key|session|cookie", key, re.I):
                header_env_name = f"{svc}_{_safe_env_name(key)}"
                secret_header_envs.add(header_env_name)
                headers[key] = f"__ENV.{header_env_name}"
        if spec.get("body") and _is_json_body(spec.get("body")) and not any(k.lower() == "content-type" for k in headers):
            headers["Content-Type"] = "application/json"
        header_js = "{ " + ", ".join(f"{_js(k)}: {('' + v) if isinstance(v, str) and v.startswith('__ENV.') else _js(v)}" for k, v in headers.items()) + " }"
        method = spec["method"].upper()
        name_var = f"request{ i + 1 }"
        body.append(f"  group({_js(txn)}, () => {{")
        for req_var in spec.get("variablesRequired", []):
            jsvar = variables.get(req_var, _slug(req_var))
            body.append(f"    if (!{jsvar}) {{")
            body.append(f"      transactionErrors.add(true, {{ transaction: {_js(txn)} }});")
            body.append(f"      check(null, {{ {_js(txn + ' correlation available')}: () => false }});")
            body.append("      flowOk = false;")
            body.append("      return;")
            body.append("    }")
        body.append(f"    const {name_var}Started = Date.now();")
        body.append(f"    const {name_var}Url = `${{{base_env_name}_NORMALIZED}}{path}`;")
        body_expr = _safe_body_expression(spec.get("body"), svc, body_env_vars)
        body.append(f"    const {name_var} = http.request({_js(method)}, {name_var}Url, {body_expr}, {{")
        body.append(f"      headers: {header_js},")
        body.append(f"      tags: {{ name: {_js(txn)}, transaction: {_js(txn)} }},")
        body.append("      timeout: REQUEST_TIMEOUT,")
        body.append("    });")
        body.append(f"    const {name_var}Ok = check({name_var}, {{")
        body.append(f"      {_js(txn + ' status')}: (r) => {_status_expr(spec)},")
        body.append("    });")
        body.append(f"    transactionDuration.add(Date.now() - {name_var}Started, {{ transaction: {_js(txn)} }});")
        body.append(f"    transactionErrors.add(!{name_var}Ok, {{ transaction: {_js(txn)} }});")
        body.append(f"    if (!{name_var}Ok) flowOk = false;")
        for item in spec.get("variablesToExtract", []):
            var = item.get("name") or item.get("variable")
            field = item.get("jsonPath") or var
            jsvar = variables.get(var, _slug(var))
            body.append("    let responseJson = null;")
            body.append(f"    try {{ responseJson = {name_var}.json(); }} catch (_) {{ responseJson = null; }}")
            body.append(f"    {jsvar} = responseJson && responseJson[{_js(field)}] != null ? String(responseJson[{_js(field)}]) : '';")
            body.append(f"    const {jsvar}Ok = check({jsvar}, {{ {_js(txn + ' extracted ' + var)}: (value) => value.length > 0 }});")
            body.append(f"    transactionErrors.add(!{jsvar}Ok, {{ transaction: {_js(txn + '_correlation')} }});")
            body.append(f"    if (!{jsvar}Ok) flowOk = false;")
        body.append("  });")
        body.append("  if (!flowOk) return;")
        if think_seconds and think_seconds > 0 and i < len(specs) - 1:
            body.append(f"  sleep({float(think_seconds):g});")
        body.append("")

    env_lines = []
    for host, env_name in host_env.items():
        env_lines.append(f"const {env_name}_RAW = (__ENV.{env_name} || '').trim().replace(/\\/+$/, '');")
        env_lines.append(f"if (!{env_name}_RAW) throw new Error('{env_name} is required');")
        env_lines.append(f"const {env_name}_NORMALIZED = /^https?:\\/\\//i.test({env_name}_RAW) ? {env_name}_RAW : `https://${{{env_name}_RAW}}`;")
    for ev in sorted(secret_header_envs):
        env_lines.append(f"if (!__ENV.{ev}) throw new Error('{ev} is required; do not hardcode credentials');")
    for ev in sorted(body_env_vars):
        env_lines.append(f"if (!__ENV.{ev}) throw new Error('{ev} is required; do not hardcode credentials');")

    profiles = r"""function selectScenarios() {
  const profile = (__ENV.TEST_PROFILE || 'smoke').toLowerCase();
  const targetRate = Math.max(1, Math.floor(Number(__ENV.TARGET_ITERATIONS_PER_SECOND || 10)));
  const duration = __ENV.TEST_DURATION || '5m';
  const warmupDuration = __ENV.WARMUP_DURATION || '1m';
  const preAllocatedVUs = Math.max(1, Number(__ENV.PREALLOCATED_VUS || 20));
  const maxVUs = Math.max(preAllocatedVUs, Number(__ENV.MAX_VUS || 100));
  const arrival = (executor, rate, stages) => ({
    executor,
    startRate: rate,
    timeUnit: '1s',
    stages,
    preAllocatedVUs,
    maxVUs,
    gracefulStop: '30s',
  });
  switch (profile) {
    case 'smoke':
      return { smoke: { executor: 'per-vu-iterations', vus: 1, iterations: 1, maxDuration: '2m', tags: { test_type: 'smoke' } } };
    case 'warmup':
      return { warmup: { executor: 'constant-arrival-rate', rate: Math.max(1, Math.round(targetRate * 0.25)), timeUnit: '1s', duration: warmupDuration, preAllocatedVUs, maxVUs } };
    case 'load':
      return { load: { executor: 'constant-arrival-rate', rate: targetRate, timeUnit: '1s', duration, preAllocatedVUs, maxVUs } };
    case 'stress':
      return { stress: arrival('ramping-arrival-rate', targetRate, [{ target: targetRate * 2, duration: '2m' }, { target: targetRate * 3, duration: '2m' }]) };
    case 'extreme_stress':
      return { extreme_stress: arrival('ramping-arrival-rate', targetRate, [{ target: targetRate * 2, duration: '2m' }, { target: targetRate * 3, duration: '2m' }, { target: targetRate * 4, duration: '2m' }]) };
    case 'spike':
      return { spike: arrival('ramping-arrival-rate', targetRate, [{ target: targetRate, duration: '2m' }, { target: targetRate * 5, duration: '10s' }, { target: targetRate, duration: '2m' }]) };
    default:
      throw new Error(`Unsupported TEST_PROFILE "${profile}". Use smoke, warmup, load, stress, extreme_stress, or spike.`);
  }
}
"""

    banner = [
        "// ============================================================================",
        f"// Script: {domain}/{service} - generated from {len(specs)} API operation(s)",
        "// Generation mode: native (standalone k6; no shared framework files required)",
        "// API transactions:",
    ] + [f"//   - {txn}" for txn in transactions] + [
        f"// Generated: {time.strftime('%Y-%m-%d')}",
        "// ENV VARS:",
        "//   - TEST_PROFILE: smoke | warmup | load | stress | extreme_stress | spike (default smoke)",
        "//   - TARGET_ITERATIONS_PER_SECOND: business-flow iteration rate; default 10 (tune for your test)",
        "//   - TEST_DURATION: load duration; default 5m",
        "//   - PREALLOCATED_VUS / MAX_VUS: arrival-rate generator capacity (defaults 20 / 100)",
        "//   - REQUEST_TIMEOUT_SECONDS: optional request timeout in seconds; default 30",
    ] + [f"//   - {env}: approved target base URL (protocol optional)" for host, env in host_env.items()] + [
        f"//   - {env}: required secret; supply securely through the environment (never embed it)" for env in sorted(secret_header_envs | body_env_vars)
    ] + [
        "// SLA: no latency/error thresholds are invented; add approved SLA thresholds before performance acceptance.",
        "// ============================================================================",
    ]

    script = "\n".join(banner) + "\n\n" + r"""import { check, group, sleep } from 'k6';
import http from 'k6/http';
import { Rate, Trend } from 'k6/metrics';

const transactionDuration = new Trend('transaction_duration', true);
const transactionErrors = new Rate('transaction_errors');
const REQUEST_TIMEOUT = `${__ENV.REQUEST_TIMEOUT_SECONDS || 30}s`;

""" + profiles + "\nexport const options = {\n  scenarios: selectScenarios(),\n  // Functional correctness only: fail the run if any response/correlation check fails.\n  // Add approved latency and transaction-error thresholds here; none are invented.\n  thresholds: { checks: ['rate==1'] },\n};\n\n// API transaction registry (single source of truth for generated transaction names).\nconst APIS = " + _js(transactions) + ";\n\n// ENV & BASE URLS\n" + "\n".join(env_lines) + "\n\n// TEST FLOW\nexport default function () {\n" + "\n".join(body) + "}\n\n// SUMMARY\nexport function handleSummary(data) {\n  const summary = JSON.stringify(data, null, 2);\n  return { 'stdout': summary };\n}\n"

    env_vars = ["TEST_PROFILE", "TARGET_ITERATIONS_PER_SECOND", "TEST_DURATION", "WARMUP_DURATION", "PREALLOCATED_VUS", "MAX_VUS", "REQUEST_TIMEOUT_SECONDS"] + list(host_env.values())
    env_vars.extend(sorted(body_env_vars))
    env_vars.extend(sorted(secret_header_envs))
    return {
        "script": script,
        "transactions": transactions,
        "env_vars": list(dict.fromkeys(env_vars)),
        "sla_entries_needed": transactions,
        "notes": notes,
        "mode": "native",
    }


def _body_expression(value):
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        return "JSON.stringify(" + _js(value) + ")"
    try:
        parsed = json.loads(value)
        return "JSON.stringify(" + _js(parsed) + ")"
    except Exception:
        # Preserve non-JSON form/text bodies exactly rather than JSON-quoting them.
        return _js(value)


def _safe_body_expression(value, service, env_vars):
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        return security.json_body_expression(value, service, env_vars)
    try:
        parsed = json.loads(value)
        return security.json_body_expression(parsed, service, env_vars)
    except Exception:
        return security.form_body_expression(str(value), service, env_vars)


def _is_json_body(value):
    if isinstance(value, (dict, list)):
        return True
    if value is None:
        return False
    try:
        json.loads(value)
        return True
    except Exception:
        return False
