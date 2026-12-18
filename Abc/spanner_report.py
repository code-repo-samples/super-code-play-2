#!/usr/bin/env python3
"""python spanner_report.py queries.txt   (add --demo for a sample report, no database)
Needs: pip install google-cloud-spanner ; gcloud auth application-default login"""
import datetime, hashlib, html, json, re, statistics, sys, time
e = lambda v: html.escape(str(v))

def load_dashes(text):
    cfg, qs, cur, group = {}, [], {}, ""
    def flush():
        nonlocal cur
        sql = "\n".join(cur.get("lines", [])).strip().rstrip(";")
        if sql and str(cur.get("enabled", "")).lower() not in ("false", "no", "0"):
            qs.append({"name": cur.get("name") or f"query_{len(qs)+1}", "group": group, "sql": sql,
                       "types": cur.get("types", {}), "params": cur.get("params", []),
                       **{k: cur[k] for k in ("optimizer_version", "statistics_package") if k in cur}})
        cur = {}
    for line in text.splitlines():
        t = line.strip()
        if t.startswith("--"):
            k, _, v = t[2:].partition(":"); k, v = k.strip().lower(), v.strip()
            if k in ("name", "group"):
                flush()
                if k == "name": cur["name"] = v
                else: group = v
            elif k in ("project", "instance", "database", "runs"): cfg[k] = v
            elif k in ("param", "params"):
                val = json.loads(v); cur.setdefault("params", []).extend(val if isinstance(val, list) else [val])
            elif k == "types": cur["types"] = json.loads(v)
            elif k in ("enabled", "optimizer_version", "statistics_package"): cur[k] = v
        elif t and not t.startswith("#"):
            cur.setdefault("lines", []).append(line)
            if t.endswith(";"): flush()
    flush()
    return cfg, qs

def load(path):
    text = open(path, encoding="utf-8-sig").read()
    if any(l.strip().lower().startswith("-- name:") for l in text.splitlines()): return load_dashes(text)
    cfg, qs, q, in_sql, grp = {}, [], None, False, ""
    for line in open(path, encoding="utf-8-sig"):
        s = line.strip()
        if in_sql and line[:1] in (" ", "\t"):
            q["sql"] += line.strip() + "\n"; continue
        in_sql = False
        if not s or s.startswith("#"): continue
        if s.startswith("["):
            q = {"name": s.strip("[]"), "group": grp, "sql": "", "types": {}, "params": []}; qs.append(q); continue
        k, _, v = s.partition(":"); v = v.strip()
        if k == "group": grp = v; continue  # applies to the sections that follow
        if q is None: cfg[k] = v
        elif k == "sql": in_sql, q["sql"] = True, v + "\n" if v else ""
        elif k in ("optimizer_version", "statistics_package"): q[k] = v
        elif k == "types": q["types"] = json.loads(v)
        elif k == "params": q["params"].append(json.loads(v))
        else: sys.exit(f"Unknown line in [{q['name']}]: {s}")
    return cfg, qs

