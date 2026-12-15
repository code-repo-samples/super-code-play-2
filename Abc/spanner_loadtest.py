#!/usr/bin/env python3
"""Config-driven Cloud Spanner load tester with weighted query mix and HTML/JSON/CSV report.

Install: pip install google-cloud-spanner google-cloud-monitoring pyyaml psutil
Usage:
  python spanner_loadtest.py -c config.yaml
  python spanner_loadtest.py -c config.yaml --dry-run        # validate + preview params, no Spanner calls
  python spanner_loadtest.py -c config.yaml --threads 32 --duration 120
Emulator: export SPANNER_EMULATOR_HOST=localhost:9010
"""
import argparse, csv, html, itertools, json, math, os, random, re, sys, threading, time, uuid
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import yaml

# ---------------------------------------------------------------- params ----
_seq = itertools.count(1)
GEN_RE = re.compile(r"^\$(\w+)(?:\((.*)\))?$")
LETTERS = "abcdefghijklmnopqrstuvwxyz"


def gen_value(tok, rng):
    m = GEN_RE.match(tok)
    if not m:
        return tok
    name, args = m.group(1), m.group(2) or ""
    a = [x.strip() for x in args.split(",")] if args else []
    if name == "uuid": return str(uuid.UUID(int=rng.getrandbits(128), version=4))
    if name == "now": return datetime.now(timezone.utc)
    if name == "today": return date.today()
    if name == "seq": return next(_seq)
    if name == "int": return rng.randint(int(a[0]), int(a[1]))
    if name == "float": return rng.uniform(float(a[0]), float(a[1]))
    if name == "str": return "".join(rng.choice(LETTERS) for _ in range(int(a[0]) if a else 10))
    if name == "choice": return rng.choice(args.split("|"))
    if name == "null": return None
    return tok  # unknown -> literal


def coerce(v, t):
    if v is None or t in (None, "STRING", "BYTES") or not isinstance(v, str):
        return v
    if v == "" or v.upper() == "NULL":
        return None
    if t == "INT64": return int(v)
    if t == "FLOAT64": return float(v)
    if t == "BOOL": return v.strip().lower() in ("1", "true", "t", "yes", "y")
    if t == "DATE": return date.fromisoformat(v)
    if t == "TIMESTAMP":
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    if t == "NUMERIC": return Decimal(v)
    return v


def split_sql(text):
    text = "\n".join(l for l in text.splitlines() if not l.strip().startswith("--"))
    return [s.strip() for s in text.split(";") if s.strip()]


class Query:
    def __init__(self, cfg, base, idx, type_map):
        self.name = cfg.get("name") or f"query_{idx + 1}"
        if "sql_file" in cfg:
            with open(os.path.join(base, cfg["sql_file"])) as f:
                text = f.read()
        else:
            text = cfg["sql"]
        self.stmts = split_sql(text)
        if not self.stmts:
            sys.exit(f"[{self.name}] no SQL found")
        first = self.stmts[0].split()[0].upper()
        self.kind = cfg.get("type") or ("read" if first in ("SELECT", "WITH", "FROM", "(") else "write")
        if self.kind == "read" and len(self.stmts) > 1:
            sys.exit(f"[{self.name}] read queries must be a single statement")
        self.weight = float(cfg.get("weight", 1))
        self.type_names = {k: v.upper() for k, v in (cfg.get("param_types") or {}).items()}
        self.type_objs = {k: type_map[v] for k, v in self.type_names.items()}
        self.rows = self._load_rows(cfg, base)
        self.sequential = cfg.get("param_mode", "random") == "sequential"
        self.counter = itertools.count()
        self.refs = [set(re.findall(r"@(\w+)", s)) for s in self.stmts]

    @staticmethod
    def _load_rows(cfg, base):
        if "params_file" in cfg:
            p = os.path.join(base, cfg["params_file"])
            if p.endswith(".json"):
                with open(p) as f:
                    return json.load(f)
            with open(p, newline="") as f:
                return list(csv.DictReader(f))
        p = cfg.get("params")
        if isinstance(p, dict): return [p]
        return p or [{}]

    def next_params(self, rng):
        row = self.rows[next(self.counter) % len(self.rows)] if self.sequential else rng.choice(self.rows)
        out = {}
        for k, v in row.items():
            if isinstance(v, str) and v.startswith("$"):
                v = gen_value(v, rng)
            out[k] = coerce(v, self.type_names.get(k))
        return out


