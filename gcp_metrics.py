#!/usr/bin/env python3
"""GCP access check and metrics report for Cloud Run and Spanner (graphs, top 10 queries, query plans).

Read-only. Needs Python 3.9+ and the gcloud CLI; no pip packages (on Windows: pip install tzdata).

  python gcp_metrics.py --project P --region us-central1 --service a --service b \
      --spanner-instance I --database D [--env GAMMA] [--minutes 60 | --start ISO --end ISO] [--check-only]
"""
import argparse
import html
import json
import math
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # Python 3.8 or older
    sys.exit("Python 3.9 or newer is needed")

SPANNER = "https://spanner.googleapis.com/v1/"
MONITORING = "https://monitoring.googleapis.com/v3/"
COLORS = ["#0072B2", "#E69F00", "#009E73", "#D55E00", "#CC79A7", "#56B4E9", "#8c564b", "#332288"]


def parse_args():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--project", required=True)
    ap.add_argument("--region", required=True)
    ap.add_argument("--service", required=True, action="append", help="Cloud Run service (repeat for more)")
    ap.add_argument("--spanner-instance", required=True)
    ap.add_argument("--database", required=True)
    ap.add_argument("--env", help="label shown in the report, e.g. GAMMA")
    ap.add_argument("--minutes", type=float, default=60, help="look back this many minutes (default 60)")
    ap.add_argument("--start", help="exact window start, e.g. 2026-12-12T15:00:00Z")
    ap.add_argument("--end", help="exact window end")
    ap.add_argument("--tz", default="America/New_York", help="time zone for the graphs")
    ap.add_argument("--output", default="gcp-metrics.html")
    ap.add_argument("--check-only", action="store_true", help="only check access")
    args = ap.parse_args()
    for value in [args.project, args.region, args.spanner_instance, args.database, *args.service]:
        if not re.fullmatch(r"[A-Za-z0-9._:-]+", value):
            ap.error(f"invalid name: {value}")
    return args


def parse_time(text):
    text = re.sub(r"(\.\d{6})\d+", r"\1", text.replace("Z", "+00:00"))
    text = re.sub(r"\.(\d{1,5})(?=[+-]|$)", lambda m: "." + m[1].ljust(6, "0"), text)
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


class Google:
    """The few Google REST calls the script needs."""

    def __init__(self, project, instance, database):
        self.project, self.instance, self.database = project, instance, database
        self.token = None
        self.session = None

    def login(self):
        gcloud = shutil.which("gcloud")  # gcloud.cmd on Windows
        if not gcloud:
            raise RuntimeError("the gcloud command was not found")
        done = subprocess.run([gcloud, "auth", "print-access-token"], capture_output=True, text=True, timeout=60)
        if done.returncode:
            raise RuntimeError((done.stderr or "gcloud failed").strip().splitlines()[0])
        self.token = done.stdout.strip()
        if not self.token:
            raise RuntimeError("no token returned")

    def call(self, url, method="GET", payload=None):
        request = urllib.request.Request(url, method=method, data=None if payload is None else json.dumps(payload).encode())
        request.add_header("Authorization", "Bearer " + self.token)
        if payload is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            try:
                message = json.loads(error.read())["error"]["message"]
            except (ValueError, KeyError, TypeError):
                message = error.reason
            raise RuntimeError(f"HTTP {error.code}: {message}") from None

    def database_path(self):
        return f"projects/{self.project}/instances/{self.instance}/databases/{self.database}"

    def sql(self, text, mode="NORMAL"):
        """NORMAL runs the SELECT; PLAN returns the plan without running the statement."""
        if not self.session:
            self.session = self.call(f"{SPANNER}{self.database_path()}/sessions", "POST", {})["name"]
        return self.call(f"{SPANNER}{self.session}:executeSql", "POST", {"sql": text, "queryMode": mode})

    def close(self):
        if self.session:
            try:
                self.call(SPANNER + self.session, "DELETE")
            except Exception:  # the session expires by itself
                pass

    def series(self, start, end, metric_filter, aligner, reducer, group_by, seconds):
        query = {"filter": metric_filter, "interval.startTime": iso(start), "interval.endTime": iso(end),
                 "aggregation.alignmentPeriod": f"{seconds}s", "aggregation.perSeriesAligner": aligner}
        if reducer:
            query["aggregation.crossSeriesReducer"] = reducer
        if group_by:
            query["aggregation.groupByFields"] = group_by
        url = f"{MONITORING}projects/{self.project}/timeSeries?{urllib.parse.urlencode(query)}"
        found, page = [], None
        while True:
            body = self.call(url + ("&pageToken=" + urllib.parse.quote(page, safe="") if page else ""))
            found += body.get("timeSeries", [])
            page = body.get("nextPageToken")
            if not page:
                return found


