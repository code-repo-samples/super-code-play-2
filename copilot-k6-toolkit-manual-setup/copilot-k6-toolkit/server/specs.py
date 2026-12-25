"""Normalize curl, HAR, Postman, URL and conversational API flows."""
import json
import os
import re
import shlex
from pathlib import Path
from urllib.parse import urlparse

DROP = {
    "host", "content-length", "connection", "accept-encoding", "accept-language",
    "user-agent", "origin", "referer", "cookie", "upgrade-insecure-requests",
    "cache-control", "pragma", "dnt", "priority", "te", "if-none-match",
    "if-modified-since", "keep-alive",
}
ASSET_EXT = {"css", "js", "mjs", "map", "png", "jpg", "jpeg", "gif", "svg", "ico", "webp", "woff", "woff2", "ttf", "otf", "eot", "mp4", "webm", "mp3"}
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


def _is_file(path):
    if not isinstance(path, str) or not path or len(path) > 240 or "\n" in path or "\r" in path or "\x00" in path:
        return False
    try:
        return os.path.isfile(path)
    except OSError:
        return False


def clean_headers(h):
    out = {}
    for k, v in (h or {}).items():
        kl = k.lower()
        if kl in DROP or kl.startswith("sec-") or kl.startswith(":"):
            continue
        out[k] = v
    return out


def from_curl(text):
    text = re.sub(r"\\\r?\n|\^\r?\n", " ", text)
    if '^"' in text:
        text = text.replace('^\\^"', '\\"').replace('^"', '"').replace("^%", "%").replace("^&", "&").replace("^^", "^")
    specs = []
    for cmd in re.split(r"(?m)^\s*(?=curl\b)", text):
        cmd = cmd.strip()
        if not cmd.startswith("curl"):
            continue
        t = shlex.split(cmd)
        method, url, headers, data, user = None, None, {}, [], None
        i = 1
        while i < len(t):
            a = t[i]
            if a in ("-X", "--request") and i + 1 < len(t):
                method = t[i + 1].upper(); i += 2
            elif a in ("-H", "--header") and i + 1 < len(t):
                k, _, v = t[i + 1].partition(":"); headers[k.strip()] = v.strip(); i += 2
            elif a in ("-d", "--data", "--data-raw", "--data-binary", "--data-ascii", "--data-urlencode", "--json") and i + 1 < len(t):
                data.append(t[i + 1]); i += 2
                if a == "--json": headers.setdefault("Content-Type", "application/json")
            elif a in ("-u", "--user") and i + 1 < len(t):
                user = t[i + 1]; i += 2
            elif a == "--url" and i + 1 < len(t):
                url = t[i + 1]; i += 2
            elif a in ("-b", "--cookie", "-A", "--user-agent", "-e", "--referer", "-o", "--output", "--connect-timeout", "-m", "--max-time", "--proxy", "-x", "--cert", "--key", "--cacert"):
                i += 2
            elif a.startswith("-"):
                i += 1
            else:
                url = url or a; i += 1
        if user:
            headers["Authorization"] = "Basic <from-env>"
        body = "&".join(data) if data else None
        if url:
            specs.append({"method": method or ("POST" if body else "GET"), "url": url, "headers": clean_headers(headers), "body": body, "status": None})
    return specs


def from_har(path, keep=("document", "xhr", "fetch"), exclude_hosts=(), dedupe=True):
    har = json.loads(Path(path).read_text(encoding="utf-8"))
    specs, dropped = [], 0
    for e in har["log"]["entries"]:
        r, resp = e["request"], e["response"]
        url, method = r["url"], r["method"].upper()
        host = urlparse(url).hostname or ""
        if method == "OPTIONS" or url.startswith(("data:", "chrome-extension:", "blob:")) or host in exclude_hosts:
            dropped += 1; continue
        if 300 <= resp["status"] < 400:
            dropped += 1; continue
        rtype = (e.get("_resourceType") or "").lower()
        if rtype:
            ok = rtype in keep
        else:
            mime = (resp.get("content", {}).get("mimeType") or "").lower()
            path_part = urlparse(url).path
            ext = path_part.rsplit(".", 1)[-1].lower() if "." in path_part else ""
            ok = ext not in ASSET_EXT and any(x in mime for x in ("html", "json", "xml", "text/plain"))
        if not ok:
            dropped += 1; continue
        headers = clean_headers({h["name"]: h["value"] for h in r.get("headers", [])})
        body = (r.get("postData") or {}).get("text")
        s = {"method": method, "url": url, "headers": headers, "body": body, "status": resp["status"] if 200 <= resp["status"] < 300 else None}
        if dedupe and specs and (specs[-1]["method"], specs[-1]["url"]) == (method, url):
            dropped += 1; continue
        specs.append(s)
    return specs, dropped


def _pm_flatten(items, folder=""):
    for it in items:
        if "item" in it:
            yield from _pm_flatten(it["item"], f"{folder}{it['name']}/")
        elif "request" in it:
            yield folder, it