class Picker:
    def __init__(self, queries, mode):
        self.q, self.mode = queries, mode
        self.w = [q.weight for q in queries]
        self.c = itertools.count()

    def next(self, rng):
        if self.mode == "sequential": i = next(self.c) % len(self.q); return i, self.q[i]
        i = rng.choices(range(len(self.q)), weights=None if self.mode == "equal" else self.w)[0]
        return i, self.q[i]


class Pacer:
    def __init__(self, qps):
        self.iv = 1.0 / qps if qps and qps > 0 else 0
        self.nxt = time.perf_counter()
        self.lock = threading.Lock()

    def wait(self):
        if not self.iv: return
        with self.lock:
            slot = self.nxt
            self.nxt = max(self.nxt, time.perf_counter() - 1) + self.iv
        d = slot - time.perf_counter()
        if d > 0: time.sleep(d)

# ---------------------------------------------------------------- stats -----
def pct(sorted_vals, p):
    if not sorted_vals: return 0.0
    return sorted_vals[min(len(sorted_vals) - 1, max(0, math.ceil(p / 100 * len(sorted_vals)) - 1))]


def stats(recs, dur):
    ok = sorted(r[2] for r in recs if r[3] is None)
    errs = Counter(r[3] for r in recs if r[3])
    n = len(recs)
    return {
        "requests": n, "success": len(ok), "errors": n - len(ok),
        "error_rate_pct": round(100 * (n - len(ok)) / n, 3) if n else 0,
        "qps": round(n / dur, 2) if dur else 0,
        "avg_ms": round(sum(ok) / len(ok), 2) if ok else 0,
        "min_ms": round(ok[0], 2) if ok else 0,
        "p50_ms": round(pct(ok, 50), 2), "p90_ms": round(pct(ok, 90), 2),
        "p95_ms": round(pct(ok, 95), 2), "p99_ms": round(pct(ok, 99), 2),
        "max_ms": round(ok[-1], 2) if ok else 0,
        "avg_rows": round(sum(r[4] for r in recs) / n, 2) if n else 0,
        "top_errors": errs.most_common(5),
    }

# ---------------------------------------------------------------- spanner ---
TYPE_NAMES = ("INT64", "STRING", "FLOAT64", "BOOL", "BYTES", "DATE", "TIMESTAMP", "NUMERIC", "JSON")


def connect(cfg, threads):
    from google.cloud import spanner
    sp = cfg["spanner"]
    client = spanner.Client(project=sp.get("project"))
    inst = client.instance(sp["instance"])
    db = inst.database(sp["database"], pool=spanner.PingingPool(size=threads, default_timeout=10, ping_interval=300))
    return client, inst, db


def instance_info(inst, db):
    info = {"instance": inst.instance_id}
    try:
        inst.reload()
        pu = inst.processing_units or (inst.node_count or 0) * 1000
        info.update(display_name=inst.display_name, config=(inst.configuration_name or "").split("/")[-1],
                    processing_units=pu, nodes=round(pu / 1000, 2))
    except Exception as e:  # noqa
        info["error"] = f"{type(e).__name__}: {str(e)[:150]}"
    try: info["dialect"] = str(db.database_dialect).split(".")[-1]
    except Exception: pass
    return info


class _Rollback(Exception):
    pass


def capture_plans(db, queries, seed):
    """Explain plan captured ONCE per statement. Reads: PROFILE (executes once, gives stats).
    Writes: PLAN inside a transaction that is always rolled back (nothing is written)."""
    from google.cloud.spanner_v1 import ExecuteSqlRequest
    from google.protobuf.json_format import MessageToDict
    QM = ExecuteSqlRequest.QueryMode
    rng, out = random.Random(seed), {}

    def to_dict(rs):
        s = rs.stats
        return MessageToDict(getattr(s, "_pb", s))

    for q in queries:
        p, plans = q.next_params(rng), []
        for s, refs in zip(q.stmts, q.refs):
            kw = {k: p[k] for k in refs if k in p}
            ty = {k: q.type_objs[k] for k in kw if k in q.type_objs}
            try:
                if q.kind == "read":
                    with db.snapshot() as snap:
                        rs = snap.execute_sql(s, params=kw, param_types=ty, query_mode=QM.PROFILE)
                        list(rs)
                        d = to_dict(rs)
                else:
                    holder = {}

                    def txn(tx, s=s, kw=kw, ty=ty):
                        rs = tx.execute_sql(s, params=kw, param_types=ty, query_mode=QM.PLAN)
                        list(rs)
                        holder["d"] = to_dict(rs)
                        raise _Rollback()
                    try: db.run_in_transaction(txn)
                    except _Rollback: pass
                    d = holder.get("d", {})
                plans.append({"sql": s, "mode": "PROFILE" if q.kind == "read" else "PLAN",
                              "plan": d.get("queryPlan"), "stats": d.get("queryStats")})
            except Exception as e:  # noqa
                plans.append({"sql": s, "error": f"{type(e).__name__}: {str(e)[:300]}"})
        out[q.name] = plans
    return out


