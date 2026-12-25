"""Source-independent pass over request specs: expected statuses, secrets, {id} placeholders and ordering."""
import json, re
from urllib.parse import urlparse

PH = re.compile(r"(?<![{$])\{([A-Za-z_]\w*)\}(?!\})")
SECRET = re.compile(r"(password|passwd|secret|token|api[_-]?key|authorization|credential)", re.I)
STATUS = {"GET": [200], "HEAD": [200], "POST": [200, 201], "PUT": [200, 201, 204], "PATCH": [200, 204], "DELETE": [200, 202, 204]}

def env_name(svc, s): return f"{svc}_{re.sub(r'[^A-Za-z0-9]+', '_', re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', s)).strip('_').upper()}"

def _parts(url):
    p = urlparse(url); return p.netloc, p.path.rstrip("/")

def _normalise_url(url):
    """:id and %7Bid%7D -> {id}"""
    p = urlparse(url)
    path = re.sub(r"%7B(\w+)%7D", r"{\1}", p.path, flags=re.I)
    path = re.sub(r"/:([A-Za-z_]\w*)", r"/{\1}", path)
    return url.replace(p.path, path, 1) if p.path else url

def _camel(words):
    w = [x for x in re.split(r"[^A-Za-z0-9]+", words) if x]
    return w[0][0].lower() + w[0][1:] + "".join(x[0].upper() + x[1:] for x in w[1:]) if w else "value"

def _var_for(name, prefix):
    if name.lower() != "id": return _camel(name)
    segs = [s for s in prefix.split("/") if s and "{" not in s]
    res = re.sub(r"(?<=[^s])s$", "", re.sub(r"ies$", "y", segs[-1])) if segs else "resource"
    return _camel(res + " Id")

def _mask_body(body, svc, secrets):
    """replace secret values in a body with env markers"""
    def walk(v, key=""):
        if isinstance(v, dict): return {k: walk(x, k) for k, x in v.items()}
        if isinstance(v, list): return [walk(x, key) for x in v]
        if key and SECRET.search(key) and isinstance(v, (str, int)) and not str(v).startswith("{{"):
            n = env_name(svc, key); secrets[n] = f"body field '{key}'"; return f"__K6ENV__{n}"
        return v
    try: return json.dumps(walk(json.loads(body)))
    except ValueError:
        def form(m):
            n = env_name(svc, m.group(2)); secrets[n] = f"body field '{m.group(2)}'"; return f"{m.group(1)}{m.group(2)}={{{{@{n}}}}}"
        return re.sub(r"(^|&)([\w.\-]*(?:password|passwd|secret|token|api_?key)[\w.\-]*)=[^&]+", form, body, flags=re.I)

def prepare(specs, svc, kind, csv_columns=()):
    """Returns dict(specs, env_vars, secrets, assumptions, unresolved, variables)."""
    assumptions, unresolved, secrets, variables = [], [], {}, {}
    specs = [dict(s) for s in specs]
    for s in specs:
        s["url"] = _normalise_url(s["url"])
        def q(m):
            n = env_name(svc, m.group(2)); secrets[n] = f"query parameter '{m.group(2)}'"; return f"{m.group(1)}{m.group(2)}={{{{@{n}}}}}"
        s["url"] = re.sub(r"([?&])([\w\-]*(?:token|secret|password|api_?key|sig(?:nature)?)[\w\-]*)=(?!\{)[^&#]+", q, s["url"], flags=re.I)
        if s.get("body"): s["body"] = _mask_body(s["body"], svc, secrets)
        if s.get("expect"): s["statuses"] = s["expect"]
        elif kind == "har": s["statuses"] = [s.get("status", 200)]
        else: s["statuses"] = STATUS.get(s["method"], [200])
        s["requires"], s["produces"] = {}, {}
    producers = {}
    for s in specs:
        host, path = _parts(s["url"])
        query = urlparse(s["url"]).query
        for name in PH.findall(path) + PH.findall(query):
            prefix = path.split("{" + name + "}")[0].rstrip("/")
            key = (host, prefix, name)
            if key not in variables:
                var = _var_for(name, prefix); n = 2
                taken = {v["var"] for v in variables.values()}
                while var in taken: var = f"{_var_for(name, prefix)}{n}"; n += 1
                if name in csv_columns: src = "csv"
                else:
                    p = [x for x in specs if x["method"] == "POST" and _parts(x["url"]) == (host, prefix)]
                    src = "response" if p else "env"
                    if p: producers[key] = p[0]
                    if len(p) > 1: assumptions.append(f"several POSTs could create '{var}'; the first one is used")
                variables[key] = {"var": var, "source": src, "name": name, "env": env_name(svc, var) if src == "env" else None}
            s["requires"][name] = variables[key]
    for key, p in producers.items():
        v = variables[key]; field = p.get("extract") or "id"
        p["produces"][v["var"]] = field
        if not p.get("extract"): assumptions.append(f"'{v['var']}' is read from field '{field}' of the POST {_parts(p['url'])[1]} response (add 'extract: <path>' if it differs)")
    for v in variables.values():
        if v["source"] == "env": unresolved.append(f"no create request found for {{{v['name']}}}: set {v['env']} to an existing id (no value is invented)")
    original = list(specs)
    def idx(x): return next(i for i, y in enumerate(specs) if y is x)
    for _ in range(len(specs) + 1):
        moved = False
        for key, p in producers.items():
            v = variables[key]
            users = [x for x in specs if x is not p and v in x["requires"].values()]
            first = min((idx(x) for x in users), default=len(specs))
            if first < idx(p): specs.pop(idx(p)); specs.insert(first, p); moved = True
        if not moved: break
    for v in variables.values():
        users = [x for x in specs if v in x["requires"].values()]
        for d in [x for x in users if x["method"] == "DELETE"]:
            later = [x for x in users if idx(x) > idx(d) and x["method"] != "DELETE" and 404 not in x["statuses"]]
            if later: specs.remove(d); specs.insert(idx(later[-1]) + 1, d)
        if v["source"] == "env" and any(x["method"] == "DELETE" for x in users):
            unresolved.append(f"DELETE uses {v['env']}: it removes that real record, and later iterations will fail")
    if any(a is not b for a, b in zip(original, specs)):
        assumptions.append("requests reordered so ids exist before use and DELETE runs last: " + " -> ".join(f"{s['method']} {_parts(s['url'])[1]}" for s in specs))
    return {"specs": specs, "secrets": secrets, "assumptions": assumptions, "unresolved": unresolved, "variables": list(variables.values())}
