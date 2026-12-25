"""Turn curl / HAR / Postman / URL into a common list of request specs."""
import json, os, re, shlex
from urllib.parse import urlparse

DROP = {"host", "content-length", "connection", "accept-encoding", "accept-language", "user-agent", "origin",
        "referer", "cookie", "upgrade-insecure-requests", "cache-control", "pragma", "dnt", "priority", "te",
        "if-none-match", "if-modified-since", "keep-alive"}
ASSET_EXT = {"css", "js", "mjs", "map", "png", "jpg", "jpeg", "gif", "svg", "ico", "webp", "woff", "woff2", "ttf", "otf", "eot", "mp4", "webm", "mp3"}

def clean_headers(h):
    out = {}
    for k, v in h.items():
        kl = k.lower()
        if kl in DROP or kl.startswith("sec-") or kl.startswith(":"): continue
        out[k] = v
    return out

def from_curl(text):
    text = re.sub(r"\\\r?\n|\^\r?\n", " ", text)
    if '^"' in text:
        text = text.replace('^\\^"', '\\"').replace('^"', '"').replace("^%", "%").replace("^&", "&").replace("^^", "^")
    specs = []
    for cmd in re.split(r"(?m)^\s*(?=curl\b)", text):
        cmd = cmd.strip()
        if not cmd.startswith("curl"): continue
        t = shlex.split(cmd)
        method, url, headers, data, user = None, None, {}, [], None
        i = 1
        while i < len(t):
            a = t[i]
            if a in ("-X", "--request"): method = t[i + 1].upper(); i += 2
            elif a in ("-H", "--header"):
                k, _, v = t[i + 1].partition(":"); headers[k.strip()] = v.strip(); i += 2
            elif a in ("-d", "--data", "--data-raw", "--data-binary", "--data-ascii", "--data-urlencode", "--json"):
                data.append(t[i + 1]); i += 2
                if a == "--json": headers.setdefault("Content-Type", "application/json")
            elif a in ("-u", "--user"): user = t[i + 1]; i += 2
            elif a == "--url": url = t[i + 1]; i += 2
            elif a in ("-b", "--cookie", "-A", "--user-agent", "-e", "--referer", "-o", "--output", "--connect-timeout",
                       "-m", "--max-time", "--proxy", "-x", "--cert", "--key", "--cacert"): i += 2
            elif a.startswith("-"): i += 1
            else: url = url or a; i += 1
        if user: headers["Authorization"] = "Basic <from-env>"
        body = "&".join(data) if data else None
        specs.append({"method": method or ("POST" if body else "GET"), "url": url, "headers": clean_headers(headers), "body": body, "status": 200})
    return specs

def from_har(path, keep=("document", "xhr", "fetch"), exclude_hosts=(), dedupe=True):
    har = json.load(open(path, encoding="utf-8"))
    specs, dropped = [], 0
    for e in har["log"]["entries"]:
        r, resp = e["request"], e["response"]
        url, method = r["url"], r["method"].upper()
        host = urlparse(url).hostname or ""
        if method == "OPTIONS" or url.startswith(("data:", "chrome-extension:", "blob:")) or host in exclude_hosts: dropped += 1; continue
        if 300 <= resp["status"] < 400: dropped += 1; continue
        rtype = (e.get("_resourceType") or "").lower()
        if rtype: ok = rtype in keep
        else:
            mime = (resp.get("content", {}).get("mimeType") or "").lower()
            ext = urlparse(url).path.rsplit(".", 1)[-1].lower() if "." in urlparse(url).path else ""
            ok = ext not in ASSET_EXT and any(x in mime for x in ("html", "json", "xml", "text/plain"))
        if not ok: dropped += 1; continue
        headers = clean_headers({h["name"]: h["value"] for h in r.get("headers", [])})
        body = (r.get("postData") or {}).get("text")
        st = resp["status"] if 200 <= resp["status"] < 300 else 200
        s = {"method": method, "url": url, "headers": headers, "body": body, "status": st}
        if dedupe and specs and (specs[-1]["method"], specs[-1]["url"]) == (method, url): dropped += 1; continue
        specs.append(s)
    return specs, dropped

def _pm_flatten(items, folder=""):
    for it in items:
        if "item" in it: yield from _pm_flatten(it["item"], f"{folder}{it['name']}/")
        elif "request" in it: yield folder, it

def from_postman(path):
    col = json.load(open(path, encoding="utf-8"))
    specs = []
    for folder, it in _pm_flatten(col["item"]):
        r = it["request"]
        url = r["url"]["raw"] if isinstance(r["url"], dict) else r["url"]
        headers = clean_headers({h["key"]: h["value"] for h in r.get("header", []) if not h.get("disabled")})
        specs.append({"method": r["method"].upper(), "url": url, "headers": headers, "body": (r.get("body") or {}).get("raw"), "status": 200, "title": it["name"]})
    return specs

def load(source, source_type="auto", har_keep=("document", "xhr", "fetch")):
    """Returns (specs, kind, dropped, notes)."""
    notes = []
    s = source.strip()
    if source_type == "auto":
        if s.lower().startswith("curl"): source_type = "curl"
        elif re.match(r"https?://", s): source_type = "url"
        elif os.path.isfile(s):
            if s.lower().endswith(".har"): source_type = "har"
            elif s.lower().endswith(".json"):
                source_type = "postman" if "item" in json.load(open(s, encoding="utf-8")) else "har"
            else: source_type = "curl"
        else: raise ValueError("source is not a file, URL or curl command")
    if source_type == "curl":
        txt = open(s, encoding="utf-8").read() if os.path.isfile(s) else s
        sp = from_curl(txt)
        if '^"' in txt: notes.append("Windows-cmd curl detected: verify quoting in the generated script.")
        return sp, "curl", 0, notes
    if source_type == "url": return [{"method": "GET", "url": s, "headers": {}, "body": None, "status": 200}], "url", 0, notes
    if source_type == "har":
        sp, dropped = from_har(s, tuple(har_keep)); return sp, "har", dropped, notes
    if source_type == "postman": return from_postman(s), "postman", 0, notes
    raise ValueError(f"unknown source_type {source_type}")