def rows_of(result):
    names = [f["name"] for f in result.get("metadata", {}).get("rowType", {}).get("fields", [])]
    return [dict(zip(names, row)) for row in result.get("rows", [])]


# ---------- what to graph ----------
def build_sections(args):
    def run(service, metric):
        return (f'metric.type="run.googleapis.com/{metric}" AND resource.labels.service_name="{service}" '
                f'AND resource.labels.location="{args.region}"')

    def span(metric, database=False):
        extra = f' AND metric.labels.database="{args.database}"' if database else ""
        return f'metric.type="spanner.googleapis.com/{metric}" AND resource.labels.instance_id="{args.spanner_instance}"{extra}'

    # each line: (filter, aligner, reducer, group-by label, legend, multiplier)
    def pctl(metric_filter, p, mult=1):
        return (metric_filter, "ALIGN_DELTA", f"REDUCE_PERCENTILE_{p}", None, f"P{p}", mult)

    def one(metric_filter, aligner, group=None, legend="", mult=1):
        return [(metric_filter, aligner, "REDUCE_SUM", group, legend, mult)]

    def chart(title, lines, note=None):
        return {"title": title, "lines": lines, "note": note}

    sections = [{"title": "Cloud Run: " + s, "charts": [
        chart("Requests per second by response class", one(run(s, "request_count"), "ALIGN_RATE", "response_code_class")),
        chart("Request latency (ms)", [pctl(run(s, "request_latencies"), p) for p in (50, 95, 99)]),
        chart("Container instances by state", one(run(s, "container/instance_count"), "ALIGN_MAX", "state")),
        chart("Container CPU utilization (%)", [pctl(run(s, "container/cpu/utilizations"), p, 100) for p in (50, 95)]),
        chart("Container memory utilization (%)", [pctl(run(s, "container/memory/utilizations"), p, 100) for p in (50, 95)]),
        chart("Concurrent requests per instance", [pctl(run(s, "container/max_request_concurrencies"), p) for p in (95, 99)]),
        chart("Container startup latency (ms)", [pctl(run(s, "container/startup_latencies"), 95)]),
    ]} for s in args.service]
    sections.append({"title": f"Spanner: {args.spanner_instance} / {args.database}", "charts": [
        chart("Instance CPU utilization by priority (%), all databases",
              one(span("instance/cpu/utilization_by_priority"), "ALIGN_MEAN", "priority", mult=100),
              "Recommended high-priority maximum: 65% regional, 45% per region for dual or multi-region."),
        chart("API requests per second by method", one(span("api/request_count", True), "ALIGN_RATE", "method")),
        chart("API request latency (ms)", [pctl(span("api/request_latencies", True), p, 1000) for p in (50, 95, 99)]),
        chart("Lock wait time (seconds per minute)", one(span("lock_stat/total/lock_wait_time", True), "ALIGN_DELTA", legend="lock wait")),
        chart("Sessions", one(span("instance/session_count", True), "ALIGN_MAX", legend="sessions")),
        chart("Processing units", one(span("instance/processing_units"), "ALIGN_MAX", legend="processing units")),
        chart("Database storage (GB)", one(span("instance/storage/used_bytes", True), "ALIGN_MAX", legend="used", mult=1 / 1e9)),
    ]})
    return sections


