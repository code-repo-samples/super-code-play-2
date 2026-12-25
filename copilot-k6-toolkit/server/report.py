import json, re, html
from collections import defaultdict
from datetime import datetime

def _pct(vals, p):
    if not vals: return 0
    v = sorted(vals); return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]

def _ts(s):
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    return datetime.fromisoformat(s).timestamp()

def parse(points_path, bucket=5):
    dur, fail, series = defaultdict(list), defaultdict(lambda: [0, 0]), defaultdict(list)
    for line in open(points_path):
        try: o = json.loads(line)
        except Exception: continue
        if o.get("type") != "Point": continue
        d, m = o["data"], o["metric"]
        key = d["tags"].get("txn") or d["tags"].get("name")
        if m == "http_req_duration" and key:
            dur[key].append(d["value"]); series[int(_ts(d["time"]) // bucket) * bucket].append(d["value"])
        elif m == "http_req_failed" and key:
            fail[key][0] += int(d["value"]); fail[key][1] += 1
    rows = []
    for k, v in dur.items():
        rows.append({"txn": k, "count": len(v), "avg": sum(v) / len(v), "p90": _pct(v, 90),
                     "p95": _pct(v, 95), "p99": _pct(v, 99), "max": max(v),
                     "error_pct": 100 * fail[k][0] / max(fail[k][1], 1)})
    t = sorted(series)
    ts = [{"t": x - t[0], "avg": sum(series[x]) / len(series[x]), "p95": _pct(series[x], 95), "n": len(series[x])} for x in t]
    return sorted(rows, key=lambda r: -r["p95"]), ts

def _line(ts, key, color):
    if len(ts) < 2: return ""
    W, H = 700, 220
    mx, my = max(p["t"] for p in ts) or 1, max(p[key] for p in ts) or 1
    pts = " ".join(f"{40 + p['t'] / mx * (W - 60):.1f},{H - 25 - p[key] / my * (H - 50):.1f}" for p in ts)
    return (f"<svg viewBox='0 0 {W} {H}' width='100%'><polyline fill='none' stroke='{color}' stroke-width='2' points='{pts}'/>"
            f"<text x='4' y='14' font-size='11'>{my:.0f} ms</text><text x='{W-60}' y='{H-6}' font-size='11'>{mx}s</text></svg>")

def _bars(rows):
    mx = max((r["p95"] for r in rows), default=1) or 1
    out = ""
    for r in rows[:15]:
        w = r["p95"] / mx * 100
        out += f"<div class='b'><span>{html.escape(r['txn'])}</span><i style='width:{w:.0f}%'></i><b>{r['p95']:.0f} ms</b></div>"
    return out

def build_report(points_path, summary_path=None, out_html="report.html",
                 include_transactions=True, include_charts=True, title="k6 Load Test Report"):
    rows, ts = parse(points_path)
    thresholds = {}
    if summary_path:
        try:
            for m, v in json.load(open(summary_path)).get("metrics", {}).items():
                if "thresholds" in v: thresholds[m] = v["thresholds"]
        except Exception: pass
    total = sum(r["count"] for r in rows)
    h = [f"<html><head><meta charset='utf-8'><title>{title}</title><style>body{{font-family:sans-serif;margin:24px}}"
         "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ddd;padding:6px;font-size:13px;text-align:right}"
         "td:first-child,th:first-child{text-align:left}th{background:#f3f3f3}.b{display:flex;gap:8px;align-items:center;margin:3px 0;font-size:12px}"
         ".b span{width:260px}.b i{background:#4a7;height:12px;display:block}</style></head><body>",
         f"<h1>{title}</h1><p>Total requests: <b>{total}</b> | Transactions: <b>{len(rows)}</b></p>"]
    if thresholds:
        h.append("<h2>Thresholds</h2><pre>" + html.escape(json.dumps(thresholds, indent=2)) + "</pre>")
    if include_transactions:
        h.append("<h2>Transaction report</h2><table><tr><th>Transaction</th><th>Count</th><th>Avg</th><th>P90</th><th>P95</th><th>P99</th><th>Max</th><th>Error %</th></tr>")
        for r in rows:
            h.append(f"<tr><td>{html.escape(r['txn'])}</td><td>{r['count']}</td><td>{r['avg']:.0f}</td><td>{r['p90']:.0f}</td><td>{r['p95']:.0f}</td><td>{r['p99']:.0f}</td><td>{r['max']:.0f}</td><td>{r['error_pct']:.2f}</td></tr>")
        h.append("</table>")
    if include_charts:
        h += ["<h2>Avg response time over time</h2>", _line(ts, "avg", "#27a"),
              "<h2>P95 over time</h2>", _line(ts, "p95", "#c52"),
              "<h2>Throughput (requests per bucket)</h2>", _line(ts, "n", "#4a7"),
              "<h2>P95 by transaction</h2>", _bars(rows)]
    h.append("</body></html>")
    open(out_html, "w").write("".join(h))
    return {"report": out_html, "transactions": rows, "total_requests": total, "thresholds": thresholds}
