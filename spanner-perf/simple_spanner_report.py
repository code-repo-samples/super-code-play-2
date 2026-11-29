"""Simple: read queries from a config file, time them, capture the plan, write an HTML file.
Full table scans are shown in red.

Setup:  pip install google-cloud-spanner
        gcloud auth application-default login
Run:    python simple_spanner_report.py simple_config.json
"""
import datetime
import html
import json
import sys
import time
from google.cloud import spanner
from google.cloud.spanner_v1 import ExecuteSqlRequest
from google.cloud.spanner_v1.types import PlanNode

config = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "simple_config.json"))
db = spanner.Client(project=config["project"]).instance(config["instance"]).database(config["database"])
Mode = ExecuteSqlRequest.QueryMode


def run(sql, params, mode):
    """Run the query once; rows must be read before the stats are filled in."""
    with db.snapshot() as snap:
        result = snap.execute_sql(sql, params=params, query_mode=mode)
        list(result)
        return result


def plan_html(nodes, i=0, depth=0):
    """Whole query plan as an indented tree (HTML). Full scans red, expression nodes grey."""
    n = PlanNode.to_dict(nodes[i])
    meta = n.get("metadata") or {}
    stats = n.get("execution_stats") or {}

    # details: scan type/target, join type, rows and time for this step
    extra = " ".join(f"{k}={meta[k]}" for k in ("scan_type", "scan_target", "join_type") if k in meta)
    for k in ("rows", "latency"):
        if isinstance(stats.get(k), dict):
            extra += f" {k}={stats[k].get('total')} {stats[k].get('unit', '')}"
    desc = (n.get("short_representation") or {}).get("description", "")

    line = "  " * depth + f"{n['display_name']} {desc}"
    if extra.strip():
        line += f" [{extra.strip()}]"

    full_scan = str(meta.get("full_scan", meta.get("Full scan", ""))).lower() == "true"
    if full_scan:
        line += "   <-- FULL TABLE SCAN"
        css = "red"
    elif n.get("kind") in ("SCALAR", 2):  # small expression nodes (functions, constants)
        css = "dim"
    else:
        css = ""

    text = f'<span class="{css}">{html.escape(line)}</span>\n'
    for child in n.get("child_links", []):
        text += plan_html(nodes, child["child_index"], depth + 1)
    return text


rows, details = "", ""
for q in config["queries"]:
    name, sql = q["name"], q["sql"]
    sets = q.get("param_sets") or [q.get("params")]  # list of parameter values (or just one)
    print("Running", name)
    try:
        times, by_value = [], {}
        for k in range(q.get("runs", config.get("runs", 5))):
            values = sets[k % len(sets)]  # cycles through the sets in order
            start = time.perf_counter()
            run(sql, values, Mode.NORMAL)
            ms = (time.perf_counter() - start) * 1000
            times.append(ms)
            by_value.setdefault(json.dumps(values), []).append(ms)

        stats = run(sql, sets[0], Mode.PROFILE).stats  # plan is taken with the first set
        info = dict(stats.query_stats)
        plan = plan_html(stats.query_plan.plan_nodes)
        scan_cell = '<td class="red">YES</td>' if 'class="red"' in plan else "<td>no</td>"
        rows += (f"<tr><td>{html.escape(name)}</td><td>{min(times):.1f}</td>"
                 f"<td>{sum(times) / len(times):.1f}</td><td>{max(times):.1f}</td>"
                 f"<td>{info.get('elapsed_time')}</td><td>{info.get('cpu_time')}</td>"
                 f"<td>{info.get('rows_scanned')}</td><td>{info.get('rows_returned')}</td>"
                 f"{scan_cell}</tr>")
        per_value = ""
        if len(by_value) > 1:
            lines = [f"{v}: avg {sum(t) / len(t):.1f} ms over {len(t)} runs" for v, t in by_value.items()]
            per_value = '<p class="note">Average time by parameter values</p><pre>' + html.escape("\n".join(lines)) + "</pre>"
        details += (f'<div class="card"><h3>{html.escape(name)}</h3>'
                    f"<pre>{html.escape(sql)}</pre>{per_value}<pre>{plan}</pre></div>")
    except Exception as e:
        rows += f"<tr><td>{html.escape(name)}</td><td colspan=8>ERROR: {html.escape(str(e))}</td></tr>"

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Spanner Query Report</title>
<style>
:root{--bg:#f4f6fb;--card:#fff;--tx:#1b2333;--mut:#6b7488;--bd:#e3e8f2;--head:#eef1f8;--code:#f7f8fc;--red:#dc2626}
@media(prefers-color-scheme:dark){:root{--bg:#0f1420;--card:#171e2e;--tx:#e8ecf5;--mut:#94a0b8;
--bd:#263048;--head:#1d2638;--code:#121827;--red:#f87171}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tx);font:14px/1.5 -apple-system,"Segoe UI",Roboto,sans-serif}
header{background:linear-gradient(135deg,#4f46e5,#7c3aed);color:#fff;padding:28px 36px}
header h1{margin:0;font-size:22px}header p{margin:4px 0 0;opacity:.85}
main{max-width:1150px;margin:0 auto;padding:24px 20px 50px}
h2{font-size:16px;margin:28px 0 10px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:12px;padding:16px 20px;margin-bottom:16px}
.card h3{margin:0 0 8px;font-size:15px}
.tw{overflow-x:auto;background:var(--card);border:1px solid var(--bd);border-radius:12px}
table{border-collapse:collapse;width:100%;min-width:760px}
th,td{padding:10px 14px;text-align:right;border-bottom:1px solid var(--bd);white-space:nowrap}
th{background:var(--head);color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
th:first-child,td:first-child{text-align:left;font-weight:600}
tr:last-child td{border-bottom:0}tr:hover td{background:var(--head)}
pre{background:var(--code);border:1px solid var(--bd);border-radius:8px;padding:12px 14px;
overflow-x:auto;margin:8px 0;font:12.5px/1.6 ui-monospace,Consolas,monospace}
.red{color:var(--red);font-weight:700}td.red{background:rgba(220,38,38,.1)}
.dim{color:var(--mut);opacity:.7}.note{color:var(--mut);font-size:13px}
footer{color:var(--mut);text-align:center;font-size:12px;margin-top:30px}
</style></head><body>
<header><h1>Spanner Query Report</h1><p>SUBTITLE_HERE</p></header><main>
<h2>Summary</h2>
<div class="tw"><table><tr><th>Query</th><th>Min ms</th><th>Avg ms</th><th>Max ms</th>
<th>Server elapsed</th><th>CPU</th><th>Rows scanned</th><th>Rows returned</th><th>Full scan</th></tr>
ROWS_HERE</table></div>
<h2>Query plans</h2>
<p class="note"><span class="red">Red</span> = full table scan. <span class="dim">Grey</span> = small expression
nodes. Each line: operator, description, [scan type/target, join type, rows, time for that step].</p>
DETAILS_HERE
<footer>Times are measured by this script (min/avg/max over the timed runs). Server elapsed, CPU and rows
come from one PROFILE run.</footer></main></body></html>"""

subtitle = f"{config['instance']} / {config['database']} &middot; {datetime.datetime.now():%Y-%m-%d %H:%M}"
page = PAGE.replace("SUBTITLE_HERE", subtitle).replace("ROWS_HERE", rows).replace("DETAILS_HERE", details)
open("report.html", "w", encoding="utf-8").write(page)
print("Report written to report.html")