def capture(cfg, qs):
    from google.cloud import spanner
    from google.cloud.spanner_v1 import ExecuteSqlRequest, param_types as T
    from google.cloud.spanner_v1.types import PlanNode
    Mode = ExecuteSqlRequest.QueryMode
    db = spanner.Client(project=cfg["project"]).instance(cfg["instance"]).database(cfg["database"])
    def first(sql):
        with db.snapshot() as snap:
            rows = list(snap.execute_sql(sql))
        return str(rows[0][0]) if rows else ""
    latest = {"optimizer_version": first("SELECT MAX(VERSION) FROM SPANNER_SYS.SUPPORTED_OPTIMIZER_VERSIONS"),
              "optimizer_statistics_package": first("SELECT PACKAGE_NAME FROM INFORMATION_SCHEMA.SPANNER_STATISTICS "
                  "WHERE PACKAGE_NAME LIKE 'auto_%' ORDER BY PACKAGE_NAME DESC LIMIT 1")}
    print("Latest:", latest)
    out = []
    for q in qs:
        if not q["sql"].lstrip().upper().startswith(("SELECT", "WITH", "@{")):
            print("Skipped (not a SELECT):", q["name"]); continue
        for p in q["params"] or [{}]:
            row = {"types": q["types"], "group": q.get("group", ""), "name": q["name"], "sql": q["sql"].strip().rstrip(";"), "params": p}
            out.append(row)
            # command line > query section > file settings > database default
            opts = {}
            for key, api in (("optimizer_version", "optimizer_version"), ("statistics_package", "optimizer_statistics_package")):
                flag = "--" + key.replace("_", "-") + "="
                v = next((a[len(flag):] for a in sys.argv if a.startswith(flag)), "") or q.get(key) or cfg.get(key) or "latest"
                if v == "latest": v = latest[api]
                if v and v != "default": opts[api] = v
            row["requested"] = opts.get("optimizer_version", "default"); row["requested_pkg"] = opts.get("optimizer_statistics_package", "default")
            try:
                if "FILL_ME" in json.dumps(p): raise ValueError("Replace FILL_ME with real values")
                vals, types = {}, {}
                for k, v in p.items():
                    t = q["types"].get(k)
                    if not t:
                        x = v[0] if isinstance(v, list) and v else v
                        t = "BOOL" if isinstance(x, bool) else "INT64" if isinstance(x, int) else "FLOAT64" if isinstance(x, float) else "STRING"
                        if isinstance(v, list): t = f"ARRAY<{t}>"
                    t = t.upper()
                    if t.startswith("ARRAY<"): types[k] = T.Array(getattr(T, t[6:-1]))
                    else: types[k] = getattr(T, t)
                    if t == "TIMESTAMP" and v: v = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
                    vals[k] = v
                def run(mode):
                    t0 = time.perf_counter()
                    with db.snapshot() as snap:
                        rs = snap.execute_sql(row["sql"], params=vals or None, param_types=types or None,
                                              query_mode=mode, query_options=opts or None)
                        list(rs)
                    return (time.perf_counter() - t0) * 1000, rs
                run(Mode.NORMAL)  # warm-up
                times = sorted(run(Mode.NORMAL)[0] for _ in range(int(cfg.get("runs") or 10)))
                st = run(Mode.PROFILE)[1].stats
                info = dict(st.query_stats)
                nodes = []
                for n in st.query_plan.plan_nodes:
                    d = PlanNode.to_dict(n)
                    nodes.append({"name": d.get("display_name"), "kind": int(d.get("kind") or 0), "meta": d.get("metadata") or {},
                        "desc": (d.get("short_representation") or {}).get("description", ""),
                        "stats": d.get("execution_stats") or {},
                        "kids": [c.get("child_index", 0) for c in d.get("child_links", [])]})
                row.update(p50=statistics.median(times), p95=times[int(.95 * (len(times) - 1))], mx=times[-1], times=times,
                           info=info, nodes=nodes)
            except Exception as ex:
                row["error"] = str(ex)
            print(q["name"], p, row.get("error", "ok"))
    return out

