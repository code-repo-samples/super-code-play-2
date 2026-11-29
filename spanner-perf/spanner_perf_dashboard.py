#!/usr/bin/env python3
"""Run Spanner queries N times, capture PROFILE plans, write an HTML dashboard.

pip install google-cloud-spanner
gcloud auth application-default login
python spanner_perf_dashboard.py --project P --instance I --database D \
    --queries queries.json --runs 10 --plan-runs 2 --out report.html
SELECT queries only (DML is not supported by this script).
"""
import argparse, datetime, html, json, os, random, re, statistics, time
try:
    from google.cloud import spanner
    from google.cloud.spanner_v1 import ExecuteSqlRequest, param_types
    from google.cloud.spanner_v1.types import PlanNode
except ImportError:  # only needed when actually connecting (not for --check)
    spanner = ExecuteSqlRequest = param_types = PlanNode = None

Mode = ExecuteSqlRequest.QueryMode if ExecuteSqlRequest else None
esc = html.escape


def num(v):
    """'3.2 msecs' / '120' -> float in ms (or plain number)."""
    if v is None:
        return 0.0
    s = str(v)
    m = re.search(r"[\d.]+", s)
    x = float(m.group()) if m else 0.0
    if "usec" in s: return x / 1000
    if "msec" in s: return x
    if "sec" in s: return x * 1000
    return x


