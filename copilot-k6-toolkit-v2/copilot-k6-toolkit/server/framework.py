"""Capability check: is the configured performance framework really present, with the exports we would call?
The manifest is config/standard.json ('paths' for files, 'names' for helper names)."""
import re
from pathlib import Path
from cfg import CFG
import names

CORE = ["request_handler", "timeout_resolver", "options_builder", "summary_wrapper", "sla_resolver", "metric_error_rate", "metric_slow", "metric_elapsed"]
PROFILE = ["profile_load", "profile_stress", "profile_spike", "profile_warmup"]

def _find(start, rel):
    for a in [start, *list(start.parents)[:8]]:
        if (a / rel).is_file(): return a / rel
    return None

def _exports(path):
    t = re.sub(r"/\*.*?\*/|^\s*//.*$", "", path.read_text(encoding="utf-8", errors="replace"), flags=re.S | re.M)
    found = set(re.findall(r"export\s+(?:async\s+)?(?:function\*?|const|let|var|class)\s+([\w$]+)", t))
    for block in re.findall(r"export\s*\{([^}]*)\}", t):
        found |= {x.split(" as ")[-1].strip() for x in block.split(",") if x.strip()}
    return found

def check(out_dir, csv=False, basic=False):
    """-> {available, missing[], framework_file, profiles_file}"""
    P = CFG.get("paths", {}); d = Path(out_dir).resolve()
    want = lambda k: CFG.get("names", {}).get(k) or names.DEFAULTS[k]
    missing, files = [], {}
    for label, rel, keys in (("framework_file", P.get("framework_file", ""), CORE + (["csv_loader", "row_reader"] if csv else []) + (["basic_auth"] if basic else [])),
                             ("profiles_file", P.get("profiles_file", ""), PROFILE)):
        f = _find(d, rel) if rel else None
        files[label] = str(f) if f else None
        if not f: missing.append(f"file not found: {rel or '(no path configured)'} (searched from {d} upwards)"); continue
        lost = [want(k) for k in keys if want(k) not in _exports(f)]
        if lost: missing.append(f"{rel}: missing export(s) {', '.join(lost)}")
    return {"available": not missing, "missing": missing, **files}
