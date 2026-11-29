#!/usr/bin/env python3
"""Extract SQL queries from Node.js / TypeScript code, grouped by file, folder or repo.

python extract_sql.py --root ./svc-a ./svc-b ./svc-c --out queries.txt --group-by file
(--out ending in .txt writes the plain-text queries format, anything else writes JSON)

Handles 'single', "double" and `template` strings, multi-line templates, and
"SELECT ..." + "..." + variable + "..." concatenation. ${x} or + x becomes @x.
Output entries marked review=true had inline values turned into @params: check them.
"""
import argparse, json, os, re

SKIP_DIRS = {"node_modules", ".git", "dist", "build", "coverage", ".next"}
EXTS = (".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx")
IDENT = re.compile(r"[A-Za-z_$][\w$]*")
SQL_RE = re.compile(r"^\s*(SELECT|WITH)\b.*\b(FROM|UNNEST)\b", re.I | re.S)
DML_RE = re.compile(r"^\s*(INSERT|UPDATE|DELETE|MERGE)\b", re.I)
STRONG = re.compile(r"[*,@(]|\b(WHERE|JOIN|GROUP BY|ORDER BY|LIMIT|UNNEST)\b", re.I)
NOISE = {"toString", "trim", "join", "toLowerCase", "toUpperCase", "String", "Number", "map"}
MARK = "\x00"  # marks placeholders we generated (vs. @params already in the SQL)


def tokenize(src):
    toks, i, n, line = [], 0, len(src), 1
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1; i += 1
        elif c.isspace():
            i += 1
        elif src.startswith("//", i):
            while i < n and src[i] != "\n": i += 1
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2); j = n if j < 0 else j + 2
            line += src.count("\n", i, j); i = j
        elif c in "'\"":
            j, buf = i + 1, []
            while j < n and src[j] != c and src[j] != "\n":
                if src[j] == "\\" and j + 1 < n:
                    buf.append({"n": " ", "t": " "}.get(src[j + 1], src[j + 1])); j += 2
                else:
                    buf.append(src[j]); j += 1
            toks.append(("str", "".join(buf), line)); i = j + 1
        elif c == "`":
            j, buf, start = i + 1, [], line
            while j < n and src[j] != "`":
                if src[j] == "\\" and j + 1 < n:
                    buf.append(src[j + 1]); j += 2
                elif src.startswith("${", j):
                    depth, k = 1, j + 2
                    while k < n and depth:
                        depth += {"{": 1, "}": -1}.get(src[k], 0); k += 1
                    ids = [x for x in IDENT.findall(src[j + 2:k - 1]) if x not in NOISE]
                    buf.append(MARK + (ids[-1] if ids else "p")); j = k
                else:
                    if src[j] == "\n": line += 1
                    buf.append(src[j]); j += 1
            toks.append(("str", "".join(buf), start)); i = j + 1
        elif c == "+":
            toks.append(("plus", c, line)); i += 1
        else:
            m = IDENT.match(src, i)
            if m:
                toks.append(("id", m.group(), line)); i = m.end()
            else:
                toks.append(("other", c, line)); i += 1
    return toks


def group_concats(toks):
    """Join  "a" + "b" + expr + "c"  into one string; expr becomes a placeholder."""
    out, i = [], 0
    while i < len(toks):
        if toks[i][0] != "str":
            i += 1; continue
        parts, line = [toks[i][1]], toks[i][2]
        i += 1
        while i + 1 < len(toks) and toks[i][0] == "plus":
            i += 1
            if toks[i][0] == "str":
                parts.append(toks[i][1]); i += 1
                continue
            depth, ids = 0, []
            while i < len(toks):
                k, v, _ = toks[i]
                if (k in ("plus", "str")) and depth == 0: break
                if k == "other" and v in "([{": depth += 1
                elif k == "other" and v in ")]}":
                    if depth == 0: break
                    depth -= 1
                elif k == "other" and v in ",;" and depth == 0: break
                if k == "id" and v not in NOISE: ids.append(v)
                i += 1
            parts.append(MARK + (ids[-1] if ids else "p"))
        out.append(("".join(parts), line))
    return out


