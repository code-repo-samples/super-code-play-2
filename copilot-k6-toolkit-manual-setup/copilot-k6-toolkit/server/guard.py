import fnmatch, functools, getpass, json, os, re, time
from pathlib import Path
from urllib.parse import urlparse

BASE = Path(__file__).parent
WORK = Path(os.environ.get("K6_WORKDIR", BASE / "workspace"))

def allowed_hosts():
    env = os.environ.get("K6_ALLOWED_HOSTS")
    if env: return [h.strip() for h in env.split(",") if h.strip()]
    f = BASE / "config/allowed_hosts.txt"
    return [l.strip() for l in f.read_text().splitlines() if l.strip() and not l.startswith("#")] if f.exists() else []

def check_urls(text):
    """Return disallowed/missing targets. Empty allowlist or no explicit target refuses execution."""
    allow, hosts = allowed_hosts(), set()
    for u in re.findall(r"https?://[^\s'\"`,)]+", text):
        if "${" in u or "{{" in u: continue
        host = urlparse(u).hostname or ""
        if host: hosts.add(host)
    for key, value in os.environ.items():
        if key.upper().startswith("BASE_") and key.upper().endswith("_URL") and value:
            parsed = urlparse(value if re.match(r"^https?://", value, re.I) else "https://" + value)
            if parsed.hostname: hosts.add(parsed.hostname)
    if not hosts:
        return ["<target URL missing; pass the BASE_*_URL value through extra_env>"]
    if not allow:
        return sorted(hosts)
    return sorted(host for host in hosts if not any(fnmatch.fnmatch(host, pattern) for pattern in allow))


def _audit_value(key, value):
    """Keep audit metadata useful without persisting prompts, payloads or credentials."""
    k = str(key).lower()
    if any(x in k for x in ("password", "secret", "token", "authorization", "credential", "api_key", "apikey")):
        return "<redacted>"
    if k in ("source", "body", "headers", "extra_env", "csv_file"):
        if isinstance(value, dict):
            return {str(name): "<redacted>" for name in value.keys()}
        if isinstance(value, str):
            return f"<omitted; {len(value)} characters>"
        return "<omitted>"
    if isinstance(value, dict):
        return {str(name): _audit_value(name, item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_audit_value(key, item) for item in value[:20]]
    return str(value)[:200]


def target_text_from_env(extra_env):
    """Expose only BASE_*_URL values to the allowlist parser in URL form."""
    values = []
    for key, value in (extra_env or {}).items():
        if key.upper().startswith("BASE_") and key.upper().endswith("_URL") and value:
            value = str(value).strip()
            values.append(value if re.match(r"^https?://", value, re.I) else "https://" + value)
    return "\n".join(values)

def audit(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        WORK.mkdir(parents=True, exist_ok=True)
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "user": getpass.getuser(), "tool": fn.__name__,
               "args": {k: _audit_value(k, v) for k, v in kw.items()}}
        try:
            out = fn(*a, **kw); rec["status"] = "ok"; return out
        except Exception as e:
            # Exception messages can contain source snippets or credential values.
            rec["status"] = f"error: {type(e).__name__}"; raise
        finally:
            with open(WORK / "audit.log", "a") as f: f.write(json.dumps(rec) + "\n")
    return wrapper