def demo():
    def flat(t, out):
        name, meta, lat, kids = t
        i = len(out); out.append(None)
        ks = [flat(k, out) for k in kids]
        out[i] = {"name": name, "kind": 1, "meta": meta, "desc": "", "kids": ks,
                  "stats": {"rows": {"total": "1"}, "latency": {"total": str(lat), "unit": "msecs"}}}
        return i
    def N(name, lat, kids=(), **meta): return (name, meta, lat, list(kids))
    def scan(kind, target, lat, **m): return N("Scan", lat, scan_type=kind, scan_target=target, **m)
    complex_plan = N("Distributed outer apply", .5, [
        N("Compute struct", .1, [N("Distributed outer apply", 13.1, [
            N("Compute struct", .1, [N("Distributed cross apply", 4.2, [
                N("Filter scan", .4, [scan("IndexScan", "IDX_Batch_program_release", 1.2)]),
                N("Cross apply", .3, [scan("BatchScan", "$v2", .2), N("Filter scan", .4, [scan("TableScan", "Batch", 2.4)])])])]),
            N("Distributed cross apply", 6.9, [
                N("Cross apply", .3, [scan("BatchScan", "$v3", .2), N("Filter scan", .4, [scan("IndexScan", "UserByKoId", 1.1)])]),
                N("Cross apply", .3, [scan("BatchScan", "$v4", .2), N("Filter scan", .4, [scan("TableScan", "User", 1.6)])])])])]),
        N("Cross apply", .4, [scan("BatchScan", "$v5", .2), N("Filter scan", .4, [scan("TableScan", "Organization", 1.3)])])])
    simple = N("Distributed union", 1.1, [N("Serialize result", .2, [N("Filter scan", .3, [scan("TableScan", "Program", .5)])])])
    bad = N("Distributed union", 21.0, [N("Filter scan", 20.1, [scan("TableScan", "Audit", 19.8, **{"Full scan": "true"})])])
    def row(grp, name, plan, p50, scanned, returned, times, params, sql, ver="9"):
        nodes = []; flat(plan, nodes)
        return {"group": grp, "name": name, "sql": sql, "params": params, "p50": p50, "p95": max(times) * .97, "mx": max(times),
                "times": times, "requested": "latest", "requested_pkg": "latest", "nodes": nodes,
                "info": {"elapsed_time": f"{p50 * .6:.2f} msecs", "cpu_time": f"{p50 * .45:.2f} msecs", "query_plan_creation_time": "8.3 msecs",
                         "server_queue_delay": "<1 msecs", "rows_returned": returned, "rows_scanned": scanned, "remote_server_calls": "2/2",
                         "optimizer_version": ver, "optimizer_statistics_package": "auto_20261216_18_13_04UTC"}}
    return [row("Sample - application reads", "program_by_id", simple, 6.1, "1", "1", [6, 5.8, 6.4, 6.1, 6, 5.9, 6.3, 6.2, 6, 6.1],
                {"programId": "00336ae5-7b18-5490-9ad2-3911b5d4b690"}, "SELECT * FROM Program WHERE programId = @programId"),
            row("Sample - application reads", "batch_list_with_joins", complex_plan, 31.8, "5", "1", [30, 33, 31, 35, 31.5, 29.8, 32, 31.9, 34, 30.5],
                {"programId": "11778bc8-4cb4-4e2f-b710-7fab17c28348", "releaseId": "2026-Q4"}, "SELECT b.batchId, b.name, u.email AS createdByEmail, o.name AS recipientOrgName\nFROM Batch b\nJOIN User u ON u.koId = b.createdBy\nJOIN Organization o ON o.organizationId = b.organizationId\nWHERE b.programId = @programId AND b.releaseId = @releaseId"),
            row("Sample - audit queries", "audit_by_code_type", bad, 146, "332", "0", [140, 150, 146, 152, 144, 147, 149, 143, 146, 151],
                {"programId": "program-A", "codeType": "STATIC"}, "SELECT auditId FROM Audit WHERE codeType = @codeType", ver="8")]

def lit(v, t=""):
    if v is None: return "NULL"
    if isinstance(v, bool): return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)): return str(v)
    if isinstance(v, list): return "[" + ", ".join(lit(x) for x in v) + "]"
    q = "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"
    return f"TIMESTAMP {q}" if t.upper() == "TIMESTAMP" else q

def inline(sql, params, types):
    return re.sub(r"@(\w+)", lambda m: lit(params[m.group(1)], types.get(m.group(1), "")) if m.group(1) in params else m.group(0), sql)

def shape(r):
    s = json.dumps([[n["name"], n["meta"].get("scan_target"), n["meta"].get("scan_type"), n["kids"]] for n in r["nodes"]])
    return hashlib.sha1(s.encode()).hexdigest()[:6]

def ms(v):
    if isinstance(v, dict): v = f"{v.get('total', 0)} {v.get('unit', '')}"
    p = str(v or "0").split()
    x = float(p[0])
    u = p[1] if len(p) > 1 else ""
    return x / 1000 if u.startswith("usec") else x * 1000 if u.startswith("sec") else x

def kids(nodes, i):
    for k in nodes[i]["kids"]:
        if k < len(nodes) and k != i:
            if nodes[k].get("kind", 1) == 1: yield k
            else: yield from kids(nodes, k)

