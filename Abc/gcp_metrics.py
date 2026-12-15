#!/usr/bin/env python3
"""Cloud Run + Spanner performance report: graphs, scaling settings, logs, top queries, DB recommendations.

Read-only. Access is checked first; a section you cannot access is skipped, not run.
The only non-GET requests are the log search, SELECT/PLAN in a read-only transaction,
and opening and closing this script's own Spanner session. Needs Python 3.9+ and the gcloud CLI (on Windows also: pip install tzdata).

  python gcp_metrics.py --config gcp-config.json
  python gcp_metrics.py --config gcp-config.json --last 2h
  python gcp_metrics.py --config gcp-config.json --from "2026-12-14 15:00" --to "2026-12-14 16:00"
"""
import argparse
import base64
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
except ImportError:
    sys.exit("Python 3.9 or newer is needed")

SPANNER = "https://spanner.googleapis.com/v1/"
MONITORING = "https://monitoring.googleapis.com/v3/"
LOGGING = "https://logging.googleapis.com/v2/entries:list"
RUN = "https://run.googleapis.com/v2/"
SEVERITIES = ["DEFAULT", "DEBUG", "INFO", "NOTICE", "WARNING", "ERROR", "CRITICAL", "ALERT", "EMERGENCY"]
DEFAULTS = {
    "env": "", "project": None, "region": None, "services": [], "spanner_instance": None, "database": None,
    "timezone": "America/New_York", "last": "1h", "from": None, "to": None, "top": 10, "output": "gcp-report.html",
    "logs": {"enabled": True, "min_severity": "ERROR", "min_status": 400, "include_text": [], "exclude_status": [],
             "limit": 2000},
    "thresholds": {"cpu_regional_pct": 65, "cpu_multi_region_pct": 45, "storage_pct": 75, "scan_ratio": 100,
                   "slow_query_ms": 500, "abort_pct": 1, "lock_wait_seconds": 60},
}