def point_value(value):
    for key in ("doubleValue", "int64Value"):
        if value.get(key) is not None:
            return float(value[key])
    return float(value.get("distributionValue", {}).get("mean", "nan"))


def read_metrics(google, sections, start, end):
    for section in sections:
        for chart in section["charts"]:
            chart["data"] = []
            try:
                for metric_filter, aligner, reducer, group, legend, mult in chart["lines"]:
                    for item in google.series(start, end, metric_filter, aligner, reducer,
                                              group and "metric.labels." + group, 60):
                        points = sorted((parse_time(p["interval"]["endTime"]), point_value(p["value"]) * mult)
                                        for p in item.get("points", []))
                        points = [(t, v) for t, v in points if math.isfinite(v)]
                        if points:
                            name = item.get("metric", {}).get("labels", {}).get(group) if group else legend
                            chart["data"].append({"name": name or legend or "value", "points": points})
            except Exception as error:
                chart["error"] = str(error)
                print(f'  Could not read "{chart["title"]}" ({section["title"]}): {error}')


# ---------- top 10 queries by total CPU, with plans ----------
TOP_SQL = """SELECT TEXT_FINGERPRINT AS fingerprint, ANY_VALUE(TEXT) AS text, LOGICAL_OR(TEXT_TRUNCATED) AS truncated,
      SUM(EXECUTION_COUNT) AS runs, SUM(EXECUTION_COUNT * AVG_CPU_SECONDS) AS cpu,
      SUM(EXECUTION_COUNT * AVG_LATENCY_SECONDS) / NULLIF(SUM(EXECUTION_COUNT), 0) AS latency,
      SUM(EXECUTION_COUNT * AVG_ROWS) / NULLIF(SUM(EXECUTION_COUNT), 0) AS returned,
      SUM(EXECUTION_COUNT * AVG_ROWS_SCANNED) / NULLIF(SUM(EXECUTION_COUNT), 0) AS scanned
    FROM SPANNER_SYS.{table}
    WHERE INTERVAL_END > TIMESTAMP '{start}' AND INTERVAL_END <= TIMESTAMP '{until}'
      AND TEXT NOT LIKE '%SPANNER_SYS%'
    GROUP BY TEXT_FINGERPRINT ORDER BY cpu DESC LIMIT 10"""


def top_queries(google, start, end):
    # Spanner keeps 1-minute statistics for 6 hours, 10-minute for 4 days, hourly for 30 days
    age = time.time() - start.timestamp()
    if age < 5.5 * 3600:
        table, bucket = "QUERY_STATS_TOP_MINUTE", 60
    elif age < 3.9 * 86400:
        table, bucket = "QUERY_STATS_TOP_10MINUTE", 600
    else:
        table, bucket = "QUERY_STATS_TOP_HOUR", 3600
    top, problem = [], None
    try:
        top = rows_of(google.sql(TOP_SQL.format(table=table, start=iso(start), until=iso(end + timedelta(seconds=bucket)))))
    except Exception as error:
        problem = str(error)
        print(f"  Could not read query statistics: {error}")

    for q in top:
        if q.get("truncated"):
            q["note"] = "Spanner stored only part of this statement, so it cannot be planned here."
        elif not re.match(r"\s*(@\{[^}]*\}\s*)?\(*\s*(SELECT|WITH)\b", q["text"], re.I):
            q["note"] = ("Not planned: this statement changes data and the script stays read-only. "
                         "Use the Explanation tab in Spanner Studio.")
        else:
            try:
                stats = google.sql(q["text"], "PLAN").get("stats", {})
                plan = stats.get("queryPlan", {})
                q["plan"] = plan.get("planNodes")
                q["advice"] = [ddl for a in plan.get("queryAdvice", {}).get("indexAdvice", []) for ddl in a.get("ddl", [])]
                if not q["plan"]:
                    q["note"] = "Spanner returned no plan."
            except Exception as error:
                q["note"] = f"Plan not available: {error}"
    return table, top, problem