def render_plan(plan):
    nodes = (plan or {}).get("planNodes", [])
    if not nodes: return "(no plan returned)"
    lines = []

    def sv(ex, k):
        v = ex.get(k)
        return f"{v.get('total')}{(' ' + v['unit']) if v.get('unit') else ''}" if isinstance(v, dict) and "total" in v else None

    def walk(i, depth, seen=()):
        if i in seen or i >= len(nodes): return
        n = nodes[i]
        if n.get("kind") == "SCALAR": return
        md, ex = n.get("metadata") or {}, n.get("executionStats") or {}
        extra = [f"{k}={md[k]}" for k in ("call_type", "iterator_type", "scan_type", "scan_target", "join_type", "index") if k in md]
        st = [f"{lab}={sv(ex, k)}" for lab, k in (("rows", "rows"), ("latency", "latency"), ("cpu", "cpu_time")) if sv(ex, k)]
        lines.append("  " * depth + n.get("displayName", "?") + (f"  [{', '.join(extra)}]" if extra else "")
                     + (f"  ({', '.join(st)})" if st else ""))
        for cl in n.get("childLinks", []):
            walk(cl.get("childIndex", 0), depth + 1, seen + (i,))
    walk(0, 0)
    return "\n".join(lines)

# ---------------------------------------------------------------- monitoring -
DEFAULT_METRICS = [
    {"title": "CPU utilization by priority", "metric": "instance/cpu/utilization_by_priority", "aligner": "ALIGN_MEAN", "scale": 100, "unit": "%"},
    {"title": "CPU smoothed utilization", "metric": "instance/cpu/smoothed_utilization", "aligner": "ALIGN_MEAN", "scale": 100, "unit": "%"},
    {"title": "Storage utilization", "metric": "instance/storage/utilization", "aligner": "ALIGN_MEAN", "scale": 100, "unit": "%"},
    {"title": "API request latency p50", "metric": "api/request_latencies", "aligner": "ALIGN_PERCENTILE_50", "scale": 1000, "unit": " ms"},
    {"title": "API request latency p99", "metric": "api/request_latencies", "aligner": "ALIGN_PERCENTILE_99", "scale": 1000, "unit": " ms"},
]