def tree(nodes, i=0):
    n = nodes[i]; m = n["meta"]; st = n["stats"]
    title = n["name"]
    if title == "Scan" and m.get("scan_type"): title = m["scan_type"].replace("Scan", " scan")
    full = str(m.get("Full scan")).lower() == "true"
    card = f"<b>{'&#9888; ' if full else ''}{e(title)}</b>"
    if m.get("scan_target"):
        tgt = e(m["scan_target"])
        card += f"<small>on <strong class='idx'>{tgt}</strong></small>" if m.get("scan_type") == "IndexScan" else f"<small>on {tgt}</small>"
    if full: card += "<small class='bad'>Full scan</small>"
    if st.get("rows"): card += f"<small>Rows returned: {e(st['rows'].get('total', '-'))}</small>"
    if st.get("latency"): card += f"<small>Latency: {ms(st['latency']):.2f} ms</small>"
    sub = "".join(f"<li>{tree(nodes, k)}</li>" for k in kids(nodes, i))
    cls = "full" if full else "scan" if "scan" in title.lower() else ""
    return f"<div class='node {cls}'>{card}</div>" + (f"<ul>{sub}</ul>" if sub else "")

def stat(info, *words):
    return next((v for k, v in info.items() if all(w in k for w in words)), "-")

def bars(times, p50):
    mx = max(times) * 1.15 or 1
    w = 300 / len(times)
    r = "".join(f"<rect x='{i * w + 1:.1f}' y='{60 - 60 * v / mx:.1f}' width='{w - 2:.1f}' height='{60 * v / mx:.1f}' fill='#4a5bd6'><title>run {i + 1}: {v:.1f} ms</title></rect>" for i, v in enumerate(times))
    y = 60 - 60 * p50 / mx
    return f"<svg viewBox='0 0 300 62' width='100%' height='70' preserveAspectRatio='none'>{r}<line x1='0' x2='300' y1='{y:.1f}' y2='{y:.1f}' stroke='#e05252' stroke-dasharray='4 3'/></svg>"

def findings(r, full, ratio):
    out, info = [], r["info"]
    srv = ms(info.get("elapsed_time"))
    if full: out.append(("bad", "Full table scan in the plan.", "Consider an index on the columns used to filter or join this table."))
    if ratio > 100: out.append(("bad", f"{ratio:.0f}x more rows scanned than returned.", "A more selective index or tighter key range usually reduces this."))
    if r["p95"] > 100: out.append(("warn", f"p95 {r['p95']:.0f} ms exceeds the 100 ms threshold.", ""))
    if srv and r["p50"] - srv > max(20, srv): out.append(("info", f"Client p50 is {r['p50'] - srv:.0f} ms above server elapsed time.", "Run from the same region as the instance to reduce network overhead."))
    if str(info.get("rows_returned")) == "0": out.append(("warn", "No rows returned.", "The parameter values may not match real data, so the plan may not be representative."))
    if r["p95"] > 5 and r["p95"] > 2 * r["p50"]: out.append(("warn", "Latency varies a lot between runs.", "Repeat with more runs to rule out cold caches."))
    return out or [("ok", "No issues found by the built-in rules.", "")]

LEGEND = """<div class='legend'><b>How to read this plan</b><ul>
<li><i class='sw' style='background:#e052a0'></i> <b>Pink block edge and lines:</b> an operator that processes or passes on rows, such as a union, join, apply or filter. Lines join an operator to its inputs.</li>
<li><i class='sw' style='background:#3aa0a8'></i> <b>Teal block edge:</b> a scan that reads a table or an index. A <strong>bold name</strong> after "on" means an index was picked for that scan.</li>
<li><i class='sw' style='background:#d6452d'></i> <b>Red block edge:</b> a full table scan that reads every row. It is usually the first thing to fix with an index.</li>
<li>The plan is read from the bottom up: scans run first and results flow up to the top block. Rows and latency show on each block when Spanner reports them.</li>
<li>These colors are this report's own. They don't match Spanner Studio's colors, which show machine groups.</li></ul></div>"""