# ---------- HTML ----------
def esc(value):
    return html.escape(str(value), quote=True).replace("&#x27;", "&#39;")


def num(v):
    def trim(x, places):
        return f"{x:.{places}f}".rstrip("0").rstrip(".")
    return trim(v / 1000, 1) + "k" if v >= 1000 else trim(v, 2 if v < 10 else 1)


def fixed(value, places=2):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "N/A"
    if not math.isfinite(number):
        return "N/A"
    text = f"{number:,.{places}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def draw(chart, start, end, zone):
    def clock(t):
        return t.astimezone(zone).strftime("%H:%M")

    head = f'<div class="card"><h3>{esc(chart["title"])}</h3>' + (f'<p>{esc(chart["note"])}</p>' if chart["note"] else "")
    if chart.get("error"):
        return head + f'<p class="bad">{esc(chart["error"])}</p></div>'
    if not chart["data"]:
        return head + "<p>No data in this time window.</p></div>"
    width, height, left, right, top, bottom = 520, 220, 52, 10, 8, 24
    peak = max(v for s in chart["data"] for _, v in s["points"]) * 1.1 or 1
    span = (end - start).total_seconds()

    def x(t):
        return left + (t - start).total_seconds() / span * (width - left - right)

    def y(v):
        return top + (height - top - bottom) * (1 - v / peak)

    svg = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{esc(chart["title"])}">']
    for i in range(5):
        v = peak * i / 4
        svg.append(f'<line class="g" x1="{left}" x2="{width - right}" y1="{y(v):g}" y2="{y(v):g}"/>'
                   f'<text x="{left - 6}" y="{y(v) + 4:g}" text-anchor="end">{num(v)}</text>')
    for i in range(5):
        t = start + (end - start) * i / 4
        anchor = "start" if i == 0 else "end" if i == 4 else "middle"
        svg.append(f'<text x="{x(t):g}" y="{height - 6}" text-anchor="{anchor}">{clock(t)}</text>')
    legend = []
    for k, series in enumerate(chart["data"]):
        color = COLORS[k % len(COLORS)]
        points = " ".join(f"{x(t):.1f},{y(v):.1f}" for t, v in series["points"])
        svg.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{points}"/>')
        svg += [f'<circle cx="{x(t):.1f}" cy="{y(v):.1f}" r="2.5" fill="{color}">'
                f'<title>{clock(t)}  {esc(series["name"])}: {num(v)}</title></circle>' for t, v in series["points"]]
        legend.append(f'<span><i style="background:{color}"></i>{esc(series["name"])} '
                      f'(max {num(max(v for _, v in series["points"]))})</span>')
    return head + "".join(svg) + '</svg><div class="lg">' + "".join(legend) + "</div></div>"


def plan_tree(nodes, index=0, link_type=None):
    node = nodes[index]
    metadata = node.get("metadata", {})
    meta = ", ".join(f"{k}: {v}" for k, v in metadata.items() if k != "subquery_cluster_node")
    links = node.get("childLinks", [])

    def scalar(link):
        return nodes[link.get("childIndex", 0)].get("kind") == "SCALAR"

    conditions = [link["type"] + ": " + nodes[link.get("childIndex", 0)].get("shortRepresentation", {}).get("description", "")
                  for link in links if scalar(link) and re.search("condition|range", link.get("type", ""), re.I)]
    children = [link for link in links if not scalar(link)]
    full = re.search("true", str(metadata.get("Full scan", "")), re.I)
    return ("<li>" + (f"<em>{esc(link_type)}</em> " if link_type else "") + f"<b>{esc(node.get('displayName', ''))}</b>"
            + (' <span class="flag">FULL SCAN</span>' if full else "") + (f" <small>{esc(meta)}</small>" if meta else "")
            + "".join(f'<div class="cond">{esc(c)}</div>' for c in conditions)
            + ("<ul>" + "".join(plan_tree(nodes, c.get("childIndex", 0), c.get("type")) for c in children) + "</ul>" if children else "")
            + "</li>")