# ---------- settings ----------
def load_settings():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", help="JSON settings file; command-line values override it")
    for name in ("project", "region", "spanner-instance", "database", "env", "output"):
        ap.add_argument("--" + name)
    ap.add_argument("--service", action="append", help="Cloud Run service (repeat for more)")
    ap.add_argument("--last", help="look back, e.g. 30m, 1h, 2d")
    ap.add_argument("--from", dest="start", help='e.g. "2026-12-14 15:00" (Eastern unless you add an offset)')
    ap.add_argument("--to", dest="end")
    ap.add_argument("--tz", help="time zone (default America/New_York)")
    ap.add_argument("--top", type=int, help="number of queries to show (default 10)")
    ap.add_argument("--logs", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--check-only", action="store_true", help="only check access")
    args = ap.parse_args()

    cfg = json.loads(json.dumps(DEFAULTS))
    if args.config:
        try:
            with open(args.config, encoding="utf-8-sig") as handle:
                given = json.load(handle)
        except (OSError, ValueError) as error:
            sys.exit(f"Cannot read {args.config}: {error}")
        for key, value in given.items():
            if key not in cfg:
                sys.exit(f'Unknown setting "{key}" in {args.config}')
            if isinstance(cfg[key], dict):
                unknown = set(value) - set(cfg[key])
                if unknown:
                    sys.exit(f'Unknown setting in "{key}": {", ".join(sorted(unknown))}')
                cfg[key].update(value)
            else:
                cfg[key] = value
    for key in ("project", "region", "spanner_instance", "database", "env", "output", "top"):
        if getattr(args, key) is not None:
            cfg[key] = getattr(args, key)
    if args.service:
        cfg["services"] = args.service
    if args.tz:
        cfg["timezone"] = args.tz
    if args.logs is not None:
        cfg["logs"]["enabled"] = args.logs
    if args.last and (args.start or args.end):
        sys.exit("Use either --last or --from/--to")
    if args.last:
        cfg.update({"last": args.last, "from": None, "to": None})
    if args.start or args.end:
        cfg.update({"from": args.start, "to": args.end})
    cfg["check_only"] = args.check_only

    missing = [k for k in ("project", "region", "services", "spanner_instance", "database") if not cfg[k]]
    if missing:
        ap.error("missing: " + ", ".join(missing))
    for value in [cfg["project"], cfg["region"], cfg["spanner_instance"], cfg["database"], *cfg["services"]]:
        if not re.fullmatch(r"[A-Za-z0-9._:-]+", value) or value.startswith("YOUR_"):
            ap.error(f"invalid name (did you edit the config file?): {value}")
    logs = cfg["logs"]
    if logs["min_severity"] not in SEVERITIES:
        ap.error("logs.min_severity must be one of " + ", ".join(SEVERITIES))
    if any(re.search(r'["\\\n]', text) for text in logs["include_text"]):
        ap.error("logs.include_text cannot contain quotes or backslashes")
    if cfg["top"] < 1:
        ap.error("top must be 1 or more")
    return cfg


def time_window(cfg, zone):
    def parse(text):
        moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
        return (moment if moment.tzinfo else moment.replace(tzinfo=zone)).astimezone(timezone.utc)

    if cfg["from"] or cfg["to"]:
        if not (cfg["from"] and cfg["to"]):
            sys.exit("Give both from and to")
        start, end = parse(cfg["from"]), parse(cfg["to"])
    else:
        match = re.fullmatch(r"(\d+)\s*([mhd])", cfg["last"] or "1h")
        if not match:
            sys.exit('"last" must look like 30m, 1h or 2d')
        end = datetime.now(timezone.utc)
        start = end - timedelta(**{{"m": "minutes", "h": "hours", "d": "days"}[match[2]]: int(match[1])})
    if not start < end:
        sys.exit("Invalid time window: from must be before to")
    return start, end


def stamp(text):
    text = re.sub(r"(\.\d{6})\d+", r"\1", text.replace("Z", "+00:00"))
    text = re.sub(r"\.(\d{1,5})(?=[+-]|$)", lambda m: "." + m[1].ljust(6, "0"), text)
    return datetime.fromisoformat(text).timestamp()


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


# ---------- Google REST ----------
class Google:
    def __init__(self, cfg):
        self.cfg, self.token, self.session = cfg, None, None

    def login(self):
        gcloud = shutil.which("gcloud")
        if not gcloud:
            raise RuntimeError("the gcloud command was not found")
        done = subprocess.run([gcloud, "auth", "print-access-token"], capture_output=True, text=True, timeout=60)
        if done.returncode or not done.stdout.strip():
            raise RuntimeError((done.stderr or "gcloud returned no token").strip().splitlines()[0])
        self.token = done.stdout.strip()

    def allowed(self, url, method):
        if method == "GET":
            return True
        if method == "DELETE":  # only the session this script opened
            return bool(self.session) and url == SPANNER + self.session
        return method == "POST" and (url == LOGGING or url == f"{SPANNER}{self.database_path()}/sessions"
                                     or bool(self.session) and url == f"{SPANNER}{self.session}:executeSql")

    def call(self, url, method="GET", payload=None):
        if not self.allowed(url, method):
            raise RuntimeError(f"blocked by the read-only guard: {method} {url}")
        request = urllib.request.Request(url, method=method,
                                         data=None if payload is None else json.dumps(payload).encode())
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
        c = self.cfg
        return f"projects/{c['project']}/instances/{c['spanner_instance']}/databases/{c['database']}"

    def sql(self, text, mode="NORMAL"):
        """NORMAL runs a SELECT; PLAN returns the plan without running the statement."""
        if not re.match(r"\s*(@\{[^}]*\}\s*)?\(*\s*(SELECT|WITH)\b", text, re.I):
            raise RuntimeError("blocked by the read-only guard: only SELECT statements are allowed")
        if not self.session:
            self.session = self.call(f"{SPANNER}{self.database_path()}/sessions", "POST", {})["name"]
        result = self.call(f"{SPANNER}{self.session}:executeSql", "POST", {"sql": text, "queryMode": mode,
                           "transaction": {"singleUse": {"readOnly": {"strong": True}}}})
        if mode == "PLAN":
            return result
        names = [f.get("name") for f in result.get("metadata", {}).get("rowType", {}).get("fields", [])]
        return [dict(zip(names, row)) for row in result.get("rows", [])]

    def close(self):
        if self.session:
            try:
                self.call(SPANNER + self.session, "DELETE")
            except Exception:
                pass

    def series(self, start, end, metric_filter, aligner, reducer, group_by, seconds):
        query = {"filter": metric_filter, "interval.startTime": iso(start), "interval.endTime": iso(end),
                 "aggregation.alignmentPeriod": f"{seconds}s", "aggregation.perSeriesAligner": aligner}
        if reducer:
            query["aggregation.crossSeriesReducer"] = reducer
        if group_by:
            query["aggregation.groupByFields"] = group_by
        url = f"{MONITORING}projects/{self.cfg['project']}/timeSeries?{urllib.parse.urlencode(query, doseq=True)}"
        found, page = [], None
        while True:
            body = self.call(url + ("&pageToken=" + urllib.parse.quote(page, safe="") if page else ""))
            found += body.get("timeSeries", [])
            page = body.get("nextPageToken")
            if not page:
                return found


# ---------- Cloud Run settings ----------
def read_services(google, cfg, allowed):
    """Configured scaling and resources for every revision that serves traffic (as of now)."""
    out = {}
    for name in cfg["services"]:
        path = f"projects/{cfg['project']}/locations/{cfg['region']}/services/{name}"
        info = {"rows": [], "max": None, "concurrency": None}
        out[name] = info
        if name not in allowed:
            continue
        try:
            service = google.call(RUN + path)
            traffic = {}
            for t in service.get("trafficStatuses", []):
                revision = (t.get("revision") or service.get("latestReadyRevision", "")).split("/")[-1]
                traffic[revision] = traffic.get(revision, 0) + t.get("percent", 0)
            if not traffic:
                traffic = {service.get("latestReadyRevision", "").split("/")[-1]: 100}
            whole = service.get("scaling", {})
            maxima, concurrency = [], []
            for revision, percent in traffic.items():
                if not percent:
                    continue
                data = google.call(f"{RUN}{path}/revisions/{revision}")
                scaling = data.get("scaling", {})
                box = (data.get("containers") or [{}])[0].get("resources", {})
                limits = box.get("limits", {})
                if scaling.get("maxInstanceCount"):
                    maxima.append(scaling["maxInstanceCount"])
                if data.get("maxInstanceRequestConcurrency"):
                    concurrency.append(data["maxInstanceRequestConcurrency"])
                info["rows"].append({
                    "Service": name, "Revision": revision, "Traffic": f"{percent}%",
                    "Revision min / max": f"{scaling.get('minInstanceCount', 0)} / {scaling.get('maxInstanceCount', 'default')}",
                    "Service min / max": f"{whole.get('minInstanceCount', 0)} / {whole.get('maxInstanceCount', 'not set')}"
                                         + (f" (manual: {whole.get('manualInstanceCount', 0)})"
                                            if whole.get("scalingMode") == "MANUAL" else ""),
                    "Peak used": "", "Concurrency": data.get("maxInstanceRequestConcurrency", ""),
                    "CPU": limits.get("cpu", ""), "Memory": limits.get("memory", ""),
                    "Timeout": data.get("timeout", ""),
                    "CPU allocation": "Request-based" if box.get("cpuIdle") else "Always allocated",
                    "Startup boost": "On" if box.get("startupCpuBoost") else "Off"})
            caps = [v for v in (whole.get("maxInstanceCount"), sum(maxima) if maxima else None) if v]
            info["max"] = min(caps) if caps else None
            info["concurrency"] = min(concurrency) if concurrency else None
        except Exception as error:
            info["rows"].append({"Service": name, "Revision": f"Not available: {error}"})
            print(f"  Could not read settings ({name}): {error}")
    return out


# ---------- metrics ----------
def point_value(value):
    for key in ("doubleValue", "int64Value"):
        if value.get(key) is not None:
            return float(value[key])
    return float(value.get("distributionValue", {}).get("mean", "nan"))


def read_charts(google, cfg, services, start, end, monitoring):
    step = max(60, math.ceil((end - start).total_seconds() / 720 / 60) * 60)
    count = max(1, math.ceil((end - start).total_seconds() / step))
    ends = [start.timestamp() + step * (i + 1) for i in range(count)]

    def chart(title, unit, lines, limit=None, zero=False):
        item = {"t": title, "u": unit, "l": [], "lim": limit, "error": None}
        try:
            for metric_filter, aligner, reducer, groups, legend, mult in lines:
                for found in google.series(start, end, metric_filter, aligner, reducer, groups, step):
                    values = [0 if zero else None] * count
                    for p in found.get("points", []):
                        index = round((stamp(p["interval"]["endTime"]) - ends[0]) / step)
                        value = point_value(p["value"]) * mult
                        if 0 <= index < count and math.isfinite(value):
                            values[index] = round(value, 3)
                    labels = {**found.get("metric", {}).get("labels", {}), **found.get("resource", {}).get("labels", {})}
                    name = " · ".join(labels.get(g.split(".")[-1], "") for g in groups or []) or legend
                    item["l"].append({"n": name, "d": values})
        except Exception as error:
            item["error"] = str(error)
            print(f'  Could not read "{title}": {error}')
        return item

    def pct(metric_filter, levels, mult=1):
        return [(metric_filter, "ALIGN_DELTA", f"REDUCE_PERCENTILE_{p}", None, f"P{p}", mult) for p in levels]

    def one(metric_filter, aligner, groups=None, legend="value", mult=1):
        return [(metric_filter, aligner, "REDUCE_SUM", groups, legend, mult)]

    groups = []
    if not monitoring:
        return groups, ends, step
    for name in cfg["services"]:
        def run(metric):
            return (f'metric.type="run.googleapis.com/{metric}" AND resource.labels.service_name="{name}" '
                    f'AND resource.labels.location="{cfg["region"]}"')

        info = services[name]
        groups.append({"name": "Cloud Run · " + name, "short": name, "charts": [
            chart("Requests / sec", "req/s", one(run("request_count"), "ALIGN_RATE",
                                                 ["metric.labels.response_code_class"]), zero=True),
            chart("Request latency", "ms", pct(run("request_latencies"), (50, 95, 99))),
            chart("Instances", "", one(run("container/instance_count"), "ALIGN_MAX", ["metric.labels.state"]), info["max"]),
            chart("CPU utilization", "%", pct(run("container/cpu/utilizations"), (50, 95), 100)),
            chart("Memory utilization", "%", pct(run("container/memory/utilizations"), (50, 95), 100)),
            chart("Concurrency / instance", "", pct(run("container/max_request_concurrencies"), (95, 99)),
                  info["concurrency"]),
            chart("Startup latency", "ms", pct(run("container/startup_latencies"), (95,)))]})

    def span(metric, database=True):
        extra = f' AND metric.labels.database="{cfg["database"]}"' if database else ""
        return (f'metric.type="spanner.googleapis.com/{metric}" AND '
                f'resource.labels.instance_id="{cfg["spanner_instance"]}"{extra}')

    groups.append({"name": f"Spanner · {cfg['spanner_instance']} / {cfg['database']}", "short": "Spanner", "charts": [
        chart("CPU by priority (all databases)", "%", one(span("instance/cpu/utilization_by_priority", False), "ALIGN_MEAN",
              ["metric.labels.priority", "resource.labels.location"], mult=100)),
        chart("API requests / sec", "req/s", one(span("api/request_count"), "ALIGN_RATE", ["metric.labels.method"]), zero=True),
        chart("API latency", "ms", pct(span("api/request_latencies"), (50, 95, 99), 1000)),
        chart("Lock wait per interval", "s", one(span("lock_stat/total/lock_wait_time"), "ALIGN_DELTA", legend="lock wait")),
        chart("Sessions", "", one(span("instance/session_count"), "ALIGN_MAX", legend="sessions")),
        chart("Processing units", "PU", one(span("instance/processing_units", False), "ALIGN_MAX", legend="units")),
        chart("Database storage", "GB", one(span("instance/storage/used_bytes"), "ALIGN_MAX", legend="used", mult=1e-9)),
        chart("Instance storage utilization", "%", one(span("instance/storage/utilization", False), "ALIGN_MAX",
                                                       legend="used of limit", mult=100))]})

    for name, group in zip(cfg["services"], groups):
        lines = group["charts"][2]["l"]
        if lines:
            peak = max(sum(line["d"][i] or 0 for line in lines) for i in range(count))
            for row in services[name]["rows"]:
                if "Peak used" in row:
                    row["Peak used"] = f"{peak:.0f} (service total)"
    return groups, ends, step


# ---------- logs ----------
MASKS = [
    (r"eyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]*", "<jwt>"),
    (r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}", r"\1 <token>"),
    (r"(?i)\b(token|password|secret|api[_-]?key|cookie)([=:]\s*)[^\s&;,\"']+", r"\1\2<hidden>"),
    (r"[\w.+-]+@[\w-]+\.[\w.-]+", "<email>"),
    (r"\b[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}\b", "<id>"),
    (r"\b(?=[A-Za-z_-]*\d)[A-Za-z0-9_-]{16,}\b", "<id>"),
    (r"\b\d{5,}\b", "<n>"),
]


def mask(text):
    for pattern, replacement in MASKS:
        text = re.sub(pattern, replacement, text)
    return text[:200]


def path_of(url):
    path = urllib.parse.urlparse(url).path or "/"
    return mask(re.sub(r"/(\d+|[0-9a-fA-F-]{16,}|[A-Za-z_-]*\d[A-Za-z0-9_-]{9,})(?=/|$)", "/{id}", path))


def log_message(entry):
    body = entry.get("jsonPayload") or entry.get("protoPayload") or {}
    text = entry.get("textPayload") or body.get("message") or body.get("error") or body.get("status") or ""
    if isinstance(text, dict):
        text = text.get("message") or (json.dumps(text) if text else "")
    text = str(text or (json.dumps(body) if body else "")).strip()
    return mask(text.splitlines()[0]) if text else ""


def log_filter(cfg, service, start, end):
    logs = cfg["logs"]
    wanted = [f"httpRequest.status>={int(logs['min_status'])}", f"severity>={logs['min_severity']}"]
    for text in logs["include_text"]:
        wanted += [f'textPayload:"{text}"', f'jsonPayload.message:"{text}"']
    return (f'resource.type="cloud_run_revision" AND resource.labels.service_name="{service}" '
            f'AND resource.labels.location="{cfg["region"]}" AND timestamp>="{iso(start)}" '
            f'AND timestamp<="{iso(end)}" AND ({" OR ".join(wanted)})')


def read_logs(google, cfg, start, ends, step):
    out = {"enabled": cfg["logs"]["enabled"], "rows": [], "notes": []}
    if not out["enabled"]:
        return out
    end = datetime.fromtimestamp(ends[-1], timezone.utc)
    limit, excluded, rows = cfg["logs"]["limit"], set(cfg["logs"]["exclude_status"]), {}
    for service in cfg["services"]:
        entries = []
        body = {"resourceNames": [f"projects/{cfg['project']}"], "filter": log_filter(cfg, service, start, end),
                "orderBy": "timestamp desc"}
        try:
            while len(entries) < limit:
                body["pageSize"] = min(1000, limit - len(entries))
                result = google.call(LOGGING, "POST", body)
                entries += result.get("entries", [])
                if not result.get("nextPageToken"):
                    break
                body["pageToken"] = result["nextPageToken"]
            else:
                out["notes"].append(f"{service}: only the newest {limit} entries were read, so counts are partial.")
        except Exception as error:
            out["notes"].append(f"{service}: logs not available: {error}")
        print(f"  Log entries, {service}: {len(entries)}")

        # join the application's message to its failed request by trace ID
        messages = {}
        for entry in entries:
            if entry.get("trace") and not entry.get("httpRequest"):
                rank = SEVERITIES.index(entry.get("severity", "DEFAULT"))
                if rank >= messages.get(entry["trace"], (-1,))[0]:
                    messages[entry["trace"]] = (rank, log_message(entry), entry.get("severity", "DEFAULT"))
        requests = {e["trace"] for e in entries if e.get("trace") and e.get("httpRequest")}
        for entry in entries:
            request = entry.get("httpRequest")
            if not request and entry.get("trace") in requests:
                continue
            status = int((request or {}).get("status") or 0)
            if status in excluded:
                continue
            severity, message, target = entry.get("severity", "DEFAULT"), log_message(entry), ""
            if request:
                target = f"{request.get('requestMethod', '')} {path_of(request.get('requestUrl', ''))}"
                if entry.get("trace") in messages:
                    _, message, severity = messages[entry["trace"]]
            key = (service, severity, status or "", target, message)
            when = stamp(entry["timestamp"])
            index = min(len(ends) - 1, max(0, int((when - start.timestamp()) // step)))
            rows.setdefault(key, {})
            rows[key][index] = rows[key].get(index, 0) + 1
    out["rows"] = [[*key, counts] for key, counts in rows.items()]
    return out


# ---------- queries, plans, locks, transactions ----------
def stats_table(start):
    age = time.time() - start.timestamp()  # Spanner keeps 1-minute stats 6 h, 10-minute 4 days, hourly 30 days
    return ("MINUTE", 60) if age < 5.5 * 3600 else ("10MINUTE", 600) if age < 3.9 * 86400 else ("HOUR", 3600)


def number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return 0.0
    return result if math.isfinite(result) else 0.0


def plan_node(nodes, index=0, link_type=None):
    node = nodes[index]
    meta = node.get("metadata", {})
    links = node.get("childLinks", [])

    def scalar(link):
        return nodes[link.get("childIndex", 0)].get("kind") == "SCALAR"

    info = [str(meta[k]) for k in ("scan_type", "scan_target", "call_type", "iterator_type", "join_type") if k in meta]
    info += [link["type"] + ": " + nodes[link.get("childIndex", 0)].get("shortRepresentation", {}).get("description", "")
             for link in links if scalar(link) and re.search("condition|range", link.get("type", ""), re.I)]
    if link_type:
        info.insert(0, f"[{link_type}]")
    full = str(meta.get("Full scan", "")).lower() == "true"
    return {"o": node.get("displayName", ""), "i": " · ".join(info), "f": "FULL SCAN" if full else "",
            "k": [plan_node(nodes, c.get("childIndex", 0), c.get("type")) for c in links if not scalar(c)]}


def walk(node):
    yield node
    for child in node["k"]:
        yield from walk(child)


def read_queries(google, cfg, start, end, access):
    suffix, bucket = stats_table(start)
    where = (f"INTERVAL_END > TIMESTAMP '{iso(start)}' AND INTERVAL_END <= "
             f"TIMESTAMP '{iso(end + timedelta(seconds=bucket))}'")
    top, out = int(cfg["top"]), {"rows": [], "notes": [], "source": "QUERY_STATS_TOP_" + suffix}
    select = f"""SELECT TEXT_FINGERPRINT AS fp, ANY_VALUE(TEXT) AS text, LOGICAL_OR(TEXT_TRUNCATED) AS truncated,
      SUM(EXECUTION_COUNT) AS runs, SUM(EXECUTION_COUNT * AVG_CPU_SECONDS) AS cpu,
      SUM(EXECUTION_COUNT * AVG_LATENCY_SECONDS) / NULLIF(SUM(EXECUTION_COUNT), 0) AS latency,
      SUM(EXECUTION_COUNT * AVG_ROWS) / NULLIF(SUM(EXECUTION_COUNT), 0) AS returned,
      SUM(EXECUTION_COUNT * AVG_ROWS_SCANNED) / NULLIF(SUM(EXECUTION_COUNT), 0) AS scanned
    FROM SPANNER_SYS.QUERY_STATS_TOP_{suffix} WHERE {where} AND TEXT NOT LIKE '%SPANNER_SYS%'
      AND TEXT NOT LIKE '%INFORMATION_SCHEMA%' GROUP BY TEXT_FINGERPRINT ORDER BY """
    found = {}
    if not access["queries"]:
        return out
    try:
        for order in ("cpu", "latency", "scanned", "runs"):  # so every sort choice in the report has its own top N
            for row in google.sql(select + f"{order} DESC LIMIT {top}"):
                found[row["fp"]] = row
    except Exception as error:
        out["notes"].append(f"Query statistics not available: {error}")
    total_cpu = 0.0
    try:
        rows = [] if not access["query_totals"] else google.sql(f"SELECT SUM(EXECUTION_COUNT * AVG_CPU_SECONDS) AS cpu FROM "
                          f"SPANNER_SYS.QUERY_STATS_TOTAL_{suffix} WHERE {where}")
        total_cpu = number(rows[0]["cpu"]) if rows else 0.0
    except Exception as error:
        out["notes"].append(f"Total query CPU not available: {error}")
    indexes = {}
    try:
        for row in [] if not access["indexes"] else google.sql("SELECT TABLE_NAME, INDEX_NAME, COLUMN_NAME, ORDINAL_POSITION FROM "
                              "INFORMATION_SCHEMA.INDEX_COLUMNS WHERE TABLE_SCHEMA = '' "
                              "ORDER BY TABLE_NAME, INDEX_NAME, ORDINAL_POSITION"):
            columns = indexes.setdefault(row["TABLE_NAME"], {}).setdefault(row["INDEX_NAME"], [])
            columns.append(row["COLUMN_NAME"] + ("" if row["ORDINAL_POSITION"] is not None else " (stored)"))
    except Exception as error:
        out["notes"].append(f"Index list not available: {error}")

    for row in found.values():
        text = row.get("text") or ""
        q = {"name": " ".join(text.split())[:90], "sql": text, "cpu": number(row.get("cpu")),
             "share": number(row.get("cpu")) * 100 / total_cpu if total_cpu else None,
             "runs": number(row.get("runs")), "lat": number(row.get("latency")) * 1000,
             "scan": number(row.get("scanned")), "ret": number(row.get("returned")), "plan": None, "note": "",
             "tips": [], "ddl": [], "indexes": []}
        if row.get("truncated"):
            q["note"] = "Spanner stored only part of this statement, so it cannot be planned."
        elif not re.match(r"\s*(@\{[^}]*\}\s*)?\(*\s*(SELECT|WITH)\b", text, re.I):
            q["note"] = "Not fetched: this statement changes data and the script stays read-only. Use Spanner Studio → Explanation."
        else:
            try:
                plan = google.sql(text, "PLAN").get("stats", {}).get("queryPlan", {})
                if plan.get("planNodes"):
                    q["plan"] = plan_node(plan["planNodes"])
                q["ddl"] = [d for a in plan.get("queryAdvice", {}).get("indexAdvice", []) for d in a.get("ddl", [])]
                if not q["plan"]:
                    q["note"] = "Spanner returned no plan."
            except Exception as error:
                q["note"] = f"Plan not available: {error}"
        for table, items in indexes.items():
            if re.search(rf"\b(FROM|JOIN|UPDATE|INTO)\s+`?{re.escape(table)}\b", text, re.I):
                q["indexes"] += [f"{table}.{name} ({', '.join(cols)})" for name, cols in items.items()]
        q["tips"] = query_tips(q, cfg["thresholds"])
        out["rows"].append(q)
    out["rows"].sort(key=lambda q: -q["cpu"])
    return out


def query_tips(q, limits):
    tips, operators = [], list(walk(q["plan"])) if q["plan"] else []
    ratio = q["scan"] / max(q["ret"], 1)
    if any(n["f"] for n in operators):
        tips.append("Full scan in the plan. Check whether an index starting with the filter columns would avoid it.")
    if ratio >= limits["scan_ratio"]:
        tips.append(f"Reads about {ratio:,.0f} rows per row returned. Narrow the filter or index the filter columns. "
                    "Aggregate queries read many rows by design.")
    if any("Cross Apply" in n["o"] for n in operators) and any("Index Scan" in n["i"] for n in operators):
        tips.append("Index scan followed by a table lookup (back join). A STORING clause may avoid the lookup.")
    if any(n["o"].startswith("Sort") or "Sort Limit" in n["o"] for n in operators) and ratio >= limits["scan_ratio"]:
        tips.append("Sorts after reading many rows. An index in the ORDER BY order can avoid the sort.")
    if q["lat"] >= limits["slow_query_ms"]:
        tips.append("Slow on average. For reports, consider a stale read, a summary table or off-peak runs.")
    if q["scan"] <= 10 and q["lat"] >= 50:
        tips.append("Few rows but high latency. Check lock waits and commit or transaction time.")
    if re.search(r"SELECT\s+\*", q["sql"], re.I):
        tips.append("Uses SELECT *. Request only the columns you need.")
    if re.search(r"(=|<|>|\bLIKE\s)\s*('[^']*'|\d{3,})", q["sql"], re.I):
        tips.append("Has literal values. Query parameters let Spanner reuse plans and group statistics.")
    if q["ddl"]:
        tips.append("Spanner suggests the index below. Test it first; indexes add write and storage cost.")
    return tips or ["No rule triggered for this query."]


def read_locks(google, start, end, access):
    suffix, bucket = stats_table(start)
    where = (f"INTERVAL_END > TIMESTAMP '{iso(start)}' AND INTERVAL_END <= "
             f"TIMESTAMP '{iso(end + timedelta(seconds=bucket))}'")
    out = {"locks": [], "txns": [], "total": None, "notes": []}
    try:
        if access["locks"]:
            read_lock_rows(google, out, suffix, where)
    except Exception as error:
        out["notes"].append(f"Lock statistics not available: {error}")
    try:
        if access["txns"]:
            read_txn_rows(google, out, suffix, where)
    except Exception as error:
        out["notes"].append(f"Transaction statistics not available: {error}")
    return out


def read_lock_rows(google, out, suffix, where):
        rows = google.sql(f"SELECT SUM(TOTAL_LOCK_WAIT_SECONDS) AS total FROM "
                          f"SPANNER_SYS.LOCK_STATS_TOTAL_{suffix} WHERE {where}")
        out["total"] = number(rows[0]["total"]) if rows else 0.0
        for row in google.sql(f"""SELECT ROW_RANGE_START_KEY AS k, SUM(LOCK_WAIT_SECONDS) AS wait,
              ANY_VALUE(TO_JSON_STRING(SAMPLE_LOCK_REQUESTS)) AS samples
              FROM SPANNER_SYS.LOCK_STATS_TOP_{suffix} WHERE {where} GROUP BY k ORDER BY wait DESC LIMIT 10"""):
            try:
                key = base64.b64decode(row["k"]).decode("utf-8", "replace")
            except (ValueError, TypeError):
                key = str(row["k"])
            try:
                samples = json.loads(row["samples"] or "[]")
                columns = sorted({f"{s.get('column')} ({s.get('lock_mode')})" for s in samples})
            except (ValueError, AttributeError):
                columns = []
            table = key.split("(")[0]
            out["locks"].append({"Row range starts at": table + "(<key>)" if "(" in key else mask(key),
                                 "Lock wait (s)": round(number(row["wait"]), 2),
                                 "Share": f"{number(row['wait']) * 100 / out['total']:.0f}%" if out["total"] else "",
                                 "Columns in conflict": ", ".join(columns)})


def read_txn_rows(google, out, suffix, where):
        for row in google.sql(f"""SELECT FPRINT, ANY_VALUE(TRANSACTION_TAG) AS tag,
              ANY_VALUE(ARRAY_TO_STRING(WRITE_CONSTRUCTIVE_COLUMNS, ', ')) AS writes,
              SUM(COMMIT_ATTEMPT_COUNT) AS attempts, SUM(COMMIT_ABORT_COUNT) AS aborts,
              SUM(AVG_TOTAL_LATENCY_SECONDS * COMMIT_ATTEMPT_COUNT) / NULLIF(SUM(COMMIT_ATTEMPT_COUNT), 0) AS latency
              FROM SPANNER_SYS.TXN_STATS_TOP_{suffix} WHERE {where}
              GROUP BY FPRINT ORDER BY aborts DESC, latency DESC LIMIT 10"""):
            attempts, aborts = number(row["attempts"]), number(row["aborts"])
            out["txns"].append({"Transaction tag": row.get("tag") or "(no tag)", "Columns written": row.get("writes") or "",
                                "Commit attempts": int(attempts), "Aborts": int(aborts),
                                "Abort %": round(aborts * 100 / attempts, 2) if attempts else 0,
                                "Avg latency (ms)": round(number(row["latency"]) * 1000, 1)})


# ---------- database recommendations (fixed rules) ----------
def recommend(cfg, instance, groups, queries, locks):
    limits, out = cfg["thresholds"], []

    def add(level, finding, action):
        out.append({"Priority": level, "Finding": finding, "Recommended action": action})

    spanner = {c["t"]: c for c in groups[-1]["charts"]} if groups else {}
    regional = "/regional-" in instance.get("config", "")
    cpu_limit = limits["cpu_regional_pct" if regional else "cpu_multi_region_pct"]
    cpu_lines = spanner.get("CPU by priority (all databases)", {}).get("l", [])
    if cpu_lines and not instance.get("config"):
        add("Info", "CPU was not judged: the instance type (regional or multi-region) could not be read.",
            "Get spanner.instances.get access to include this rule.")
        cpu_lines = []
    for line in cpu_lines:
        values = [v for v in line["d"] if v is not None]
        if line["n"].startswith("high") and values:
            over = sum(v > cpu_limit for v in values)
            if over:
                add("High" if over >= 5 else "Medium",
                    f"High-priority CPU ({line['n']}) peaked at {max(values):.0f}% and was over {cpu_limit}% "
                    f"in {over} of {len(values)} intervals.",
                    "Tune the top CPU queries first; add processing units (or autoscaling) if it stays high.")
    storage = [v for line in spanner.get("Instance storage utilization", {}).get("l", []) for v in line["d"] if v is not None]
    if storage and max(storage) > limits["storage_pct"]:
        add("High", f"Instance storage reached {max(storage):.0f}% of its limit.",
            "Add processing units, or remove old data (row deletion policy).")
    if locks["total"] and locks["total"] >= limits["lock_wait_seconds"]:
        top = locks["locks"][0] if locks["locks"] else {}
        add("High", f"{locks['total']:,.0f} s of lock wait in the window"
            + (f"; {top['Share']} on {top['Row range starts at']} ({top['Columns in conflict']})." if top else "."),
            "Shorten read-write transactions, read only needed columns, use read-only transactions for reads, "
            "and spread writes away from hot rows.")
    for t in locks["txns"]:
        if t["Abort %"] >= limits["abort_pct"] and t["Aborts"] >= 10:
            add("High" if t["Abort %"] >= 5 else "Medium",
                f"Transaction {t['Transaction tag']} writing [{t['Columns written']}] aborted "
                f"{t['Abort %']}% of {t['Commit attempts']:,} commit attempts.",
                "Keep it small, avoid remote calls inside it, and check which transactions touch the same rows.")
    for i, q in enumerate(queries["rows"][:int(cfg["top"])], 1):
        share = f"{q['share']:.0f}% of query CPU" if q["share"] is not None else f"{q['cpu']:,.0f} CPU s"
        label = f"Query #{i} ({share}): {q['name'][:60]}"
        important = "High" if (q["share"] or 0) >= 20 else "Medium"
        if q["ddl"]:
            add(important, label + " — Spanner advises an index.", "Test: " + "; ".join(q["ddl"]))
        elif q["plan"] and any(n["f"] for n in walk(q["plan"])):
            add(important, label + " — full scan.", "Index the filter and sort columns, or confirm the scan is intended.")
        elif q["scan"] / max(q["ret"], 1) >= limits["scan_ratio"]:
            add("Medium", label + f" — {q['scan']:,.0f} rows scanned for {q['ret']:,.0f} returned.",
                "Review the filter, indexes and whether it belongs on the live path.")
        elif q["lat"] >= limits["slow_query_ms"]:
            add("Medium", label + f" — averages {q['lat']:,.0f} ms.", "Check its plan and lock waits.")
    notes = queries["notes"] + locks["notes"] + [c["error"] for c in spanner.values() if c["error"]]
    if notes:
        add("Info", f"{len(notes)} database reading(s) failed, so this list may be incomplete.", "See the notes in the report.")
    if not out:
        add("Info", "No database rule was triggered in this window.", "No action suggested from these data.")
    return sorted(out, key=lambda r: ["High", "Medium", "Info"].index(r["Priority"]))


# ---------- HTML ----------
PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Performance metrics</title><style>
*{box-sizing:border-box}body{margin:0;font:13px/1.45 system-ui,"Segoe UI",sans-serif;background:#f3f5f8;color:#1f2933}
header{position:sticky;top:0;z-index:3;background:#13293d;color:#fff;padding:8px 14px;display:flex;flex-wrap:wrap;gap:6px 16px;align-items:center}header b{font-size:15px}header a{color:#cfe3f5;text-decoration:none;margin-right:10px}header button{margin-left:auto}
main{padding:0 12px 30px}h2{font-size:14px;margin:16px 0 8px}.grid{display:flex;flex-wrap:wrap;gap:8px}.card{flex:1 1 320px;background:#fff;border:1px solid #dbe2ea;border-radius:6px;padding:8px;min-width:0}.card h3{margin:0;font-size:12px;display:flex;justify-content:space-between}.card h3 span{font-weight:400;color:#64748b}
svg{width:100%;height:150px;display:block;cursor:crosshair;touch-action:pan-y}text{font-size:10px;fill:#64748b}.g{stroke:#edf1f5}
.lg{display:flex;flex-wrap:wrap;gap:4px}.lg button{border:0;background:none;padding:1px 4px;font-size:11px;cursor:pointer}.lg button.off{opacity:.35;text-decoration:line-through}.lg i{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:4px}
.one{margin:4px 0 0;font-size:11.5px;color:#475569;border-top:1px solid #edf1f5;padding-top:4px}.bad{color:#9a3b00}
button,select,input{font:12px system-ui;border:1px solid #cbd5e1;border-radius:4px;background:#fff;padding:3px 8px}input{min-width:240px}.bar{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-bottom:6px}
.wrap{overflow-x:auto;background:#fff;border:1px solid #dbe2ea;border-radius:6px;margin-bottom:8px}table{width:100%;border-collapse:collapse;font-size:12px}th,td{padding:5px 10px;border-bottom:1px solid #edf1f5;text-align:left;vertical-align:top}th{background:#f8fafc}
tr.r{cursor:pointer}tr.r:hover{background:#f1f7fd}tr.d>td{background:#f8fafc}.High{color:#b91c1c;font-weight:700}.Medium{color:#a16207;font-weight:700}.Info{color:#475569}
.det{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.4fr) minmax(0,1fr);gap:10px}@media(max-width:900px){.det{grid-template-columns:1fr}}pre{margin:4px 0;white-space:pre-wrap;word-break:break-word;background:#eef2f6;padding:8px;border-radius:4px;font-size:11.5px}
.tree{overflow-x:auto}.tree ul{display:flex;justify-content:center;padding:14px 0 0;margin:0;position:relative}.tree li{list-style:none;text-align:center;position:relative;padding:14px 6px 0}
.tree li:before,.tree li:after{content:"";position:absolute;top:0;right:50%;width:50%;height:14px;border-top:1px solid #94a3b8}.tree li:after{right:auto;left:50%;border-left:1px solid #94a3b8}.tree li:only-child:before{border:0}.tree li:only-child:after{border-top:0}.tree li:first-child:before,.tree li:last-child:after{border-top:0}.tree li:last-child:before{border-right:1px solid #94a3b8}.tree li:only-child:before{border-right:0}
.tree ul ul:before{content:"";position:absolute;top:0;left:50%;height:14px;border-left:1px solid #94a3b8}.tree>ul{padding:0}.tree>ul>li{padding-top:0}.tree>ul>li:before,.tree>ul>li:after{display:none}
.node{display:inline-block;background:#fff;border:1px solid #94a3b8;border-radius:6px;padding:5px 9px;max-width:200px;font-size:11px}.node b{display:block;font-size:12px}.node.hot{border:2px solid #c2410c;background:#fff4ed}.node em{display:block;color:#c2410c;font-style:normal;font-weight:700;font-size:10px}
#tip{position:fixed;display:none;pointer-events:none;background:#0f172a;color:#fff;padding:5px 8px;border-radius:4px;font-size:11px;z-index:5}
</style></head><body><header><b id="title"></b><span id="when"></span><span id="nav"></span><button id="reset">Reset zoom</button></header><main>
<details id="acc"><summary></summary><div class="wrap"><table id="at"></table></div></details>
<section data-s="rec"><h2 id="rec">Database recommendations</h2><div class="wrap"><table id="rt"></table></div></section>
<section data-s="cfg"><h2 id="cfg">Cloud Run scaling and configuration (current settings)</h2><div class="wrap"><table id="ct"></table></div></section>
<div id="charts"></div>
<section data-s="logs"><h2 id="logs">Logs: errors and failed requests</h2><div class="bar"><select id="ls"></select><select id="lc"></select><select id="lv"></select><input id="lq" placeholder="Search message or path"><span id="ln"></span></div><div id="lnotes" class="bad"></div><div class="wrap"><table id="lt"></table></div></section>
<section data-s="db"><h2 id="db">Spanner queries</h2><div class="bar"><label>Show top <select id="top"></select></label><label>Sort by <select id="sort"><option value="cpu">Total CPU</option><option value="lat">Avg latency</option><option value="scan">Rows scanned</option><option value="runs">Runs</option></select></label><span id="src"></span></div><div id="qnotes" class="bad"></div><div class="wrap"><table id="tb"></table></div></section>
<section data-s="locks"><h2>Lock waits by row range</h2><div class="wrap"><table id="kt"></table></div></section><section data-s="txns"><h2>Transactions (most aborts, then slowest)</h2><div class="wrap"><table id="xt"></table></div></section>
</main><div id="tip"></div><script>
const D=__DATA__,COL=["#2563eb","#d97706","#059669","#7c3aed","#dc2626","#0891b2","#65a30d","#be185d"],$=i=>document.getElementById(i),tip=$("tip");
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const N=D.times.length;let a=0,b=N-1,charts=[];
const t=i=>D.times[i],f=v=>v==null?"–":v>=1e6?(v/1e6).toFixed(1)+"M":v>=1e4?(v/1e3).toFixed(1)+"k":v.toLocaleString("en-US",{maximumFractionDigits:v<10?2:0});
$("title").textContent="Performance metrics"+(D.env?" · "+D.env:"");$("when").textContent=D.window;
function simple(id,rows,empty){const h=rows.length?Object.keys(rows[0]):[];$(id).innerHTML=rows.length?"<tr>"+h.map(k=>`<th>${esc(k)}</th>`).join("")+"</tr>"+rows.map(r=>"<tr>"+h.map(k=>`<td class="${k==="Priority"?esc(r[k]):""}">${esc(r[k])}</td>`).join("")+"</tr>").join(""):`<tr><td>${empty}</td></tr>`}
simple("rt",D.recs,"None.");simple("ct",D.config,"No settings read.");simple("kt",D.locks,"No lock waits recorded.");simple("xt",D.txns,"No transaction statistics recorded.");
D.groups.forEach((g,gi)=>{$("nav").insertAdjacentHTML("beforeend",`<a href="#g${gi}">${esc(g.short)}</a>`);
 $("charts").insertAdjacentHTML("beforeend",`<h2 id="g${gi}">${esc(g.name)}</h2><div class="grid" id="x${gi}"></div>`);
 g.charts.forEach(c=>{const d=document.createElement("div");d.className="card";d.innerHTML=`<h3>${esc(c.t)}<span>${esc(c.u)}${c.lim?" · limit "+c.lim:""}</span></h3>`;$("x"+gi).append(d);
  if(c.error||!c.l.length){d.insertAdjacentHTML("beforeend",`<p class="one${c.error?" bad":""}">${esc(c.error||"No data in this window.")}</p>`);return}
  d.insertAdjacentHTML("beforeend",'<svg></svg><div class="lg"></div><p class="one"></p>');c.off=new Set;c.svg=d.querySelector("svg");c.one=d.querySelector(".one");charts.push(c);
  c.l.forEach((s,k)=>{const e=document.createElement("button");e.innerHTML=`<i style="background:${COL[k%8]}"></i>${esc(s.n)} · max ${f(Math.max(0,...s.d.filter(v=>v!=null)))}`;e.onclick=()=>{c.off.has(k)?c.off.delete(k):c.off.add(k);e.classList.toggle("off");draw(c)};d.querySelector(".lg").append(e)});events(c)})});
$("nav").insertAdjacentHTML("beforeend",'<a href="#rec">Recommendations</a><a href="#cfg">Scaling</a><a href="#logs">Logs</a><a href="#db">Queries</a>');
function one(c){const vis=c.l.map((s,k)=>k).filter(k=>!c.off.has(k));if(!vis.length)return "All lines hidden.";
 const k=vis.find(k=>/^(P95|5xx|high|active)/.test(c.l[k].n))??vis[0],d=c.l[k].d.slice(a,b+1),s=d.filter(v=>v!=null).sort((x,y)=>x-y),nm=c.l[k].n,u=c.u?" "+c.u:"";
 if(!s.length)return `${nm}: no data in this range.`;const med=s[s.length>>1],max=s[s.length-1];
 if(max-s[0]<=Math.max(med*.15,.001))return `${nm} steady around ${f(med)}${u}.`;
 let x=`${nm} peaked at ${f(max)}${u} at ${t(a+d.indexOf(max))}; typical ${f(med)}${u}`;if(c.lim){const m=d.filter(v=>v!=null&&v>=c.lim).length;if(m)x+=`; at or above limit in ${m} interval(s)`}return x+"."}
function draw(c){c.one.textContent=one(c);const W=c.svg.clientWidth||320,H=150,L=40;c.W=W;c.L=L;
 let m=Math.max(1e-9,...c.l.filter((s,k)=>!c.off.has(k)).flatMap(s=>s.d.slice(a,b+1).filter(v=>v!=null)));if(c.lim&&m>c.lim*.6)m=Math.max(m,c.lim);m*=1.1;
 const x=i=>L+(i-a)/Math.max(1,b-a)*(W-L-6),y=v=>6+(H-24)*(1-v/m);c.x=x;let h="";
 for(let k=0;k<4;k++){const v=m*k/3;h+=`<line class="g" x1="${L}" x2="${W-6}" y1="${y(v)}" y2="${y(v)}"/><text x="${L-4}" y="${y(v)+3}" text-anchor="end">${f(v)}</text>`}
 [a,Math.round((a+b)/2),b].forEach((i,k)=>h+=`<text x="${x(i)}" y="${H-4}" text-anchor="${["start","middle","end"][k]}">${esc(t(i))}</text>`);
 if(c.lim&&c.lim<=m)h+=`<line x1="${L}" x2="${W-6}" y1="${y(c.lim)}" y2="${y(c.lim)}" stroke="#dc2626" stroke-dasharray="4 3"/>`;
 c.l.forEach((s,k)=>{if(c.off.has(k))return;let p="",pen="M";for(let i=a;i<=b;i++){const v=s.d[i];if(v==null){pen="M";continue}p+=pen+x(i)+" "+y(v);if((i===a||s.d[i-1]==null)&&(i===b||s.d[i+1]==null))p+="h2";pen="L"}h+=`<path fill="none" stroke="${COL[k%8]}" stroke-width="1.6" d="${p}"/>`});
 c.svg.setAttribute("viewBox",`0 0 ${W} ${H}`);c.svg.innerHTML=h+`<line class="cur" y1="6" y2="${H-18}" stroke="#475569" visibility="hidden"/><rect class="sel" y="6" height="${H-24}" width="0" fill="#2563eb" opacity=".15"/>`}
function events(c){let from=null;const at=e=>{const r=c.svg.getBoundingClientRect();return Math.max(a,Math.min(b,Math.round(a+(e.clientX-r.left-c.L)/(c.W-c.L-6)*(b-a))))};
 c.svg.onpointerdown=e=>{from=at(e);c.svg.setPointerCapture(e.pointerId)};
 c.svg.onpointermove=e=>{const i=at(e);charts.forEach(o=>{const l=o.svg.querySelector(".cur");l.setAttribute("x1",o.x(i));l.setAttribute("x2",o.x(i));l.setAttribute("visibility","visible")});
  tip.style.display="block";tip.innerHTML=`<b>${esc(t(i))}</b><br>`+c.l.map((s,k)=>c.off.has(k)?"":`${esc(s.n)}: ${f(s.d[i])} ${esc(c.u)}<br>`).join("");tip.style.left=Math.min(e.clientX+12,innerWidth-170)+"px";tip.style.top=e.clientY+12+"px";
  if(from!==null){const s=c.svg.querySelector(".sel");s.setAttribute("x",c.x(Math.min(from,i)));s.setAttribute("width",Math.abs(c.x(i)-c.x(from)))}};
 c.svg.onpointerup=e=>{const i=at(e);if(from!==null&&Math.abs(i-from)>1){[a,b]=[Math.min(from,i),Math.max(from,i)];all()}from=null};
 c.svg.onpointerleave=()=>{tip.style.display="none";charts.forEach(o=>o.svg.querySelector(".cur").setAttribute("visibility","hidden"))}}
function options(id,label,i){$(id).innerHTML=`<option value="">${label}</option>`+[...new Set(D.logs.rows.map(r=>String(r[i])).filter(Boolean))].sort().map(v=>`<option>${esc(v)}</option>`).join("")}
options("ls","All services",0);options("lv","All severities",1);options("lc","All statuses",2);
function logs(){const q=$("lq").value.toLowerCase();let total=0;
 const rows=D.logs.rows.map(r=>{const ix=Object.keys(r[5]).map(Number).filter(i=>i>=a&&i<=b);return{r,ix,n:ix.reduce((s,i)=>s+r[5][i],0)}}).filter(o=>o.n&&(!$("ls").value||o.r[0]===$("ls").value)&&(!$("lv").value||o.r[1]===$("lv").value)&&(!$("lc").value||String(o.r[2])===$("lc").value)&&(o.r[3]+" "+o.r[4]).toLowerCase().includes(q)).sort((x,y)=>y.n-x.n);
 rows.forEach(o=>total+=o.n);$("ln").textContent=D.logs.enabled?`${total.toLocaleString("en-US")} failures or entries, ${t(a)} to ${t(b)}`:"Logs are turned off.";
 $("lt").innerHTML="<tr><th>Service</th><th>Severity</th><th>Status</th><th>Request</th><th>Message</th><th>Count</th><th>First</th><th>Last</th></tr>"+(rows.slice(0,100).map(o=>`<tr>${[0,1,2,3,4].map(i=>`<td>${esc(o.r[i])}</td>`).join("")}<td>${f(o.n)}</td><td>${esc(t(Math.min(...o.ix)))}</td><td>${esc(t(Math.max(...o.ix)))}</td></tr>`).join("")||'<tr><td colspan="8">No matching log entries.</td></tr>')}
["ls","lc","lv","lq"].forEach(i=>$(i).oninput=logs);$("lnotes").innerHTML=D.logs.notes.map(esc).join("<br>");
$("top").innerHTML=[...new Set([5,10,D.top,20])].sort((x,y)=>x-y).filter(n=>n<=D.top).concat(D.top<5?[D.top]:[]).map(n=>`<option ${n===D.top?"selected":""}>${n}</option>`).join("");
$("src").textContent="From "+D.source+" for the whole database. Click a query for its plan.";$("qnotes").innerHTML=D.qnotes.map(esc).join("<br>");
const node=p=>`<li><div class="node${p.f?" hot":""}"><b>${esc(p.o)}</b>${esc(p.i)}${p.f?`<em>${p.f}</em>`:""}</div>${p.k.length?`<ul>${p.k.map(node).join("")}</ul>`:""}</li>`;
let open=new Set();
function table(){const key=$("sort").value,rows=D.queries.map((q,i)=>[q,i]).sort((x,y)=>y[0][key]-x[0][key]).slice(0,+$("top").value);
 $("tb").innerHTML="<tr><th>#</th><th>Query</th><th>Total CPU (s)</th><th>CPU share</th><th>Runs</th><th>Avg latency (ms)</th><th>Rows scanned</th><th>Rows returned</th></tr>"+(rows.map(([q,i],n)=>`<tr class="r" data-i="${i}"><td>${open.has(i)?"▾":"▸"} ${n+1}</td><td><code>${esc(q.name)}</code></td><td>${f(q.cpu)}</td><td>${q.share==null?"–":f(q.share)+"%"}</td><td>${f(q.runs)}</td><td>${f(q.lat)}</td><td>${f(q.scan)}</td><td>${f(q.ret)}</td></tr>`+(open.has(i)?`<tr class="d"><td colspan="8"><div class="det"><div><b>SQL</b><pre>${esc(q.sql)}</pre>${q.indexes.length?`<b>Existing indexes</b><pre>${esc(q.indexes.join("\n"))}</pre>`:""}</div><div><b>Explain plan (estimated, not measured)</b>${q.plan?`<div class="tree"><ul>${node(q.plan)}</ul></div>`:`<p>${esc(q.note)}</p>`}</div><div><b>Suggestions</b>${q.tips.map(x=>`<p>• ${esc(x)}</p>`).join("")}${q.ddl.map(x=>`<pre>${esc(x)}</pre>`).join("")}</div></div></td></tr>`:"")).join("")||'<tr><td colspan="8">No queries recorded.</td></tr>');
 document.querySelectorAll("tr.r").forEach(r=>r.onclick=()=>{const i=+r.dataset.i;open.has(i)?open.delete(i):open.add(i);table()})}
$("top").onchange=$("sort").onchange=table;
function all(){charts.forEach(draw);logs()}
simple("at",D.access,"");{const n=D.access.filter(r=>r.Status==="Skipped").length;$("acc").open=n>0;$("acc").querySelector("summary").textContent=n?`Access: ${n} item(s) skipped`:"Access: all checks passed";}
document.querySelectorAll("section[data-s]").forEach(e=>{e.hidden=!D.show[e.dataset.s]});
for(const l of [...$("nav").querySelectorAll("a")]){const x=document.getElementById(l.getAttribute("href").slice(1));if(!x||x.closest("[hidden]"))l.remove()}
$("reset").onclick=()=>{a=0;b=N-1;all()};table();all();addEventListener("resize",all);
</script></body></html>'''


def render(data):
    safe = json.dumps(data, allow_nan=False).replace("<", "\\u003c")
    return PAGE.replace("__DATA__", safe)


# ---------- main ----------
def main():
    cfg = load_settings()
    try:
        zone = ZoneInfo(cfg["timezone"])
    except Exception:
        sys.exit(f"Time zone {cfg['timezone']} is not available. On Windows run: pip install tzdata")
    try:
        start, end = time_window(cfg, zone)
    except ValueError as error:
        sys.exit(f"Invalid time: {error}")

    google = Google(cfg)
    instance, database = {}, {}
    base = f"{SPANNER}projects/{cfg['project']}/instances/{cfg['spanner_instance']}"

    results = []  # (section, ok, reason)

    def check(section, action, hint):
        try:
            action()
        except Exception as error:
            reason = f"{str(error).splitlines()[0]}  ->  {hint}"
            print(f"  SKIP  {section}  ({reason})")
            results.append((section, False, reason))
            return False
        print(f"  PASS  {section}")
        results.append((section, True, ""))
        return True

    def probe(table):
        return lambda: google.sql(f"SELECT 1 FROM {table} LIMIT 1")

    print(f"Checking access to project {cfg['project']} (read-only)")
    if not check("gcloud login", google.login, "run: gcloud auth login"):
        print("\nNot signed in. Nothing was read and no report was created.")
        return 2

    access = dict.fromkeys(["monitoring", "logs", "queries", "query_totals", "indexes", "locks", "txns"], False)
    access["monitoring"] = check("Graphs (Cloud Monitoring)", lambda: google.series(
        start, end, 'metric.type="run.googleapis.com/request_count"', "ALIGN_RATE", "REDUCE_SUM", None, 3600),
        "need roles/monitoring.viewer")
    allowed = [s for s in cfg["services"] if check("Scaling settings: " + s, lambda: google.call(
        f"{RUN}projects/{cfg['project']}/locations/{cfg['region']}/services/{s}"), "need roles/run.viewer")]
    if cfg["logs"]["enabled"]:
        access["logs"] = check("Logs (Cloud Logging)", lambda: google.call(LOGGING, "POST", {
            "resourceNames": [f"projects/{cfg['project']}"], "pageSize": 1,
            "filter": log_filter(cfg, cfg["services"][0], start, end)}), "need roles/logging.viewer")
    check("Spanner instance type", lambda: instance.update(google.call(base)), "need roles/spanner.viewer")
    try:
        database.update(google.call(f"{base}/databases/{cfg['database']}"))
    except Exception:
        pass  # the SELECT checks below decide what can be read
    if database.get("databaseDialect") == "POSTGRESQL":
        print("  SKIP  Spanner SQL sections (PostgreSQL-dialect databases are not supported)")
        results.append(("Spanner SQL sections", False, "PostgreSQL-dialect databases are not supported"))
    else:
        suffix = stats_table(start)[0]
        hint = "need roles/spanner.databaseReader"
        access["queries"] = check("Top queries and plans", probe("SPANNER_SYS.QUERY_STATS_TOP_" + suffix), hint)
        if access["queries"]:
            access["query_totals"] = check("Query CPU share", probe("SPANNER_SYS.QUERY_STATS_TOTAL_" + suffix), hint)
            access["indexes"] = check("Existing index list", probe("INFORMATION_SCHEMA.INDEX_COLUMNS"), hint)
        access["locks"] = check("Lock waits", probe("SPANNER_SYS.LOCK_STATS_TOP_" + suffix), hint)
        access["txns"] = check("Transactions", probe("SPANNER_SYS.TXN_STATS_TOP_" + suffix), hint)

    skipped = [r for r in results if not r[1]]
    nothing = not (allowed or any(access[k] for k in ("monitoring", "logs", "queries", "locks", "txns")))
    if cfg["check_only"] or nothing:
        google.close()
        if cfg["check_only"]:
            print(f"\nCheck finished: {len(skipped)} item(s) would be skipped. No report was created.")
        else:
            print("\nNo section is accessible. No report was created.")
        return 2 if skipped or nothing else 0

    print(f"\nReading {iso(start)} to {iso(end)}")
    try:
        services = read_services(google, cfg, allowed)
        groups, ends, step = read_charts(google, cfg, services, start, end, access["monitoring"])
        logs = read_logs(google, {**cfg, "logs": {**cfg["logs"], "enabled": access["logs"]}}, start, ends, step)
        queries = read_queries(google, cfg, start, end, access)
        locks = read_locks(google, start, end, access)
    finally:
        google.close()

    multi_day = (end - start) > timedelta(hours=24)

    def label(seconds, pattern):
        return datetime.fromtimestamp(seconds, zone).strftime(pattern)

    data = {
        "env": cfg["env"],
        "window": f"{cfg['project']} · {cfg['region']} · {label(start.timestamp(), '%b %d, %Y %I:%M %p')} to "
                  f"{label(end.timestamp(), '%b %d, %Y %I:%M %p %Z')} · {step // 60}-minute points",
        "times": [label(t - step, "%m/%d %H:%M" if multi_day else "%H:%M") for t in ends],
        "groups": groups, "config": [r for s in services.values() for r in s["rows"]], "logs": logs,
        "top": int(cfg["top"]), "queries": queries["rows"], "source": queries["source"],
        "qnotes": queries["notes"] + locks["notes"], "locks": locks["locks"], "txns": locks["txns"],
        "recs": recommend(cfg, instance, groups, queries, locks)
                if access["monitoring"] or access["queries"] or access["locks"] or access["txns"] else [],
        "access": [{"Section": s, "Status": "Included" if ok else "Skipped", "Reason": why} for s, ok, why in results],
        "show": {"rec": bool(access["monitoring"] or access["queries"] or access["locks"] or access["txns"]),
                 "cfg": bool(allowed), "logs": access["logs"], "db": access["queries"],
                 "locks": access["locks"], "txns": access["txns"]},
    }
    with open(cfg["output"], "w", encoding="utf-8") as report:
        report.write(render(data))
    print(f"\nReport written: {cfg['output']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