def fetch_monitoring(project, instance_id, t_from, t_to, metrics):
    from google.cloud import monitoring_v3
    mc = monitoring_v3.MetricServiceClient()
    interval = monitoring_v3.TimeInterval({"start_time": t_from, "end_time": t_to})
    out = []
    for m in metrics:
        entry = {"title": m["title"], "unit": m.get("unit", ""), "series": []}
        try:
            agg = monitoring_v3.Aggregation({
                "alignment_period": {"seconds": 60},
                "per_series_aligner": getattr(monitoring_v3.Aggregation.Aligner, m.get("aligner", "ALIGN_MEAN"))})
            flt = f'metric.type="spanner.googleapis.com/{m["metric"]}" AND resource.labels.instance_id="{instance_id}"'
            for ts in mc.list_time_series(request={
                    "name": f"projects/{project}", "filter": flt, "interval": interval, "aggregation": agg,
                    "view": monitoring_v3.ListTimeSeriesRequest.TimeSeriesView.FULL}):
                label = ", ".join(f"{k}={v}" for k, v in sorted(dict(ts.metric.labels).items())) or "all"
                pts = sorted((p.interval.end_time.timestamp(), (p.value.double_value or p.value.int64_value) * m.get("scale", 1))
                             for p in ts.points)
                entry["series"].append({"label": label, "points": pts})
        except Exception as e:  # noqa
            entry["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        out.append(entry)
    return out


SERVER_STATS_SQL = """
SELECT text, SUM(execution_count) AS execs,
  SUM(avg_latency_seconds * execution_count) / SUM(execution_count) AS lat,
  SUM(avg_cpu_seconds * execution_count) / SUM(execution_count) AS cpu,
  SUM(avg_rows * execution_count) / SUM(execution_count) AS rows_ret,
  SUM(avg_rows_scanned * execution_count) / SUM(execution_count) AS rows_scanned,
  SUM(avg_bytes * execution_count) / SUM(execution_count) AS bytes
FROM SPANNER_SYS.QUERY_STATS_TOP_MINUTE
WHERE interval_end >= @start
GROUP BY text"""


def fetch_server_stats(db, queries, since_dt):
    """Server-side per-statement stats from SPANNER_SYS (GoogleSQL dialect; best effort, top queries only)."""
    from google.cloud.spanner_v1 import param_types as pt
    with db.snapshot() as snap:
        rows = list(snap.execute_sql(SERVER_STATS_SQL, params={"start": since_dt}, param_types={"start": pt.TIMESTAMP}))
    norm = lambda s: " ".join(s.split())
    idx = {norm(r[0]): r for r in rows}
    out = {}
    for q in queries:
        for i, s in enumerate(q.stmts):
            key = q.name if len(q.stmts) == 1 else f"{q.name}#{i + 1}"
            n = norm(s)
            r = idx.get(n) or next((v for t, v in idx.items() if t.startswith(n) or n.startswith(t)), None)
            out[key] = None if not r else {
                "executions": int(r[1] or 0), "avg_latency_ms": round((r[2] or 0) * 1000, 3),
                "avg_cpu_ms": round((r[3] or 0) * 1000, 3), "avg_rows": round(r[4] or 0, 2),
                "avg_rows_scanned": round(r[5] or 0, 2), "avg_bytes": round(r[6] or 0, 1)}
    return out

# ---------------------------------------------------------------- run -------
def start_sampler(t0, stop):
    try:
        import psutil
    except ImportError:
        print("(tip: pip install psutil to record load-generator CPU/memory)")
        return []
    samples, proc = [], psutil.Process()
    proc.cpu_percent(None); psutil.cpu_percent(None)

    def loop():
        while not stop.wait(1.0):
            samples.append((time.perf_counter() - t0, proc.cpu_percent(None), psutil.cpu_percent(None),
                            proc.memory_info().rss / 1048576))
    threading.Thread(target=loop, daemon=True).start()
    return samples


def run_load(db, cfg, queries, args):
    load, sp = cfg.get("load", {}), cfg["spanner"]
    threads = args.threads or load.get("threads", 8)
    warm = load.get("warmup_sec", 0)
    duration = args.duration or load.get("duration_sec")
    total = load.get("total_requests")
    if not duration and not total: duration = 60
    ramp, seed = load.get("ramp_up_sec", 0), load.get("seed", int(time.time()))
    snap_kw = {"max_staleness": timedelta(seconds=sp["staleness_sec"])} if sp.get("staleness_sec") else {}
    picker = Picker(queries, load.get("mode", "weighted"))
    pacer = Pacer(args.qps if args.qps is not None else load.get("target_qps", 0))
    stop, lock, issued = threading.Event(), threading.Lock(), [0]
    results = [[] for _ in range(threads)]
    t0 = time.perf_counter()
    start_dt = datetime.now(timezone.utc)
    sampler_stop = threading.Event()
    client_res = start_sampler(t0, sampler_stop)

    def exec_query(q, p):
        if q.kind == "read":
            kw = {k: p[k] for k in q.refs[0] if k in p}
            with db.snapshot(**snap_kw) as snap:
                res = snap.execute_sql(q.stmts[0], params=kw, param_types={k: q.type_objs[k] for k in kw if k in q.type_objs})
                return sum(1 for _ in res)

        def txn(tx):
            n = 0
            for s, refs in zip(q.stmts, q.refs):
                kw = {k: p[k] for k in refs if k in p}
                n += tx.execute_update(s, params=kw, param_types={k: q.type_objs[k] for k in kw if k in q.type_objs})
            return n
        return db.run_in_transaction(txn)

    def worker(wid):
        rng = random.Random(seed + wid)
        if ramp and threads > 1 and stop.wait(ramp * wid / threads): return
        while not stop.is_set():
            t_off = time.perf_counter() - t0
            if total:
                with lock:
                    if t_off >= warm:
                        if issued[0] >= total: stop.set(); return
                        issued[0] += 1
            pacer.wait()
            qi, q = picker.next(rng)
            s = time.perf_counter()
            err, rows = None, 0
            try:
                rows = exec_query(q, q.next_params(rng)) or 0
            except Exception as e:  # noqa
                err = f"{type(e).__name__}: {str(e).splitlines()[0][:120]}"
            results[wid].append((qi, t_off, (time.perf_counter() - s) * 1000, err, rows))

    ths = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(threads)]
    print(f"Running: threads={threads} mode={picker.mode} warmup={warm}s "
          f"{'duration=%ss' % duration if duration else 'requests=%s' % total}")
    for t in ths: t.start()
    deadline = t0 + warm + duration if duration else None
    try:
        last = 0
        while not stop.is_set() and any(t.is_alive() for t in ths):
            time.sleep(0.5)
            now = time.perf_counter()
            if deadline and now >= deadline: break
            if now - last >= 5:
                last = now
                print(f"  t={now - t0:6.1f}s requests={sum(len(r) for r in results)}", flush=True)
    except KeyboardInterrupt:
        print("Interrupted, building report...")
    stop.set(); sampler_stop.set()
    for t in ths: t.join(timeout=15)
    end = time.perf_counter() - t0
    recs = [r for w in results for r in w if r[1] >= warm]
    return {"recs": recs, "dur": max(end - warm, 0.001), "threads": threads, "seed": seed, "warm": warm,
            "start_dt": start_dt, "end_dt": datetime.now(timezone.utc), "client_res": client_res}