def query_section(table, top, problem):
    out = ["<h2>Top 10 Spanner queries by total CPU</h2>",
           f"<p>From {table} for the whole database, so other traffic is included. Plans show how Spanner would run "
           "the query now; they are not measurements from the test.</p>"]
    if problem:
        return "".join(out) + f'<p class="bad">{esc(problem)}</p>'
    if not top:
        return "".join(out) + "<p>No queries recorded in this time window.</p>"
    out.append('<div class="scroll"><table><tr><th>#</th><th>Total CPU (s)</th><th>Runs</th><th>Avg latency (ms)</th>'
               "<th>Avg rows scanned</th><th>Avg rows returned</th><th>Query</th></tr>")
    for i, q in enumerate(top):
        latency = None if q.get("latency") is None else float(q["latency"]) * 1000
        short = q["text"][:90] + ("…" if len(q["text"]) > 90 else "")
        out.append(f"<tr><td>{i + 1}</td><td>{fixed(q.get('cpu'))}</td><td>{fixed(q.get('runs'), 0)}</td><td>{fixed(latency)}</td>"
                   f"<td>{fixed(q.get('scanned'), 0)}</td><td>{fixed(q.get('returned'), 0)}</td>"
                   f'<td><a href="#q{i}"><code>{esc(short)}</code></a></td></tr>')
    out.append("</table></div>")
    for i, q in enumerate(top):
        out.append(f'<details class="card q" id="q{i}"{"" if i else " open"}><summary>Query {i + 1}: SQL and plan</summary>'
                   f"<pre>{esc(q['text'])}</pre>")
        out.append(f'<ul class="plan">{plan_tree(q["plan"])}</ul>' if q.get("plan") else f"<p>{esc(q.get('note', ''))}</p>")
        if q.get("advice"):
            advice = ";\n".join(q["advice"])
            out.append(f"<p>Index suggested by Spanner (review before applying):</p><pre>{esc(advice)}</pre>")
        out.append("</details>")
    return "".join(out)


CSS = (
    'body{margin:0;padding:16px;background:#f4f6f8;color:#1f2933;font:14px/1.5 system-ui,"Segoe UI",Arial,sans-serif}main{max-width:1100px;margin:auto}h1{font-size:20px;margin:0}h2{font-size:16px}h3{font-size:13px;margin:0 0 4px}p{color:#64748b;font-size:12px;margin:2px 0}'
    '.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:10px}.card{background:#fff;border:1px solid #dde3ea;border-radius:8px;padding:10px}svg{width:100%}text{fill:#64748b;font-size:11px}.g{stroke:#e8edf2}'
    '.lg{display:flex;flex-wrap:wrap;gap:10px;font-size:11px}.lg i{display:inline-block;width:10px;height:3px;margin-right:4px;vertical-align:middle}.bad{color:#9a3b00}table{border-collapse:collapse;font-size:12px;background:#fff}td,th{border:1px solid #dde3ea;padding:4px 8px;text-align:left}.scroll{overflow-x:auto}pre{white-space:pre-wrap;word-break:break-word;background:#eef2f6;padding:8px;border-radius:6px;font-size:12px}.q{margin-top:10px}summary{cursor:pointer;font-weight:600}.plan,.plan ul{list-style:none;padding-left:16px;border-left:2px solid #dde3ea}.plan li{margin:4px 0;font-size:13px}.cond{font:12px monospace;color:#475569}.flag{background:#fbdcc6;color:#9a3b00;border-radius:8px;padding:0 6px;font-size:11px;font-weight:600}small,em{color:#64748b}a{color:#0f766e;text-decoration:none}'
)


