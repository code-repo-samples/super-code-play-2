import re, collections

_NORM = [(re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', re.I), '<uuid>'),
         (re.compile(r'\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?Z?\b'), '<ts>'),
         (re.compile(r'(Bearer\s+)?eyJ[\w\-\.]+'), '<jwt>'),
         (re.compile(r'\b\d+\b'), '<n>')]
_MASK = re.compile(r'((?:Bearer\s+)|(?:token|password|secret|apikey|api_key)["\'=:\s]+)[^\s"\',;]+', re.I)
_HIT = re.compile(r'(?i)\b(error|err|fatal|panic|exception|fail(ed|ure)?|timeout|timed out|refused|denied|unauthori[sz]ed|forbidden|warn(ing)?|[45]\d\d)\b')

def digest_lines(lines, top=10, max_len=220):
    total, hits = 0, 0
    groups = collections.OrderedDict()
    for i, line in enumerate(lines, 1):
        line = line.rstrip()
        if not line: continue
        total += 1
        if not _HIT.search(line): continue
        hits += 1
        key = line[:400]
        for rx, rep in _NORM: key = rx.sub(rep, key)
        g = groups.setdefault(key, {"count": 0, "first_line": i, "sample": _MASK.sub(r"\1<masked>", line)[:max_len]})
        g["count"] += 1
    ranked = sorted(groups.values(), key=lambda g: -g["count"])[:top]
    return {"total_lines": total, "matching_lines": hits, "distinct_patterns": len(groups), "top": ranked}

def digest_text(text, top=10): return digest_lines(text.splitlines(), top)

def digest_file(path, top=10):
    with open(path, errors="replace") as f:
        return digest_lines(f, top)
