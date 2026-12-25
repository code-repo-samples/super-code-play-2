import fnmatch, functools, getpass, json, os, re, time
from pathlib import Path
from urllib.parse import urlparse

BASE = Path(__file__).parent
WORK = Path(os.environ.get("K6_WORKDIR", BASE / "workspace"))

def allowed_hosts():
    env = os.environ.get("K6_ALLOWED_HOSTS")
    if env: return [h.strip() for h in env.split(",") if h.strip()]
    f = BASE / "config/allowed_hosts.txt"
    return [l.strip() for l in f.read_text(encoding="utf-8-sig").splitlines() if l.strip() and not l.startswith("#")] if f.exists() else []

def check_urls(text):
    """Return hosts in text not on the allowlist. Empty allowlist = refuse everything (safe default)."""
    allow, bad = allowed_hosts(), set()
    for u in re.findall(r"https?://[^\s'\"`,)]+", text):
        if "${" in u or "{{" in u: continue
        host = urlparse(u).hostname or ""
        if not any(fnmatch.fnmatch(host, p) for p in allow): bad.add(host)
    return sorted(bad)

def check_run(text, env=None):
    """Hosts a run would hit: literal URLs in the script plus BASE_*_URL values (given or inherited). Empty list refuses all."""
    if not allowed_hosts(): return ["(allowlist is empty)"]
    env = env or {}
    targets = {k: v for k, v in os.environ.items() if re.fullmatch(r"BASE_\w*URL", k) and k in text}
    targets.update(env)
    bad = set(check_urls(re.sub(r"^\s*//.*$", "", text, flags=re.M)))  # comment lines are not targets
    for k, v in targets.items():
        if "://" in v: bad |= set(check_urls(v))
        elif re.fullmatch(r"BASE_\w*URL", k): bad |= set(check_urls("https://" + v.strip()))
    return sorted(bad)

MASK = re.compile(r"""((?:authorization|cookie|api[_-]?key|token|secret|password|passwd)[\w\-]*["']?\s*[:=]\s*["']?)(?:(?:bearer|basic)\s+)?[^\s"',&}]+|((?:\s-u|--user)\s+)\S+""", re.I)
def mask(s): return MASK.sub(lambda m: (m.group(1) or m.group(2)) + "<masked>", s)

def audit(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        WORK.mkdir(parents=True, exist_ok=True)
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "user": getpass.getuser(), "tool": fn.__name__,
               "args": {k: mask(f"{k}={v}")[len(k) + 1:][:200] for k, v in kw.items()}}
        try:
            out = fn(*a, **kw); rec["status"] = "ok"; return out
        except Exception as e:
            rec["status"] = mask(f"error: {e}"); raise
        finally:
            with open(WORK / "audit.log", "a") as f: f.write(json.dumps(rec) + "\n")
    return wrapper