def pct(vals, p):
    s = sorted(vals)
    k = (len(s) - 1) * p / 100
    f, c = int(k), min(int(k) + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def infer_type(v):
    if isinstance(v, bool): return param_types.BOOL
    if isinstance(v, int): return param_types.INT64
    if isinstance(v, float): return param_types.FLOAT64
    return param_types.STRING


def execute(db, q, mode, params=None):
    params = params or {}
    declared = q.get("types", {})  # e.g. {"start": "TIMESTAMP"}; others are inferred
    types = {k: getattr(param_types, declared[k]) if k in declared else infer_type(v)
             for k, v in params.items()} or None
    t0 = time.perf_counter()
    with db.snapshot() as snap:
        rs = snap.execute_sql(q["sql"], params=params or None,
                              param_types=types, query_mode=mode)
        rows = list(rs)  # consume rows so stats get populated
    return (time.perf_counter() - t0) * 1000, len(rows), rs.stats


def plan_html(stats):
    """Render plan nodes as nested list; return (html, has_full_scan)."""
    nodes = [PlanNode.to_dict(n) for n in stats.query_plan.plan_nodes]
    full, facts = [False], []

    def render(i, pdesc=""):
        n = nodes[i]
        md = n.get("metadata") or {}
        ex = n.get("execution_stats") or {}
        desc = (n.get("short_representation") or {}).get("description", "")
        facts.append(dict(i=i, name=n.get("display_name", ""), desc=desc, md=md, ex=ex, pdesc=pdesc,
                          kids=[c["child_index"] for c in n.get("child_links", [])]))
        tags = []
        for k in ("scan_type", "scan_target", "join_type", "call_type", "iterator_type"):
            if md.get(k):
                tags.append(f"{k.replace('_', ' ')}: {esc(str(md[k]))}")
        if str(md.get("full_scan", md.get("Full scan", ""))).lower() == "true":
            full[0] = True
            tags.append("FULL SCAN")
        for k, label in (("rows", "rows"), ("latency", "latency")):
            v = ex.get(k)
            if isinstance(v, dict) and "total" in v:
                tags.append(f"{label}: {esc(str(v['total']))} {esc(str(v.get('unit', '')))}")
        chips = "".join(
            f'<span class="chip{" bad" if t == "FULL SCAN" else ""}">{t}</span>' for t in tags)
        fdesc = desc if str(n.get("display_name", "")).startswith("Filter") else ""
        kids = "".join(render(c["child_index"], fdesc) for c in n.get("child_links", [])
                       if c["child_index"] < len(nodes) and c["child_index"] != i)
        kids = f"<ul>{kids}</ul>" if kids else ""
        d = f' <span class="desc">{esc(desc)}</span>' if desc else ""
        cls = ' class="scalar"' if n.get("kind") in ("SCALAR", 2) else ""  # small expression steps
        return f"<li{cls}><b>{esc(n.get('display_name', ''))}</b>{d}{chips}{kids}</li>"

    tree = render(0)
    return f'<ul class="tree">{tree}</ul>', full[0], facts


def node_lat(f):
    l = f["ex"].get("latency")
    return num(f"{l.get('total', 0)} {l.get('unit', 'msecs')}") if isinstance(l, dict) else None


def findings(facts, r, slow_ms):
    """Rule-based findings: (severity, observed fact, suggestion). No AI involved.
    Facts come straight from the plan/stats; suggestions are heuristics."""
    out = []
    for f in facts:
        md = f["md"]
        if str(md.get("full_scan", md.get("Full scan", ""))).lower() == "true":
            rows = f["ex"].get("rows")
            rows = rows.get("total") if isinstance(rows, dict) else None
            flt = f" Nearby filter in plan: {f['pdesc']}." if f["pdesc"] else ""
            out.append(("high",
                f"Full scan on {md.get('scan_target', '?')}" + (f" ({rows} rows read)" if rows else "") + "." + flt,
                "Consider an index on the columns used to filter or join this table, "
                "then re-run to confirm."))
    if r["ratio"] > 100:
        out.append(("high",
            f"{r['scanned']:,.0f} rows scanned to return {r['returned']:,.0f} ({r['ratio']:,.0f}x).",
            "A selective index or a tighter key-range predicate usually reduces this."))
    lats = {f["i"]: node_lat(f) for f in facts}
    root = lats.get(0)
    best = None
    for f in facts:
        if lats[f["i"]] is None:
            continue
        own = lats[f["i"]] - sum(lats.get(k) or 0 for k in f["kids"])
        if best is None or own > best[0]:
            best = (own, f)
    if best and root and best[0] >= 0.2 * root:
        own, f = best
        tip = ("Check that the join keys are indexed or interleaved." if "Join" in f["name"]
               else "Many per-row lookups; check batching and that the inner side uses a key lookup or index."
               if "Apply" in f["name"] else "")
        out.append(("med",
            f"{f['name']} accounts for about {own:.0f} ms ({own / root * 100:.0f}%) of plan time"
            + (f" ({f['desc']})" if f["desc"] else "") + ".", tip))
    if r["p50"] > 5 and r["p95"] > 2 * r["p50"]:
        out.append(("med", f"Latency is inconsistent: p95 {r['p95']:.0f} ms vs p50 {r['p50']:.0f} ms.",
                    "Possible cold caches or hotspots; repeat with more runs."))
    if r["srv"] > 0 and r["p50"] - r["srv"] > max(20, 0.5 * r["srv"]):
        out.append(("info", f"Client p50 is {r['p50'] - r['srv']:.0f} ms above server elapsed time.",
                    "Run from the same region as the instance to reduce network overhead."))
    if r["p95"] > slow_ms:
        out.append(("med", f"p95 {r['p95']:.0f} ms exceeds the {slow_ms:.0f} ms threshold.", ""))
    return out or [("ok", "No issues detected by the built-in rules.", "")]


def bars(vals, p50, labels=None):
    w, h = 320, 56
    mx = max(vals) * 1.15 or 1
    bw = w / len(vals)
    r = "".join(
        f'<rect x="{i*bw+2:.1f}" y="{h-v/mx*h:.1f}" width="{bw-4:.1f}" '
        f'height="{v/mx*h:.1f}" rx="2" class="bar"><title>run {i+1}: {v:.1f} ms{' | ' + esc(labels[i]) if labels else ''}</title></rect>'
        for i, v in enumerate(vals))
    y = h - p50 / mx * h
    return (f'<svg viewBox="0 0 {w} {h}" class="spark">{r}'
            f'<line x1="0" x2="{w}" y1="{y:.1f}" y2="{y:.1f}" class="p50"/></svg>')


CSS = """
:root{--bg:#f4f6fb;--card:#fff;--tx:#1b2333;--mut:#6b7488;--bd:#e3e8f2;--ac:#4f46e5;
--ok:#16a34a;--warn:#d97706;--bad:#dc2626;--okb:#dcfce7;--warnb:#fef3c7;--badb:#fee2e2}
@media(prefers-color-scheme:dark){:root{--bg:#0f1420;--card:#171e2e;--tx:#e8ecf5;--mut:#94a0b8;
--bd:#263048;--ac:#818cf8;--okb:#12341f;--warnb:#3a2b0c;--badb:#3d1717}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);
font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif}
header{padding:28px 32px;background:linear-gradient(135deg,#4f46e5,#7c3aed);color:#fff}
header h1{margin:0;font-size:22px}header p{margin:4px 0 0;opacity:.85}
main{max-width:1200px;margin:0 auto;padding:24px 20px 60px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px;margin-bottom:22px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:12px;padding:16px 18px}
.kpi small{color:var(--mut);display:block}.kpi b{font-size:26px}
h2{font-size:16px;margin:26px 0 10px}
.tw{overflow-x:auto;background:var(--card);border:1px solid var(--bd);border-radius:12px}
table{border-collapse:collapse;width:100%;min-width:760px}
th,td{padding:10px 14px;text-align:right;border-bottom:1px solid var(--bd);white-space:nowrap}
th{color:var(--mut);font-weight:600;font-size:12px;text-transform:uppercase}
th:first-child,td:first-child{text-align:left}tr:last-child td{border:0}
.meter{display:inline-block;width:90px;height:6px;background:var(--bd);border-radius:3px;
margin-left:8px;vertical-align:middle}.meter i{display:block;height:100%;background:var(--ac);border-radius:3px}
.badge{padding:2px 10px;border-radius:99px;font-size:12px;font-weight:600}
.OK{background:var(--okb);color:var(--ok)}.Slow,.Ratio{background:var(--warnb);color:var(--warn)}
.Full{background:var(--badb);color:var(--bad)}
.q h3{margin:0 0 8px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
pre{background:var(--bg);border:1px solid var(--bd);border-radius:8px;padding:10px 12px;
overflow-x:auto;margin:8px 0;font-size:12.5px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:10px;margin:12px 0}
.grid div{background:var(--bg);border-radius:8px;padding:8px 10px}
.grid small{color:var(--mut);display:block;font-size:11px}.grid b{font-size:16px}
.spark{width:100%;max-width:420px;height:64px}.bar{fill:var(--ac);opacity:.8}
.p50{stroke:var(--warn);stroke-dasharray:4 3;stroke-width:1.5}
details{margin-top:10px}summary{cursor:pointer;font-weight:600;color:var(--ac)}
.tree,.tree ul{list-style:none;padding-left:18px;border-left:1px dashed var(--bd);margin:4px 0}
.tree{border:0;padding:0}.tree li{margin:6px 0}
.desc{color:var(--mut);font-size:12.5px}
.chip{margin-left:6px;padding:1px 8px;border-radius:6px;background:var(--bg);
border:1px solid var(--bd);font-size:11.5px}.chip.bad{background:var(--badb);color:var(--bad);border-color:var(--bad)}
.finds{list-style:none;padding:0;margin:0}.f{padding:8px 12px;border-left:4px solid;border-radius:6px;background:var(--bg);margin:6px 0}
.f.high{border-color:var(--bad)}.f.med{border-color:var(--warn)}.f.info{border-color:var(--ac)}.f.ok{border-color:var(--ok)}
.gl{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px}.gl div{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:10px 12px;color:var(--mut)}.gl b{display:block;color:var(--tx)}
.scalar{opacity:.55}
tr.grp td{background:var(--head);color:var(--mut);font-weight:700;text-align:left}
h3.grp{margin:26px 0 8px;color:var(--mut);font-size:14px}
footer{color:var(--mut);text-align:center;font-size:12px;margin-top:30px}
"""


GLOSSARY = """<h2>How to read this report</h2><div class="gl">
<div><b>p50 / p95 / Max</b>Client latency over all timed runs. p50 = typical run (half were faster).
p95 = 95% of runs were faster, so it shows near-worst case. Max = slowest run.</div>
<div><b>Client latency</b>Wall-clock time measured by this script, including network.</div>
<div><b>Server elapsed</b>Time Spanner reports for executing the query, without network. Average of the profiled runs.</div>
<div><b>CPU</b>Spanner CPU time spent on the query. High CPU means expensive work even if latency looks fine.</div>
<div><b>Rows scanned / returned</b>Scanned = rows Spanner read while executing. Returned = rows sent back to the caller.</div>
<div><b>Scan ratio</b>Rows scanned divided by rows returned. Near 1x means the query reads about what it returns.
A very high ratio usually means a missing or unused index. It is normal for COUNT/SUM/GROUP BY queries, which read many rows to return few.</div>
<div><b>Full scan</b>The plan reads every row of a table. Fine for small tables, costly for large ones.</div>
<div><b>Explain plan</b>Spanner's step-by-step execution tree. Each node shows rows and latency; latency is cumulative, so a node includes its children. Faded lines are small expression steps (functions, constants).</div>
<div><b>Parameter values</b>The same query can behave differently per value (for example a customer with many orders). The table shows latency per value set.</div>
<div><b>Status</b>Full scan; Ratio &gt;100x; Slow (p95 above the threshold); OK. Findings marked Suggestion are heuristics to verify, not facts.</div>
</div>"""


def build(results, a, failed=()):
    flagged = sum(r["flag"] != "OK" for r in results)
    worst = max(results, key=lambda r: r["p95"]) if results else dict(p95=0, name="-")
    mx = worst["p95"] or 1
    rows, cards, last = "", "", None
    results = sorted(results, key=lambda r: r.get("group", ""))  # keeps order inside a group
    for r in results:
        if r.get("group") != last:
            last = r.get("group")
            if last:
                rows += f'<tr class="grp"><td colspan="9">{esc(last)}</td></tr>'
                cards += f'<h3 class="grp">{esc(last)}</h3>'
        cls = r["flag"].split()[0]
        rows += (f'<tr><td><a href="#{r["id"]}">{esc(r["name"])}</a></td>'
                 f'<td>{r["p50"]:.1f}</td><td>{r["p95"]:.1f}'
                 f'<span class="meter"><i style="width:{r["p95"]/mx*100:.0f}%"></i></span></td>'
                 f'<td>{r["max"]:.1f}</td><td>{r["srv"]:.1f}</td><td>{r["cpu"]:.1f}</td>'
                 f'<td>{r["scanned"]:,.0f}</td><td>{r["returned"]:,.0f}</td>'
                 f'<td><span class="badge {cls}">{r["flag"]}</span></td></tr>')
        bp = ""
        if len(r.get("by_param", {})) > 1:
            bp = ('<h4 style="margin:14px 0 4px">Latency by parameter values (ms)</h4>'
                  '<div class="tw"><table style="min-width:0"><tr><th>Parameters</th><th>Runs</th>'
                  '<th>p50</th><th>Max</th></tr>'
                  + "".join(f'<tr><td><code>{esc(k)}</code></td><td>{len(v)}</td>'
                            f'<td>{pct(v, 50):.1f}</td><td>{max(v):.1f}</td></tr>'
                            for k, v in r["by_param"].items()) + "</table></div>")
        fh = "".join(f'<li class="f {sv}"><b>{esc(t)}</b>'
                     + (f'<div class="desc">Suggestion: {esc(g)}</div>' if g else "") + "</li>"
                     for sv, t, g in r["findings"])
        cards += f"""<div class="card q" id="{r['id']}"><h3>{esc(r['name'])}
<span class="badge {cls}">{r['flag']}</span></h3><pre>{esc(r['sql'])}</pre>
{bars(r['times'], r['p50'], r.get('labels'))}<small class="desc">Client latency per run (ms); dashed line = p50</small>
<div class="grid"><div><small>p50 (ms)</small><b>{r['p50']:.1f}</b></div>
<div><small>p95 (ms)</small><b>{r['p95']:.1f}</b></div>
<div><small>Server elapsed</small><b>{r['srv']:.1f}</b></div>
<div><small>CPU (ms)</small><b>{r['cpu']:.1f}</b></div>
<div><small>Rows scanned</small><b>{r['scanned']:,.0f}</b></div>
<div><small>Rows returned</small><b>{r['returned']:,.0f}</b></div>
<div><small>Scan ratio</small><b>{r['ratio']:.1f}x</b></div></div>
{bp}<h4 style="margin:14px 0 4px">Findings</h4><ul class="finds">{fh}</ul>
<details><summary>Explain plan</summary>{r['plan']}</details></div>"""
    kpi = lambda t, v: f'<div class="card kpi"><small>{t}</small><b>{v}</b></div>'
    fail_html = ""
    if failed:
        fail_html = ('<h2>Failed or skipped queries</h2><div class="tw"><table><tr><th>Query</th>'
                     '<th style="text-align:left">Reason</th></tr>'
                     + "".join(f'<tr><td>{esc(n)}</td><td class="red" style="text-align:left;'
                                f'white-space:normal">{esc(m)}</td></tr>' for n, m in failed)
                     + '</table></div>')
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Spanner SQL Performance</title><style>{CSS}</style></head><body>
<header><h1>Spanner SQL Performance Report</h1>
<p>{esc(a.instance)} / {esc(a.database)} &middot; {datetime.datetime.now():%Y-%m-%d %H:%M}
&middot; defaults: {a.runs} timed + {a.plan_runs} profiled runs per query</p></header><main>
<div class="cards">{kpi('Queries tested', len(results))}
{kpi('Needs attention', flagged)}
{kpi('Slowest p95', f"{worst['p95']:.0f} ms")}
{kpi('Slowest query', esc(worst['name']))}
{kpi('Failed or skipped', len(failed)) if failed else ''}</div>
<h2>Summary (ms)</h2><div class="tw"><table><tr><th>Query</th><th>p50</th><th>p95</th>
<th>Max</th><th>Server elapsed</th><th>CPU</th><th>Scanned</th><th>Returned</th><th>Status</th></tr>
{rows}</table></div>{fail_html}<h2>Query details</h2>{cards}
{GLOSSARY}<footer>Slow threshold: {a.slow_ms} ms p95. Server/CPU/row figures come from PROFILE runs.</footer></main></body></html>"""


FILE_SETTINGS = {}  # project/instance/database/runs... found inside the queries file

DIRECTIVE = re.compile(
    r"^\s*--\s*(name|params?|types|runs|plan_runs|mode|enabled|project|instance|database|group)\s*:\s*(.*)$", re.I)


def parse_text(txt):
    """Plain-text format. See README. Each query: optional '-- name:' / '-- params:' lines,
    then SQL ending with ';' (or the next '-- name:' line)."""
    qs, cur, group = [], None, ""

    def new(name=None):
        nonlocal cur
        cur = {"name": name or f"query_{len(qs) + 1}", "sql_lines": [], "param_sets": [], "group": group}

    def flush():
        nonlocal cur
        if cur and "".join(cur["sql_lines"]).strip():
            cur["sql"] = "\n".join(cur.pop("sql_lines")).strip().rstrip(";").strip()
            if not cur["param_sets"]:
                cur.pop("param_sets")
            qs.append(cur)
        cur = None

    for line in txt.splitlines():
        m = DIRECTIVE.match(line)
        if m:
            k, v = m.group(1).lower(), m.group(2).strip()
            if k == "group":  # section heading for the queries that follow
                flush()
                group = v
                continue
            if k in ("project", "instance", "database"):  # connection settings, not per query
                FILE_SETTINGS[k] = v
                continue
            if k == "name":
                flush(); new(v); continue
            if cur is None:
                new()
            if k in ("param", "params"):
                val = json.loads(v)
                cur["param_sets"] += val if isinstance(val, list) else [val]
            elif k == "types": cur["types"] = json.loads(v)
            elif k in ("runs", "plan_runs"): cur[k] = int(v)
            elif k == "mode": cur["param_mode"] = v.lower()
            elif k == "enabled": cur["enabled"] = v.lower() not in ("false", "no", "0")
            continue
        st = line.strip()
        if st.startswith(("--", "#")) or (not st and cur is None):
            continue
        if cur is None:
            new()
        cur["sql_lines"].append(line)
        if st.endswith(";"):
            flush()
    flush()
    return qs


def load_queries(path):
    """.json (list, or {"queries": [...]}) or any other extension as plain text."""
    raw = open(path, encoding="utf-8").read()
    if path.lower().endswith(".json"):
        data = json.loads(raw)
        qs = data["queries"] if isinstance(data, dict) else data
        if isinstance(data, dict):
            FILE_SETTINGS.update({k: v for k, v in data.items() if k != "queries"})
    else:
        qs = parse_text(raw)
    for i, q in enumerate(qs):
        q.setdefault("name", f"query_{i + 1}")
        if "sql" not in q:
            raise SystemExit(f"Query '{q['name']}' has no sql")
        if "params" in q and not q.get("param_sets"):
            q["param_sets"] = [q.pop("params")]
    return qs


def main():
    p = argparse.ArgumentParser()
    env = os.environ.get
    p.add_argument("--project", default=env("SPANNER_PROJECT"))
    p.add_argument("--instance", default=env("SPANNER_INSTANCE"))
    p.add_argument("--database", default=env("SPANNER_DATABASE"))
    p.add_argument("--queries", required=True, help="queries file (.txt/.sql text or .json)")
    p.add_argument("--check", action="store_true", help="only parse the queries file and print it")
    p.add_argument("--runs", type=int, help="timed runs per query (default 10)")
    p.add_argument("--plan-runs", type=int, help="profiled runs per query (default 2)")
    p.add_argument("--slow-ms", type=float, help="Slow threshold in ms (default 100)")
    p.add_argument("--out", default="spanner_perf_report.html")
    a = p.parse_args()

    queries = load_queries(a.queries)
    # flags / environment variables win; the queries file fills any gaps
    for k in ("project", "instance", "database"):
        setattr(a, k, getattr(a, k) or FILE_SETTINGS.get(k))
    a.runs = a.runs or FILE_SETTINGS.get("runs", 10)
    a.plan_runs = a.plan_runs or FILE_SETTINGS.get("plan_runs", 2)
    a.slow_ms = a.slow_ms or FILE_SETTINGS.get("slow_ms", 100)
    if a.check:
        for q in queries:
            n = len(q.get("param_sets", [])) or 1
            print(f"- {q['name']}: {n} param set(s), runs={q.get('runs', a.runs)}, "
                  f"enabled={q.get('enabled', True)}\n    {' '.join(q['sql'].split())[:110]}")
        print(f"{len(queries)} queries OK")
        return
    if not (a.project and a.instance and a.database):
        p.error("--project, --instance and --database are required (or set SPANNER_PROJECT / "
                "SPANNER_INSTANCE / SPANNER_DATABASE)")
    if spanner is None:
        raise SystemExit("Missing library: pip install google-cloud-spanner")
    db = spanner.Client(project=a.project).instance(a.instance).database(a.database)
    results, failed = [], []
    for i, q in enumerate(queries):
        print(f"[{i+1}] {q['name']}")
        if q.get("enabled") is False:
            print("    skipped (enabled=false)")
            continue
        sets = q.get("param_sets") or [q.get("params") or {}]
        if any("FILL_ME" in map(str, st.values()) for st in sets):
            print("    SKIPPED: replace FILL_ME with real values in the queries file")
            failed.append((q["name"], "Skipped: replace FILL_ME with real parameter values"))
            continue
        rnd = q.get("param_mode") == "random"
        try:
            execute(db, q, Mode.NORMAL, sets[0])  # warm-up
            times, labels = [], []
            for k in range(q.get("runs", a.runs)):
                ps = random.choice(sets) if rnd else sets[k % len(sets)]
                times.append(execute(db, q, Mode.NORMAL, ps)[0])
                labels.append(json.dumps(ps)[:80])
            prof = [execute(db, q, Mode.PROFILE, sets[j % len(sets)])[2]
                    for j in range(q.get("plan_runs", a.plan_runs))]
        except Exception as e:
            print(f"    FAILED: {e}")
            failed.append((q["name"], str(e)))
            continue
        qs = [dict(s.query_stats) for s in prof]
        avg = lambda k: statistics.mean(num(s.get(k)) for s in qs)
        plan, full, facts = plan_html(prof[-1])
        scanned, returned = num(qs[-1].get("rows_scanned")), num(qs[-1].get("rows_returned"))
        ratio = scanned / max(returned, 1)
        by_param = {}
        for t_, l_ in zip(times, labels):
            by_param.setdefault(l_, []).append(t_)
        r = dict(id=f"q{i}", name=q["name"], group=q.get("group", ""), sql=q["sql"], times=times,
                 p50=pct(times, 50), p95=pct(times, 95), max=max(times),
                 srv=avg("elapsed_time"), cpu=avg("cpu_time"),
                 scanned=scanned, returned=returned, ratio=ratio, plan=plan,
                 labels=labels, by_param=by_param)
        r["flag"] = ("Full scan" if full else "Ratio >100x" if ratio > 100
                     else "Slow" if r["p95"] > a.slow_ms else "OK")
        r["findings"] = findings(facts, r, a.slow_ms)
        results.append(r)

    if not results and not failed:
        raise SystemExit("No queries found.")
    open(a.out, "w", encoding="utf-8").write(build(results, a, failed))
    print(f"Report written to {a.out}")


if __name__ == "__main__":
    main()