def from_postman(path):
    col = json.loads(Path(path).read_text(encoding="utf-8"))
    specs = []
    for folder, it in _pm_flatten(col["item"]):
        r = it["request"]
        url = r["url"]["raw"] if isinstance(r["url"], dict) else r["url"]
        headers = clean_headers({h["key"]: h["value"] for h in r.get("header", []) if not h.get("disabled")})
        specs.append({"method": r["method"].upper(), "url": url, "headers": headers, "body": (r.get("body") or {}).get("raw"), "status": None, "title": it["name"]})
    return specs


def _balanced_json(lines, start):
    """Return a balanced JSON object/array beginning at lines[start], if present."""
    first = lines[start].lstrip()
    if not first.startswith(("{", "[")):
        return None, start
    text, depth, in_string, escaped = [], 0, False, False
    opened = False
    for idx in range(start, len(lines)):
        line = lines[idx]
        text.append(line)
        for ch in line:
            if in_string:
                if escaped: escaped = False
                elif ch == "\\": escaped = True
                elif ch == '"': in_string = False
                continue
            if ch == '"': in_string = True
            elif ch in "{[": depth += 1; opened = True
            elif ch in "}]":
                depth -= 1
                if opened and depth == 0:
                    raw = "\n".join(text)
                    try:
                        return json.loads(raw), idx
                    except json.JSONDecodeError:
                        return raw, idx
    return "\n".join(text), len(lines) - 1


def _normalise_url(url, base_url=None):
    url = url.strip().strip("`<>").rstrip(",;")
    if url.startswith(("/", "{", ":")) and base_url:
        return base_url.rstrip("/") + "/" + url.lstrip("/")
    return url