# ---------------------------------------------------------------- report ----
esc = lambda x: html.escape(str(x))
PAL = ["#2563eb", "#dc2626", "#16a34a", "#d97706", "#7c3aed", "#0891b2"]


def svg_multi(title, series, unit="", end_label="s"):
    series = [(l, ys) for l, ys in series if ys]
    if not series: return ""
    w, h, p = 760, 170, 34
    ymax = max(max(ys) for _, ys in series) or 1
    n = max(len(ys) for _, ys in series)
    lines, legend = [], []
    for i, (l, ys) in enumerate(series):
        c = PAL[i % len(PAL)]
        pts = " ".join(f"{p + j * (w - 2 * p) / max(n - 1, 1):.1f},{h - p - (y / ymax) * (h - 2 * p):.1f}" for j, y in enumerate(ys))
        lines.append(f"<polyline fill='none' stroke='{c}' stroke-width='2' points='{pts}'/>")
        legend.append(f"<span style='color:{c}'>&#9632;</span> {esc(l)}")
    return (f"<h3>{esc(title)}</h3><div class=lg>{' &nbsp; '.join(legend)}</div>"
            f"<svg viewBox='0 0 {w} {h}' width='100%'><rect x='{p}' y='{p // 2}' width='{w - 2 * p}' height='{h - p - p // 2}' fill='none' stroke='#999' stroke-opacity='.4'/>"
            f"{''.join(lines)}<text x='4' y='{p // 2 + 8}' font-size='11'>{ymax:.1f}{unit}</text>"
            f"<text x='4' y='{h - p}' font-size='11'>0</text><text x='{w - p}' y='{h - 8}' font-size='11' text-anchor='end'>{n} {end_label}</text></svg>")