def group_of(rel, mode):
    parts = rel.split("/")  # rel = "<repo folder>/path/inside/repo/file.js"
    if mode == "repo":
        return parts[0]
    if mode == "folder":
        return "/".join(parts[:-1]) or parts[0]
    return rel


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", nargs="+", required=True, help="one or more source folders (repos)")
    ap.add_argument("--out", default="queries.txt", help=".txt = text format, otherwise JSON")
    ap.add_argument("--group-by", choices=["file", "folder", "repo"], default="file")
    ap.add_argument("--no-dedupe", action="store_true", help="keep identical SQL found in several places")
    ap.add_argument("--include-tests", action="store_true")
    a = ap.parse_args()

    found, files = {}, 0
    for root in a.root:
        base = os.path.dirname(os.path.abspath(root))
        for dp, dns, fns in os.walk(root):
            dns[:] = sorted(d for d in dns if d not in SKIP_DIRS)
            for fn in sorted(fns):
                if not fn.endswith(EXTS): continue
                if not a.include_tests and re.search(r"\.(test|spec)\.", fn): continue
                path = os.path.join(dp, fn)
                try:
                    src = open(path, encoding="utf-8", errors="ignore").read()
                except OSError:
                    continue
                files += 1
                rel = os.path.relpath(path, base).replace(os.sep, "/")
                for text, line in group_concats(tokenize(src)):
                    norm = re.sub(r"\s+", " ", text).strip()
                    if not (SQL_RE.match(norm) or DML_RE.match(norm)): continue
                    sql = norm.replace(MARK, "@")
                    key = (sql, rel, line) if a.no_dedupe else sql
                    e = found.setdefault(key, dict(sql=sql, review=MARK in norm, dml=bool(DML_RE.match(norm)),
                                                   low=not (STRONG.search(norm) or DML_RE.match(norm)), sources=[]))
                    e["sources"].append((rel, line))

    queries = []
    for e in found.values():
        rel, line = e["sources"][0]
        names = sorted(set(re.findall(r"@(\w+)", e["sql"])))
        q = dict(group=group_of(rel, a.group_by),
                 name=f"{'/'.join(rel.split('/')[1:]) or rel}:{line}",
                 sql=e["sql"], enabled=not (e["dml"] or e["low"]),
                 sources=[f"{r}:{l}" for r, l in e["sources"]], _k=(group_of(rel, a.group_by), rel, line))
        if names:
            q["param_sets"] = [{k: "FILL_ME" for k in names}]
        if e["review"]: q["review"] = True
        if e["dml"]: q["dml"] = True
        if e["low"]: q["low_confidence"] = True
        queries.append(q)
    queries.sort(key=lambda q: q["_k"])
    for q in queries:
        del q["_k"]

    if a.out.lower().endswith(".txt"):
        out, last = ["# Generated by extract_sql.py. Replace FILL_ME values; check REVIEW items.", ""], None
        for q in queries:
            if q["group"] != last:
                last = q["group"]
                out += [f"-- group: {last}", ""]
            out.append(f"-- name: {q['name']}")
            if len(q["sources"]) > 1:
                out.append("-- also found in: " + ", ".join(q["sources"][1:]))
            if q.get("review"):
                out.append("-- REVIEW: an inline value was converted to an @param")
            if q.get("param_sets"):
                out.append("-- params: " + json.dumps(q["param_sets"][0]))
            if not q["enabled"]:
                out.append("-- enabled: false")
            out += [q["sql"] + ";", ""]
        open(a.out, "w", encoding="utf-8").write("\n".join(out))
    else:
        json.dump(queries, open(a.out, "w"), indent=2)

    print(f"{files} files scanned, {len(queries)} queries -> {a.out}  (grouped by {a.group_by})")
    counts = {}
    for q in queries:
        counts[q["group"]] = counts.get(q["group"], 0) + 1
    for g, n in counts.items():
        print(f"  {n:3d}  {g}")
    print(f"  {sum('param_sets' in q for q in queries)} need parameter values (FILL_ME), "
          f"{sum(q.get('review', False) for q in queries)} to review, "
          f"{sum(not q['enabled'] for q in queries)} disabled (DML or not clearly SQL)")


if __name__ == "__main__":
    main()
