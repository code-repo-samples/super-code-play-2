"""Parse prose / conversational API descriptions into request specs (deterministic, no model needed).
Handles: 'METHOD url', method alone on a line, bare URLs, JSON or form bodies, headers, and the optional
directives 'expect: 201', 'extract: data.id', 'think: 2'. Explanatory text is ignored.
Anything that cannot be read safely raises NeedsInput instead of being guessed."""
import json, re

METHODS = "GET|POST|PUT|PATCH|DELETE|HEAD"
URL_RX = re.compile(r"https?://[^\s<>\"'`]+")
VERBS = [("DELETE", r"delete|remove"), ("PATCH", r"patch"), ("PUT", r"update|replace"), ("POST", r"create|add|submit|post"), ("GET", r"get|read|fetch|list|view")]
HEADER_RX = re.compile(r"^(authorization|content-type|accept|cookie|api-?key|x-[\w\-]+|[\w\-]+-(?:key|token|id))\s*:\s*(\S.*)$", re.I)
FORM_RX = re.compile(r"^[\w.\-\[\]]+=[^&\s]*(&[\w.\-\[\]]+=[^&\s]*)*$")

class NeedsInput(ValueError):
    def __init__(self, questions): super().__init__("; ".join(questions)); self.questions = questions

def _balanced(text, start):
    """end index (exclusive) of the JSON value opening at start, or -1"""
    depth, quote, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if quote:
            if esc: esc = False
            elif c == "\\": esc = True
            elif c == '"': quote = False
        elif c == '"': quote = True
        elif c in "{[": depth += 1
        elif c in "}]":
            depth -= 1
            if depth == 0: return i + 1
    return -1

def parse(text):
    """Returns (specs, notes)."""
    text = text.replace("\r\n", "\n").lstrip("\ufeff")
    specs, notes, problems, pending, pos, ignored = [], [], [], None, 0, 0
    lines = text.split("\n")
    offs = []
    for l in lines: offs.append(pos); pos += len(l) + 1
    i = 0
    while i < len(lines):
        raw = lines[i]; line = raw.strip()
        line = re.sub(r"^(?:[-*\u2022]\s+|\d+[.)]\s+)", "", line).strip().strip("`")
        if not line or line.startswith("``") or line in ("json", "http"): i += 1; continue
        m = re.match(rf"^({METHODS})\b\s*:?\s*(?=[\[{{])", line, re.I)
        if line[0] in "{[" or (m and not URL_RX.search(line)):
            start = offs[i] + min([x for x in (raw.find("{"), raw.find("[")) if x >= 0])
            end = _balanced(text, start)
            if end < 0: problems.append(f"line {i + 1}: JSON body is not closed (unbalanced brackets)"); break
            block = text[start:end]
            try: json.loads(block)
            except ValueError:
                fixed = block.replace("\u201c", '"').replace("\u201d", '"').replace("\u00a0", " ")
                try: json.loads(fixed); block = fixed; notes.append(f"line {i + 1}: converted curly quotes in the JSON body")
                except ValueError as e: problems.append(f"line {i + 1}: body is not valid JSON ({e.msg}); please correct it"); block = None
            if block:
                s = specs[-1] if specs else None
                if not s or s["body"] is not None: problems.append(f"line {i + 1}: a body is not attached to any request; put METHOD and URL above it")
                elif s["method"] in ("GET", "HEAD"):
                    if s.get("assumed"): problems.append(f"line {i + 1}: a body follows {s['url']} but no method is given; is it POST, PUT or PATCH?")
                    else: notes.append(f"line {i + 1}: body after a {s['method']} request ignored")
                else: s["body"] = block
            while i < len(lines) and offs[i] < end: i += 1
            continue
        only = re.match(rf"^({METHODS})\s*:?$", line, re.I)
        if only: pending = only.group(1).upper(); i += 1; continue
        if not HEADER_RX.match(line): line = re.sub(r"<([A-Za-z_]\w*)>", r"{\1}", line)
        urls = [(x.group().rstrip(".,;:)"), x.start()) for x in URL_RX.finditer(line)] if not HEADER_RX.match(line) else []
        rel = re.match(rf"^({METHODS})\s+(/\S*)", line)
        if not urls and rel: urls = [("https://relative.invalid" + rel.group(2).rstrip(".,;:)"), 4)]
        base = re.match(r"^base[ _-]?url\s*[:=]", line, re.I)
        if urls and base: i += 1; continue
        if urls:
            prev_end = 0
            for url, at in urls:
                before = line[prev_end:at]; prev_end = at + len(url)
                mm = re.findall(rf"\b({METHODS})\b", before) or re.findall(rf"^\s*({METHODS})\b", before, re.I)
                assumed = False
                if mm: method = mm[-1].upper()
                elif pending: method = pending
                else:
                    hit = [(x.start(), meth) for meth, rx in VERBS for x in re.finditer(rf"\b(?:{rx})\b", before, re.I)]
                    method, assumed = (max(hit)[1] if hit else "GET"), True
                    notes.append(f"{method} assumed for {url} (" + ("from the wording" if hit else "no method given") + ")")
                pending = None
                specs.append({"method": method, "url": url, "headers": {}, "body": None, "assumed": assumed})
            i += 1; continue
        d = re.match(r"^(?:expect(?:ed)?)(?:\s+status(?:es)?)?\s*[:=]?\s*((?:[1-5]\d\d)(?:\s*(?:,|/|or)\s*[1-5]\d\d)*)\s*\.?$", line, re.I)
        ex = re.match(r"^extract\s*[:=]?\s*([\w.\-]+)$", line, re.I)
        th = re.match(r"^think(?:\s*time)?\s*[:=]?\s*(\d+(?:\.\d+)?)\s*s?(?:ec(?:onds)?)?$", line, re.I)
        h = HEADER_RX.match(line)
        s = specs[-1] if specs else None
        if s and d: s["expect"] = [int(x) for x in re.findall(r"\d{3}", d.group(1))]
        elif s and ex: s["extract"] = ex.group(1)
        elif s and th: s["think"] = float(th.group(1))
        elif s and h:
            if h.group(1).lower() != "cookie": s["headers"][h.group(1)] = h.group(2).strip()
        elif s and s["body"] is None and s["method"] in ("POST", "PUT", "PATCH") and FORM_RX.match(line):
            s["body"] = line; s["headers"].setdefault("Content-Type", "application/x-www-form-urlencoded")
        else: ignored += 1
        i += 1
    if pending: problems.append(f"{pending} has no URL after it")
    if not specs: problems.append("no URL or 'METHOD /path' found; give at least one, e.g. POST https://host/path")
    if problems: raise NeedsInput(problems)
    out, seen = [], set()
    for s in specs:
        k = (s["method"], s["url"], s["body"])
        if k in seen: notes.append(f"duplicate {s['method']} {s['url']} listed twice; generated once"); continue
        seen.add(k); s.pop("assumed"); out.append(s)
    if ignored: notes.append(f"{ignored} line(s) of explanatory text ignored")
    return out, notes