def tbl(headers, rows):
    return ("<div style='overflow-x:auto'><table><tr>" + "".join(f"<th>{esc(h)}</th>" for h in headers) + "</tr>"
            + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table></div>")


def summarize(vals):
    return {"avg": round(sum(vals) / len(vals), 2), "max": round(max(vals), 2), "min": round(min(vals), 2), "samples": len(vals)} if vals else {}


def build_report(cfg, queries, ctx, outdir):
    rcfg = cfg.get("report", {})
    recs, dur, warm = ctx["recs"], ctx["dur"], ctx["warm"]
    info, plans, mon, srv = ctx.get("info", {}), ctx.get("plans") or {}, ctx.get("monitoring") or [], ctx.get("server_stats") or {}
    per = {q.name: {"type": q.kind, "weight": q.weight, **stats([r for r in recs if r[0] == i], dur)} for i, q in enumerate(queries)}
    overall = stats(recs, dur)
    buckets = defaultdict(list)
    for r in recs: buckets[int(r[1] - warm)].append(r)
    secs = range(0, (max(buckets) if buckets else 0) + 1)
    thr = [len(buckets.get(s, [])) for s in secs]
    p95 = [pct(sorted(r[2] for r in buckets.get(s, []) if not r[3]), 95) for s in secs]

    # monitoring summaries limited to the measured window
    m_from = (ctx["start_dt"] + timedelta(seconds=warm)).timestamp()
    mon_rows, mon_charts, mon_json = [], [], []
    for m in mon:
        if m.get("error"):
            mon_rows.append([esc(m["title"]), f"<i>{esc(m['error'])}</i>", "", "", "", ""]); continue
        ser = []
        for s in m["series"]:
            pts = [v for t, v in s["points"] if t >= m_from]
            if pts: ser.append((s["label"], pts))
        ser.sort(key=lambda x: -max(x[1]))
        for lab, pts in ser:
            sm = summarize(pts)
            mon_rows.append([esc(m["title"]), esc(lab), f"{sm['avg']}{esc(m['unit'])}", f"{sm['max']}{esc(m['unit'])}", f"{sm['min']}{esc(m['unit'])}", sm["samples"]])
            mon_json.append({"metric": m["title"], "series": lab, **sm})
        if not ser: mon_rows.append([esc(m["title"]), "<i>no data yet (metrics lag 1-3 min)</i>", "", "", "", ""])
        mon_charts.append(svg_multi(m["title"], ser[:5], m["unit"], "min"))

    cr = ctx.get("client_res") or []
    cr_json = {}
    if cr:
        cr_json = {"process_cpu_pct_max": round(max(c[1] for c in cr), 1), "system_cpu_pct_max": round(max(c[2] for c in cr), 1),
                   "rss_mb_max": round(max(c[3] for c in cr), 1)}

    meta = {"name": rcfg.get("name", "spanner-load-test"), "timestamp": datetime.now().isoformat(timespec="seconds"),
            "database": f"{cfg['spanner'].get('project', '')}/{cfg['spanner']['instance']}/{cfg['spanner']['database']}",
            "threads": ctx["threads"], "mode": cfg.get("load", {}).get("mode", "weighted"),
            "measured_duration_s": round(dur, 2), "seed": ctx["seed"]}
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "results.json"), "w") as f:
        json.dump({"meta": meta, "instance": info, "overall": overall, "queries": per, "plans": plans,
                   "server_stats": srv, "instance_metrics": mon_json, "load_generator": cr_json,
                   "timeseries": {"qps": thr, "p95_ms": p95}}, f, indent=2, default=str)
    cols = ["requests", "success", "errors", "error_rate_pct", "qps", "avg_ms", "min_ms", "p50_ms", "p90_ms", "p95_ms", "p99_ms", "max_ms", "avg_rows"]
    with open(os.path.join(outdir, "summary.csv"), "w", newline="") as f:
        w = csv.writer(f); w.writerow(["query", "type", "weight"] + cols)
        for n, s in per.items(): w.writerow([n, s["type"], s["weight"]] + [s[c] for c in cols])
        w.writerow(["TOTAL", "", ""] + [overall[c] for c in cols])
    if rcfg.get("raw_csv"):
        with open(os.path.join(outdir, "raw.csv"), "w", newline="") as f:
            w = csv.writer(f); w.writerow(["query", "t_offset_s", "latency_ms", "error", "rows"])
            for r in recs: w.writerow([queries[r[0]].name, round(r[1], 3), round(r[2], 3), r[3] or "", r[4]])

    # ---- HTML sections
    tw = sum(q.weight for q in queries) or 1
    q_rows = []
    for i, q in enumerate(queries):
        exp = 100 * q.weight / tw if meta["mode"] == "weighted" else 100 / len(queries)
        act = 100 * per[q.name]["requests"] / overall["requests"] if overall["requests"] else 0
        q_rows.append([i + 1, f"<b>{esc(q.name)}</b>", q.kind, q.weight, f"{exp:.0f}% / {act:.1f}%", len(q.rows),
                       esc(", ".join(f"{k}:{v}" for k, v in q.type_names.items()) or "-"),
                       "".join(f"<pre>{esc(s)}</pre>" for s in q.stmts)])
    plan_html = ""
    for q in queries:
        for k, pl in enumerate(plans.get(q.name, [])):
            plan_html += f"<details open><summary><b>{esc(q.name)}</b>{'' if len(q.stmts) == 1 else f' (statement {k + 1})'} &mdash; {esc(pl.get('mode', ''))}</summary>"
            if pl.get("error"):
                plan_html += f"<p><i>{esc(pl['error'])}</i></p>"
            else:
                plan_html += f"<pre>{esc(render_plan(pl.get('plan')))}</pre>"
                st = pl.get("stats") or {}
                if st:
                    plan_html += tbl(["stat", "value"], [[esc(a), esc(b)] for a, b in st.items()])
            plan_html += "</details>"
    sv_rows = []
    for name, s in srv.items():
        cp = per.get(name.split("#")[0], {})
        if s:
            ratio = round(s["avg_rows_scanned"] / s["avg_rows"], 1) if s["avg_rows"] else "-"
            sv_rows.append([esc(name), s["executions"], s["avg_latency_ms"], s["avg_cpu_ms"], s["avg_rows"], s["avg_rows_scanned"], ratio, s["avg_bytes"], cp.get("p50_ms", "")])
        else:
            sv_rows.append([esc(name), "<i>not in top-query stats</i>", "", "", "", "", "", "", cp.get("p50_ms", "")])
    inst_line = (f"{esc(info.get('instance', ''))} &middot; {esc(info.get('config', ''))} &middot; <b>{info.get('nodes', '?')} node(s)</b> "
                 f"({info.get('processing_units', '?')} PU) &middot; {esc(info.get('dialect', ''))}")

    def prow(n, s, b=False):
        t = "b" if b else "span"
        return [f"<{t}>{esc(n)}</{t}>", s.get("type", "")] + [s[c] for c in cols]
    res_rows = [prow(n, s) for n, s in per.items()] + [prow("TOTAL", overall, True)]
    errs = [(n, e, c) for n, s in per.items() for e, c in s["top_errors"]]
    client_html = ""
    if cr:
        client_html = ("<h2>Load generator (client)</h2><p>Process CPU max <b>%s%%</b> (100%% = one core), system CPU max <b>%s%%</b>, RSS max <b>%s MB</b>. "
                       "If this is saturated, the client &mdash; not Spanner &mdash; is your bottleneck.</p>" % (cr_json["process_cpu_pct_max"], cr_json["system_cpu_pct_max"], cr_json["rss_mb_max"])
                       + svg_multi("Process CPU % / system CPU %", [("process", [c[1] for c in cr]), ("system", [c[2] for c in cr])], "%")
                       + svg_multi("Process memory (MB)", [("rss", [c[3] for c in cr])], " MB"))
    doc = f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>{esc(meta['name'])}</title>
