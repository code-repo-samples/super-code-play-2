"""Small JS code helpers shared by the framework and native renderers."""
import json, re
from correlate import PH, env_name

def q(s): return "'" + s.replace("\\", "\\\\").replace("'", "\\'").replace("\r", "").replace("\n", "\\n") + "'"

def template(s, base_prefix, base_var, svc, env_vars, url_vars=None):
    """JS template literal: escape, then swap host, {id}, {{var}} and secret markers for expressions."""
    s = s.replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${")
    if base_prefix and s.startswith(base_prefix): s = "\x00B\x00" + s[len(base_prefix):]
    def env(m):
        n = m.group(1)[1:] if m.group(1).startswith("@") else env_name(svc, m.group(1)); env_vars.add(n); return "${__ENV." + n + "}"
    s = re.sub(r"\{\{\s*(@?[\w.\-]+)\s*\}\}", env, s)
    if url_vars: s = PH.sub(lambda m: "${encodeURIComponent(" + url_vars[m.group(1)] + ")}" if m.group(1) in url_vars else m.group(0), s)
    return "`" + s.replace("\x00B\x00", "${" + base_var + "}") + "`"

def json_literal(body, svc, env_vars, indent=2):
    """JSON body as a JS literal (secret markers and {{vars}} become __ENV reads). Raises ValueError if not JSON."""
    out = json.dumps(json.loads(body), indent=indent, ensure_ascii=False)
    def secret(m): env_vars.add(m.group(1)); return "__ENV." + m.group(1)
    out = re.sub(r'"__K6ENV__(\w+)"', secret, out)
    def var(m):
        n = env_name(svc, m.group(1)); env_vars.add(n); return "__ENV." + n
    return re.sub(r'"\{\{\s*([\w.\-]+)\s*\}\}"', var, out)

def pad(text, n): return text.replace("\n", "\n" + " " * n)

def has_header(headers, name): return any(k.lower() == name.lower() for k in headers)