def render(rows, sample):
    order = list(dict.fromkeys(r.get("group", "") for r in rows))
    rows = sorted(rows, key=lambda r: order.index(r.get("group", "")))
    cards = ""; table = ""; group = None; flagged = failed = 0; counts = {}
    for i, r in enumerate(rows, 1):
        if r.get("group", "") != group:
            group = r.get("group", "")
            if group: table += f"<tr class='grp'><th colspan='12'>{e(group)}</tr>"
        if "error" in r:
            failed += 1; counts["Failed"] = counts.get("Failed", 0) + 1
            table += f"<tr data-s='Failed' data-n='{e((r.get("group", "") + " " + r["name"]).lower())}'><td>{e(r['name'])}<td colspan='10' class='err'>{e(r['error'][:300])}<td class='bad'>Failed</tr>"; continue
        info = r["info"]
        full = any(str(n["meta"].get("Full scan")).lower() == "true" for n in r["nodes"])
        empty = str(info.get("rows_returned")) == "0"
        flag, cls = (("Full scan", "bad") if full else ("Slow", "warn") if r["p95"] > 100
                     else ("No rows", "warn") if empty else ("OK", "good"))
        flagged += cls != "good"; counts[flag] = counts.get(flag, 0) + 1
        nm = e((r.get("group", "") + " " + r["name"]).lower())
        badge = f"<span class='badge {cls}'>{flag}</span>"
        server, cpu = ms(info.get("elapsed_time")), ms(info.get("cpu_time"))
        scanned, returned = e(info.get("rows_scanned", "-")), e(info.get("rows_returned", "-"))
        try: ratio = float(scanned) / max(float(returned), 1)
        except ValueError: ratio = 0
        ver, pkg = e(stat(info, "optimizer", "version")), e(stat(info, "statistics"))
        table += (f"<tr data-s='{flag}' data-n='{nm}'><td><a href='#q{i}'>{e(r['name'])}</a><td>{r['p50']:.1f}<td>{r['p95']:.1f}<td>{r['mx']:.1f}"
                  f"<td>{server:.1f}<td>{cpu:.1f}<td>{scanned}<td>{returned}<td>{ver}<td class='pkg'>{pkg}<td>{badge}</tr>")
        tiles = "".join(f"<div><small>{k}</small><b>{v}</b></div>" for k, v in (
            ("p50 ms", f"{r['p50']:.1f}"), ("p95 ms", f"{r['p95']:.1f}"), ("Max ms", f"{r['mx']:.1f}"), ("Server elapsed ms", f"{server:.1f}"),
            ("CPU ms", f"{cpu:.1f}"), ("Rows scanned", scanned), ("Rows returned", returned), ("Scan ratio", f"{ratio:.1f}x"),
            ("Optimizer version used", ver), ("Statistics package used", f"<span class='pkg'>{pkg}</span>")))
        req = f"Requested: optimizer version <b>{e(r.get('requested', 'default'))}</b>, statistics package <b>{e(r.get('requested_pkg', 'default'))}</b>. Used values come from Spanner's query stats."
        summ = "".join(f"<dt>{a}<dd>{e(info.get(k, '-'))}" for a, k in (
            ("Total elapsed time", "elapsed_time"), ("CPU time", "cpu_time"), ("Plan creation time", "query_plan_creation_time"),
            ("Server queue delay", "server_queue_delay"), ("Rows returned", "rows_returned"), ("Rows scanned", "rows_scanned"),
            ("Remote calls", "remote_server_calls")))
        lat = [(ms(n["stats"].get("latency")), n) for n in r["nodes"] if n["stats"].get("latency")]
        top = max(lat, key=lambda x: x[0]) if lat else None
        prom = f"<dt>Highest latency<dd>{top[0]:.2f} ms ({e(top[1]['name'])})" if top else ""
        fh = "".join(f"<li class='f {c}'><b>{e(t)}</b> {e(sg)}</li>" for c, t, sg in findings(r, full, ratio))
        cards += (f"<section id='q{i}' data-s='{flag}' data-n='{nm}'><h3>{e(r['name'])} {badge}</h3>{f"<small>Group: {e(r['group'])}</small>" if r.get("group") else ""}<pre>{e(r['sql'])}</pre>"
                  f"<div class='bars'>{bars(r['times'], r['p50'])}<small>Client latency per run (ms); dashed line = p50</small></div>"
                  f"<div class='tiles'>{tiles}</div><p><small>{req}</small></p><h4>Findings</h4><ul class='finds'>{fh}</ul>"
                  f"<details><summary>Explain plan (ID {shape(r)})</summary><div class='split'><div class='graph'>{tree(r['nodes'])}</div>"
                  f"<aside><b>Query summary</b><dl>{summ}<dt>Optimizer version<dd>{ver}<dt>Statistics package<dd class='pkg'>{pkg}</dl><b>Prominent operators</b><dl>{prom}</dl></aside></div></details>"
                  f"<details><summary>Exact parameters used (profile)</summary><pre>{e(json.dumps(r['params'], indent=2))}</pre>"
                  f"<p><b>Same query with these values as literals</b> <button onclick=\"cp('lit{i}',this)\">Copy</button></p>"
                  f"<pre id='lit{i}'>{e(inline(r['sql'], r['params'], r.get('types', {})))};</pre>"
                  f"<p><small>Paste into Studio to validate the result. Literal values can get a different plan from @parameters, so compare plans with care.</small></p></details></section>")
    ok = [r for r in rows if "error" not in r]
    kpis = "".join(f"<div><small>{k}</small><b>{v}</b></div>" for k, v in (
        ("Runs tested", len(rows)), ("Needs attention", flagged), ("Failed", failed),
        ("Slowest p95", f"{max(r['p95'] for r in ok):.0f} ms" if ok else "-")))
    chips = "".join(f"<button onclick=\"fl('{k}',this)\">{k} ({v})</button>" for k, v in
                    sorted(counts.items(), key=lambda x: ["Slow", "Full scan", "No rows", "Failed", "OK"].index(x[0])))
    filt = f"<div class='chips'><button class='on' onclick=\"fl('All',this)\">All ({len(rows)})</button>{chips}<input type='search' placeholder='Search query name' oninput='sq(this.value)'></div>"
    note = "<p class='warn'>Sample report. All numbers and index names are made up.</p>" if sample else ""
    when = datetime.datetime.now().strftime("%d %b %Y, %H:%M")
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Spanner query performance report</title>
<meta name="claude:search" content="A Spanner SQL performance report with a summary table, optimizer and statistics details, findings and block diagrams of explain plans.">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><style>
:root{{--bg:#f4f6fb;--fg:#17212f;--line:#d8dfea;--box:#fff;--head:#3b45b5;--link:#0b5cad;--good:#17693a;--warn:#8a4b00;--bad:#a61b1b;--info:#1d4f9c;box-sizing:border-box;padding:env(safe-area-inset-top,0) 0 env(safe-area-inset-bottom,0)}}
@media(prefers-color-scheme:dark){{:root:not([data-theme=light]){{--bg:#0f1620;--fg:#e4eaf2;--line:#2b3848;--box:#17212e;--head:#2c3380;--link:#82bbf5;--good:#73d39a;--warn:#ffbd6b;--bad:#ff9292;--info:#8ab8f5;color-scheme:dark}}}}
:root[data-theme=dark]{{--bg:#0f1620;--fg:#e4eaf2;--line:#2b3848;--box:#17212e;--head:#2c3380;--link:#82bbf5;--good:#73d39a;--warn:#ffbd6b;--bad:#ff9292;--info:#8ab8f5}}
body{{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 "Segoe UI",system-ui,sans-serif;overflow-wrap:anywhere}}
header{{background:var(--head);color:#fff;padding:20px 16px}}h1{{font-size:21px;margin:0}}main{{max-width:1150px;margin:auto;padding:16px}}a{{color:var(--link)}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px}}.tiles div{{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px 10px}}.tiles small,.node small{{display:block}}.tiles b{{font-size:17px}}
section{{background:var(--box);border:1px solid var(--line);border-radius:8px;padding:4px 14px 14px;margin-top:14px}}
.w,.graph{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;min-width:1000px;overflow-wrap:normal}}th,td{{border-bottom:1px solid var(--line);padding:7px 9px;text-align:left}}.grp th{{background:var(--bg)}}.err{{max-width:420px;overflow-wrap:anywhere}}.pkg{{font-size:12px;font-family:Consolas,monospace}}
.badge{{border:1px solid;border-radius:10px;padding:0 8px;font-size:12px;white-space:nowrap}}.good,.ok{{color:var(--good)}}.warn{{color:var(--warn)}}.bad{{color:var(--bad)}}.info{{color:var(--info)}}
pre{{background:var(--bg);padding:10px;white-space:pre-wrap}}summary{{cursor:pointer;font-weight:600;padding:8px 0}}.bars{{margin:10px 0}}.bars svg{{background:var(--bg);border-radius:4px}}
.finds{{list-style:none;padding:0}}.f{{border-left:4px solid currentColor;padding:4px 10px;margin:6px 0;background:var(--bg)}}.f b,.f{{color:inherit}}.f b{{color:var(--fg)}}
.split{{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-start}}aside{{flex:0 1 250px;border:1px solid var(--line);border-radius:8px;padding:12px}}dl{{display:grid;grid-template-columns:1fr 1fr;gap:4px}}dd{{margin:0}}
.graph{{flex:1 1 320px;text-align:center;background:var(--bg);padding:12px;max-height:700px}}.graph ul{{display:flex;justify-content:center;width:max-content;min-width:100%;margin:0;padding:20px 0 0;list-style:none;position:relative}}.graph li{{padding:0 6px;position:relative}}
.node{{display:inline-block;position:relative;text-align:left;width:150px;background:var(--box);border:1px solid var(--line);border-bottom:6px solid #e052a0;border-radius:8px;padding:6px 9px;font-size:12px}}.node.scan{{border-bottom-color:#3aa0a8}}.node.full{{border-bottom-color:#d6452d}}
.chips{{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}}.chips button{{border:1px solid var(--line);background:var(--box);color:var(--fg);border-radius:16px;padding:4px 12px;cursor:pointer}}.chips button.on{{background:var(--head);color:#fff;border-color:var(--head)}}.chips input{{flex:1 1 160px;padding:4px 10px;border:1px solid var(--line);border-radius:16px;background:var(--box);color:var(--fg)}}
.legend{{margin-top:12px;font-size:13px}}.legend ul{{padding-left:0;list-style:none}}.legend li{{margin:4px 0}}.sw{{display:inline-block;width:22px;height:6px;border-radius:2px;vertical-align:middle}}.idx{{font-weight:800}}
.graph ul::before,.graph li>.node::before{{content:"";position:absolute;left:50%;border-left:4px solid #e9a6cb}}.graph ul::before{{top:0;height:10px}}.graph li>.node::before{{top:-11px;height:10px}}
.graph li::after{{content:"";position:absolute;top:-11px;left:0;right:0;border-top:4px solid #e9a6cb}}.graph li:first-child::after{{left:50%}}.graph li:last-child::after{{right:50%}}
</style></head><body><header><h1>Spanner query performance report</h1><div>Generated {e(when)}</div></header><main>{note}<div class="tiles">{kpis}</div>
<h2>Summary (ms)</h2>{filt}<section class="w"><table><tr><th>Query<th>p50<th>p95<th>Max<th>Server<th>CPU<th>Scanned<th>Returned<th>Optimizer<th>Statistics package<th>Status</tr>{table}</table></section><section>{LEGEND}</section><h2>Query details</h2>{cards}</main><script>var F='All',Q='';
function apply(){{document.querySelectorAll('[data-s]').forEach(function(x){{x.hidden=!((F=='All'||x.dataset.s==F)&&x.dataset.n.indexOf(Q)>=0)}});
document.querySelectorAll('tr.grp').forEach(function(g){{var n=g.nextElementSibling,v=false;while(n&&!n.classList.contains('grp')){{if(!n.hidden)v=true;n=n.nextElementSibling}}g.hidden=!v}})}}
function fl(s,b){{F=s;document.querySelectorAll('.chips button').forEach(function(x){{x.classList.remove('on')}});b.classList.add('on');apply()}}
function sq(v){{Q=v.toLowerCase();apply()}}
function cp(id,b){{var el=document.getElementById(id),t=el.innerText,d=function(){{b.textContent='Copied'}};
var f=function(){{var r=document.createRange();r.selectNodeContents(el);var s=getSelection();s.removeAllRanges();s.addRange(r);try{{document.execCommand('copy');d()}}catch(x){{b.textContent='Select and copy'}}}};
try{{navigator.clipboard.writeText(t).then(d,f)}}catch(x){{f()}}}}</script></body></html>"""

if __name__ == "__main__":
    sample = "--demo" in sys.argv
    if sample: rows = demo()
    else:
        if len(sys.argv) < 2: sys.exit(__doc__)
        rows = capture(*load(sys.argv[1]))
        json.dump(rows, open("results.json", "w"), indent=2, default=str)
    name = "sample_report.html" if sample else "report.html"
    open(name, "w", encoding="utf-8").write(render(rows, sample))
    print("Wrote", name)