<style>body{{font:14px system-ui;margin:24px;max-width:1150px}}table{{border-collapse:collapse;width:100%;margin:8px 0}}
td,th{{border:1px solid #8884;padding:5px 8px;text-align:right;vertical-align:top}}td:first-child,th:first-child,td:last-child{{text-align:left}}
th{{background:#8882}}pre{{background:#8881;padding:8px;border-radius:6px;overflow-x:auto;margin:4px 0;text-align:left;font-size:12px}}
.k{{display:inline-block;margin:6px 18px 6px 0}}.k b{{display:block;font-size:22px}}svg text{{fill:currentColor}}.lg{{font-size:12px}}
details{{margin:10px 0}}summary{{cursor:pointer}}</style>
<h1>{esc(meta['name'])}</h1>
<p>{meta['timestamp']} &middot; {esc(meta['database'])} &middot; {meta['threads']} client threads &middot; mode: {meta['mode']} &middot; measured {meta['measured_duration_s']}s</p>
<p>Spanner instance: {inst_line}</p>
<div><span class=k><b>{overall['qps']}</b>req/s</span><span class=k><b>{overall['requests']}</b>requests</span>
<span class=k><b>{overall['error_rate_pct']}%</b>errors</span><span class=k><b>{overall['p50_ms']} ms</b>p50</span>
<span class=k><b>{overall['p95_ms']} ms</b>p95</span><span class=k><b>{overall['p99_ms']} ms</b>p99</span></div>
<h2>Queries</h2>{tbl(['#', 'name', 'type', 'weight', 'share expected / actual', 'param rows', 'param types', 'SQL'], q_rows)}
{'<h2>Explain plans (captured once, before the load)</h2><p><small>Reads use PROFILE (executed once); writes use PLAN inside a rolled-back transaction, so nothing is written.</small></p>' + plan_html if plan_html else ''}
<h2>Results per query</h2>{tbl(['query', 'type'] + cols, res_rows)}
<p><small>Latency percentiles use successful requests only (client-observed, includes network + retries).</small></p>
{svg_multi('Throughput (req/s)', [('req/s', thr)])}{svg_multi('p95 latency per second (ms)', [('p95', p95)], ' ms')}
{'<h2>Server-side query stats (SPANNER_SYS)</h2>' + tbl(['statement', 'executions', 'avg latency ms', 'avg CPU ms', 'avg rows', 'avg rows scanned', 'scanned / returned', 'avg bytes', 'client p50 ms'], sv_rows) + '<p><small>Client p50 minus server latency ≈ network + client overhead. A high scanned/returned ratio means the query reads far more than it returns (missing index / poor key).</small></p>' if sv_rows else ''}
{'<h2>Spanner instance metrics (Cloud Monitoring)</h2>' + tbl(['metric', 'series', 'avg', 'max', 'min', 'samples'], mon_rows) + '<p><small>1-minute resolution over the measured window. Google recommends keeping high-priority CPU at or below ~65% for regional instances (45% multi-region). Spanner does not expose memory utilization.</small></p>' + ''.join(mon_charts) if mon else ''}
{client_html}
<h2>Errors</h2>{tbl(['query', 'error', 'count'], [[esc(n), esc(e), c] for n, e, c in errs]) if errs else '<p>None</p>'}"""
    with open(os.path.join(outdir, "report.html"), "w") as f: f.write(doc)

    print(f"\n{'query':24}{'type':7}{'reqs':>9}{'qps':>9}{'avg':>8}{'p50':>8}{'p95':>8}{'p99':>8}{'err%':>7}")
    for n, s in list(per.items()) + [("TOTAL", {**overall, "type": ""})]:
        print(f"{n[:23]:24}{s['type']:7}{s['requests']:>9}{s['qps']:>9}{s['avg_ms']:>8}{s['p50_ms']:>8}{s['p95_ms']:>8}{s['p99_ms']:>8}{s['error_rate_pct']:>7}")
    print(f"\nReport written to {outdir}/ (report.html, results.json, summary.csv)")

# ---------------------------------------------------------------- main ------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-c", "--config", required=True)
    ap.add_argument("--threads", type=int); ap.add_argument("--duration", type=int)
    ap.add_argument("--qps", type=float, help="override load.target_qps")
    ap.add_argument("--out", help="report output dir"); ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-explain", action="store_true"); ap.add_argument("--no-monitoring", action="store_true")
    ap.add_argument("--monitoring-wait", type=int, help="seconds to wait for Cloud Monitoring data after the run")
    args = ap.parse_args()
    with open(args.config) as f: cfg = yaml.safe_load(f)
    base = os.path.dirname(os.path.abspath(args.config))

    if args.dry_run:
        type_map = {k: k for k in TYPE_NAMES}
    else:
        from google.cloud.spanner_v1 import param_types as pt
        type_map = {k: getattr(pt, k) for k in TYPE_NAMES if hasattr(pt, k)}
    queries = [Query(q, base, i, type_map) for i, q in enumerate(cfg["queries"])]
    mode = cfg.get("load", {}).get("mode", "weighted")
    if mode == "weighted" and sum(q.weight for q in queries) <= 0: sys.exit("weights must sum > 0")

    if args.dry_run:
        tw = sum(q.weight for q in queries) or 1
        rng = random.Random(1)
        for q in queries:
            print(f"[{q.kind}] {q.name} weight={q.weight} ({100 * q.weight / tw:.0f}%) rows={len(q.rows)}")
            for s in q.stmts: print("   ", s[:150])
            print("    sample params:", q.next_params(rng))
        return

    rcfg, mcfg = cfg.get("report", {}), cfg.get("monitoring", {})
    threads = args.threads or cfg.get("load", {}).get("threads", 8)
    client, inst, db = connect(cfg, threads)
    info = instance_info(inst, db)
    print(f"Instance: {info.get('instance')} nodes={info.get('nodes')} PU={info.get('processing_units')} config={info.get('config')}")
    plans = None
    if rcfg.get("explain", True) and not args.no_explain:
        print("Capturing explain plans (once)...")
        plans = capture_plans(db, queries, cfg.get("load", {}).get("seed", 1))

    ctx = run_load(db, cfg, queries, args)
    ctx.update(info=info, plans=plans)

    if mcfg.get("enabled", True) and not args.no_monitoring:
        wait = args.monitoring_wait if args.monitoring_wait is not None else mcfg.get("wait_sec", 150)
        if wait:
            print(f"Waiting {wait}s for Cloud Monitoring / SPANNER_SYS data to populate (Ctrl-C to skip)...")
            try: time.sleep(wait)
            except KeyboardInterrupt: pass
        try:
            ctx["monitoring"] = fetch_monitoring(client.project, inst.instance_id, ctx["start_dt"],
                                                 datetime.now(timezone.utc), mcfg.get("metrics") or DEFAULT_METRICS)
        except Exception as e:  # noqa
            print(f"Cloud Monitoring unavailable ({type(e).__name__}: {e}). pip install google-cloud-monitoring and grant roles/monitoring.viewer.")
        if "POSTGRES" not in info.get("dialect", ""):
            try: ctx["server_stats"] = fetch_server_stats(db, queries, ctx["start_dt"])
            except Exception as e: print(f"SPANNER_SYS query stats unavailable ({type(e).__name__}: {str(e)[:120]})")

    outdir = args.out or os.path.join(rcfg.get("output_dir", "reports"), datetime.now().strftime("%Y%m%d_%H%M%S"))
    build_report(cfg, queries, ctx, outdir)


if __name__ == "__main__":
    main()