def from_prose(text):
    """Parse explicit HTTP operations from conversational text.

    Standalone URLs are endpoint definitions only. They do not become GETs unless
    the surrounding text explicitly says GET/read/retrieve/fetch/list.
    """
    lines = text.replace("\r", "").split("\n")
    base_url = None
    for line in lines:
        if re.search(r"\b(base\s*url|baseurl|host)\s*[:=]", line, re.I):
            m = re.search(r"https?://[^\s`<>]+", line, re.I)
            if m:
                base_url = m.group(0).rstrip("/.,;")
                break

    requests, endpoint_definitions, notes = [], [], []
    pending_method = None
    current = None
    skip_until = -1

    def finish():
        nonlocal current
        if current:
            current["headers"] = clean_headers(current.get("headers", {}))
            current.setdefault("status", None)
            requests.append(current)
            current = None

    for i, raw in enumerate(lines):
        if i <= skip_until:
            continue
        line = raw.strip()
        if not line:
            continue
        # Method on its own line; the URL may be on the next line.
        if re.fullmatch(r"(?:[-*]\s*)?(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s*", line, re.I):
            finish(); pending_method = line.split()[-1].upper(); continue

        # Explicit method and URL on the same line, including prose such as
        # "Create an object using POST /objects".
        mm = re.search(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(https?://[^\s`<>]+|/[^\s`<>]+)", line, re.I)
        if pending_method and re.match(r"(?:https?://|/)", line):
            finish(); method, url = pending_method, line.split()[0]; pending_method = None
            current = {"method": method, "url": _normalise_url(url, base_url), "headers": {}, "body": None, "status": None}
            continue
        if mm:
            finish()
            method, url = mm.group(1).upper(), mm.group(2).rstrip(",.;")
            current = {"method": method, "url": _normalise_url(url, base_url), "headers": {}, "body": None, "status": None}
            continue

        # Endpoint-only lines are retained as context but never become GETs.
        um = re.search(r"https?://[^\s`<>]+", line, re.I)
        if um and not re.search(r"\b(base\s*url|baseurl|host)\s*[:=]", line, re.I):
            if pending_method:
                finish(); current = {"method": pending_method, "url": _normalise_url(um.group(0), base_url), "headers": {}, "body": None, "status": None}
                pending_method = None
            elif re.search(r"\b(read|retrieve|fetch|list|get)\b", line, re.I):
                finish(); requests.append({"method": "GET", "url": _normalise_url(um.group(0), base_url), "headers": {}, "body": None, "status": None})
            else:
                endpoint_definitions.append(um.group(0).rstrip(",.;"))
            continue
        if pending_method and re.match(r"^/[^\s]+", line):
            finish(); current = {"method": pending_method, "url": _normalise_url(line.split()[0], base_url), "headers": {}, "body": None, "status": None}
            pending_method = None
            continue

        if re.match(r"^(?:[-*]\s*)?/[A-Za-z0-9_{}:./?=&%+-]+$", line):
            endpoint_definitions.append(_normalise_url(line.lstrip("-* "), base_url))
            continue

        # An explicit natural-language read verb can make an adjacent endpoint a GET.
        read_verb = re.search(r"\b(read|retrieve|fetch|list|get)\b", line, re.I)
        if read_verb:
            path = re.search(r"(https?://[^\s`<>]+|/[^\s`<>]+)", line)
            if path:
                finish(); requests.append({"method": "GET", "url": _normalise_url(path.group(1), base_url), "headers": {}, "body": None, "status": None})
                continue
            if line.rstrip().endswith(":") or re.match(r"^(read|retrieve|fetch|list|get)\b", line, re.I):
                pending_method = "GET"
            continue

        # Associate a JSON object/array immediately following an explicit request.
        if current and line.startswith(("{", "[")):
            body, end = _balanced_json(lines, i)
            current["body"] = json.dumps(body, ensure_ascii=False) if not isinstance(body, str) else body
            skip_until = end
            continue

        if current:
            header_match = re.match(r"^([A-Za-z][A-Za-z0-9-]{1,60})\s*:\s*(.+)$", line)
            if header_match and header_match.group(1).lower() in {
                "authorization", "content-type", "accept", "x-api-key", "x-requested-with"
            }:
                current.setdefault("headers", {})[header_match.group(1)] = header_match.group(2).strip()
                continue

        # Expected status can be stated in prose without inventing one.
        if current:
            sm = re.search(r"(?:expected\s+)?status(?:\s+code)?\s*[:=]?\s*(\d{3})", line, re.I)
            if sm:
                current["status"] = int(sm.group(1))

    finish()
    if pending_method:
        notes.append(f"A {pending_method} method was provided without a following URL; it was not generated.")

    # Resolve path placeholders against the nearest preceding POST response.
    for req_index, req in enumerate(requests):
        req.setdefault("variablesToExtract", [])
        placeholders = re.findall(r"\{([A-Za-z_][\w.-]*)\}|:([A-Za-z_][\w.-]*)", req["url"])
        for var in list(dict.fromkeys(a or b for a, b in placeholders)):
            req.setdefault("variablesRequired", []).append(var)
            create = next((candidate for candidate in reversed(requests[:req_index]) if candidate["method"] == "POST"), None)
            if create:
                create.setdefault("variablesToExtract", [])
                item = {"name": var, "jsonPath": var}
                if item not in create["variablesToExtract"]:
                    create["variablesToExtract"].append(item)
                req.setdefault("dependencies", []).append("create_response")
            else:
                notes.append(f"Unresolved placeholder {{{var}}}: no preceding POST response is available to extract it.")
        if req.get("variablesRequired"):
            req["variablesRequired"] = list(dict.fromkeys(req["variablesRequired"]))
        if req.get("dependencies"):
            req["dependencies"] = list(dict.fromkeys(req["dependencies"]))

    if any(req.get("variablesToExtract") for req in requests):
        notes.append("Response correlation assumes the create response exposes the matching field at the top level (for example, `id`); adjust jsonPath if the API response is nested.")

    if endpoint_definitions and not requests:
        notes.append("Standalone URLs were treated as endpoint definitions, not GET requests. Add an HTTP method or an explicit read/retrieve/list instruction to generate requests.")
    elif endpoint_definitions:
        notes.append(f"{len(endpoint_definitions)} standalone endpoint URL(s) were retained as context and were not generated as requests.")
    if requests and not any(re.search(r"\b(GET|POST|PUT|PATCH|DELETE)\b", x, re.I) for x in lines):
        notes.append("No explicit HTTP methods were found.")
    return requests, {"base_url": base_url, "endpoints": endpoint_definitions}, notes


def load(source, source_type="auto", har_keep=("document", "xhr", "fetch")):
    """Return (specs, kind, dropped, notes, metadata)."""
    notes, metadata = [], {}
    s = source.strip()
    if source_type == "auto":
        if s.lower().startswith("curl") or re.search(r"(?m)^\s*curl\s", s):
            source_type = "curl"
        elif _is_file(s):
            if s.lower().endswith(".har"): source_type = "har"
            elif s.lower().endswith(".json"):
                data = json.loads(Path(s).read_text(encoding="utf-8"))
                source_type = "postman" if "item" in data else "har"
            elif s.lower().endswith((".txt", ".md")):
                source_type = "prose"
            else: source_type = "curl"
        elif re.fullmatch(r"https?://\S+", s):
            source_type = "url"
        else:
            source_type = "prose"
    if source_type == "curl":
        txt = Path(s).read_text(encoding="utf-8") if _is_file(s) else s
        sp = from_curl(txt)
        if '^"' in txt: notes.append("Windows-cmd curl detected: verify quoting in the generated script.")
        return sp, "curl", 0, notes, metadata
    if source_type == "url":
        notes.append("The URL is treated as an endpoint definition, not an implicit GET. Specify GET/read/retrieve/fetch/list to generate a request.")
        return [], "url", 0, notes, {"base_url": None, "endpoints": [s]}
    if source_type == "har":
        sp, dropped = from_har(s, tuple(har_keep)); return sp, "har", dropped, notes, metadata
    if source_type == "postman":
        return from_postman(s), "postman", 0, notes, metadata
    if source_type in ("prose", "text", "conversation"):
        prose_text = Path(s).read_text(encoding="utf-8") if _is_file(s) else s
        sp, metadata, prose_notes = from_prose(prose_text)
        return sp, "prose", 0, notes + prose_notes, metadata
    raise ValueError(f"unknown source_type {source_type}")