def render(args, checks, sections, queries, start, end, zone):
    def when(t):
        local = t.astimezone(zone)
        return (f"{local.month}/{local.day}/{local.year}, {local.hour % 12 or 12}:{local:%M:%S} "
                f"{'AM' if local.hour < 12 else 'PM'} {local.tzname()}")

    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>GCP metrics</title><style>{CSS}</style></head><body><main>"
        f"<h1>GCP metrics{' · ' + esc(args.env) if args.env else ''}</h1>"
        f"<p>Project {esc(args.project)} · {esc(args.region)} · {esc(when(start))} to {esc(when(end))} · 1-minute points</p>"
        "<h2>Access checks</h2><table>" + "".join(f"<tr><td>{esc(c[0])}</td><td>PASS</td></tr>" for c in checks) + "</table>"
        + "".join(f'<h2>{esc(s["title"])}</h2><div class="grid">' + "".join(draw(c, start, end, zone) for c in s["charts"]) + "</div>"
                  for s in sections)
        + query_section(*queries) + "</main></body></html>"
    )


def main():
    args = parse_args()
    try:
        end = parse_time(args.end) if args.end else datetime.now(timezone.utc)
        start = parse_time(args.start) if args.start else end - timedelta(minutes=args.minutes or 60)
    except ValueError as error:
        sys.exit(f"Invalid time: {error}")
    if not start < end:
        sys.exit("Invalid time window")
    try:
        zone = ZoneInfo(args.tz)
    except Exception:
        sys.exit(f"Time zone {args.tz} is not available. On Windows run: pip install tzdata")

    google = Google(args.project, args.spanner_instance, args.database)
    checks = []

    def check(name, action, hint):
        try:
            action()
            ok, note = True, ""
        except Exception as error:
            ok, note = False, str(error).split("\n")[0] + "  ->  " + hint
        checks.append((name, ok))
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({note})" if note else ""))
        return ok

    # 1. access checks
    print(f"Checking access to project {args.project}" + (f" [{args.env}]" if args.env else ""))
    if check("gcloud login", google.login, "install the gcloud CLI and run: gcloud auth login"):
        base = f"{SPANNER}projects/{args.project}/instances/{args.spanner_instance}"
        database = {}
        check("Monitoring API (read metrics)",
              lambda: google.series(start, end, 'metric.type="run.googleapis.com/request_count"', "ALIGN_RATE", "REDUCE_SUM", None, 3600),
              "need roles/monitoring.viewer and the Monitoring API enabled")
        for service in args.service:
            url = f"https://run.googleapis.com/v2/projects/{args.project}/locations/{args.region}/services/{service}"
            check("Cloud Run service " + service, lambda: google.call(url), "check the name and region; need roles/run.viewer")
        check("Spanner instance " + args.spanner_instance, lambda: google.call(base),
              "check the instance ID; need roles/spanner.viewer")
        check("Spanner database " + args.database, lambda: database.update(google.call(f"{base}/databases/{args.database}")),
              "check the database ID; need roles/spanner.viewer")

        def statistics():
            if database.get("databaseDialect") == "POSTGRESQL":
                raise RuntimeError("PostgreSQL-dialect databases are not supported by this script")
            google.sql("SELECT TEXT_FINGERPRINT FROM SPANNER_SYS.QUERY_STATS_TOP_HOUR LIMIT 1")

        check("Spanner query statistics (run SQL)", statistics, "need roles/spanner.databaseReader on the database")

    if not all(ok for _, ok in checks):
        google.close()
        print("\nAccess check failed. No report was created.")
        return 2
    if args.check_only:
        google.close()
        print("\nAll access checks passed.")
        return 0

    # 2. metrics, 3. queries, 4. HTML
    print(f"\nReading metrics from {iso(start)} to {iso(end)}")
    sections = build_sections(args)
    read_metrics(google, sections, start, end)
    queries = top_queries(google, start, end)
    google.close()
    print(f"  Top queries: {len(queries[1])}, plans fetched: {sum(1 for q in queries[1] if q.get('plan'))}")
    with open(args.output, "w", encoding="utf-8") as report:
        report.write(render(args, checks, sections, queries, start, end, zone))
    print(f"\nReport written: {args.output}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
