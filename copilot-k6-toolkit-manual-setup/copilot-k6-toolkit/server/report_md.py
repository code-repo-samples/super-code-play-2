"""Markdown performance report (8 sections) from k6 --out json points + SLA JSON + script. Never invents numbers."""
import json, re, collections
from datetime import datetime

def _pct(v, p):
    if not v: return None
    v = sorted(v); return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]
def _ts(s): return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", s)).timestamp()

def norm_sla(entry):
    """Tolerant SLA reader: finds p90/p95/p99 (ms) and an error-rate key (percent) anywhere in the entry."""
    out = {}
    def walk(d):
        for k, v in d.items():
            kl = re.sub(r"[^a-z0-9]", "", k.lower())
            if isinstance(v, dict): walk(v)
            elif isinstance(v, (int, float)):
                for p in ("p90", "p95", "p99"):
                    if p in kl: out[p] = float(v)
                if "err" in kl or "fail" in kl: out["err"] = float(v) if v > 1 else float(v) * 100
    walk(entry); return out

def collect(points):
    dur, st, fail, chk = collections.defaultdict(list), collections.defaultdict(collections.Counter), collections.defaultdict(lambda: [0, 0]), collections.Counter()
    g = {"reqs": 0, "failed": 0, "iters": 0, "sent": 0.0, "recv": 0.0, "checks_ok": 0, "checks_bad": 0, "dur": [], "t0": None, "t1": None}
    for line in open(points):
        try: o = json.loads(line)
        except Exception: continue
        if o.get("type") != "Point": continue
        m, d = o["metric"], o["data"]; t = d.get("tags", {}); key = t.get("name"); ts = _ts(d["time"])
        g["t0"] = ts if g["t0"] is None else min(g["t0"], ts); g["t1"] = ts if g["t1"] is None else max(g["t1"], ts)
        if m == "http_req_duration": g["dur"].append(d["value"]); key and dur[key].append(d["value"])
        elif m == "http_reqs": g["reqs"] += 1; key and st[key].update([t.get("status", "?")])
        elif m == "http_req_failed":
            g["failed"] += int(d["value"]); key and (fail[key].__setitem__(0, fail[key][0] + int(d["value"])), fail[key].__setitem__(1, fail[key][1] + 1))
        elif m == "iterations": g["iters"] += 1
        elif m == "data_sent": g["sent"] += d["value"]
        elif m == "data_received": g["recv"] += d["value"]
        elif m == "checks":
            if d["value"]: g["checks_ok"] += 1
            else: g["checks_bad"] += 1; chk[t.get("check", "?")] += 1
    return dur, st, fail, chk, g

def build(points_path, script_path, sla_path="", profile="", env="", out_md="report.md"):
    script = open(script_path).read() if script_path else ""
    am = re.search(r"const\s+APIS\s*=\s*\[(.*?)\]", script, re.S)
    dur, st, fail, chk, g = collect(points_path)
    apis = re.findall(r"['\"]([^'\"]+)['\"]", am.group(1)) if am else sorted(dur)
    sla = json.load(open(sla_path)) if sla_path else None
    rows, notes = [], []
    for a in apis:
        v = dur.get(a); n = len(v) if v else 0
        err = 100 * fail[a][0] / fail[a][1] if fail.get(a) and fail[a][1] else None
        s = norm_sla(sla[a]) if sla and a in sla and isinstance(sla[a], dict) else {}
        p = {k: _pct(v, int(k[1:])) for k in ("p90", "p95", "p99")}
        verdict, why = "UNKNOWN", []
        if s and n:
            bad = [f"{k} {p[k]:.0f}ms > {s[k]:.0f}ms" for k in ("p90", "p95", "p99") if k in s and p[k] is not None and p[k] > s[k]]
            if "err" in s and err is not None and err > s["err"]: bad.append(f"error {err:.2f}% > {s['err']:.2f}%")
            verdict = "FAIL" if bad else "PASS"; why = bad or ["within all known thresholds"]
        elif not sla: why = ["SLA file not provided"]
        elif not s: why = ["no SLA entry / unreadable keys"]
        else: why = ["no per-transaction data"]
        rows.append({"tx": a, "n": n, "err": err, "p": p, "sla": s, "verdict": verdict, "why": why, "status": dict(st.get(a, {}))})
    overall_err = 100 * g["failed"] / g["reqs"] if g["reqs"] else None
    kn = [r for r in rows if r["verdict"] != "UNKNOWN"]
    overall = "INCONCLUSIVE" if not kn else "FAIL" if any(r["verdict"] == "FAIL" for r in kn) else "PASS"
    dur_s = (g["t1"] - g["t0"]) if g["t0"] else 0
    f = lambda x, d=0: "n/a" if x is None else f"{x:.{d}f}"
    o = ["# k6 Performance Report", "", "## 1. Executive Summary", f"- Overall verdict: **{overall}**", f"- Profile tested: {profile or 'Not provided'} | duration: {int(dur_s // 60)}m {int(dur_s % 60)}s",
         f"- Total requests: {g['reqs']} | overall error rate: {f(overall_err, 2)}%"]
    fails = [r for r in rows if r["verdict"] == "FAIL"]
    o += [f"- Risk: {r['tx']} - {'; '.join(r['why'])}" for r in fails[:3]] or ["- Top risks: none supported by data"]
    o += ["", "## 2. Test Configuration", f"- Script: {script_path or 'Not provided'}", f"- Environment: {env or 'Not provided'}", f"- Profile: {profile or 'Not provided'}",
          f"- Transactions (APIS[]): {len(apis)}", f"- SLA file: {sla_path or 'Not provided'}", "", "## 3. Results Overview (Global)", "| Metric | Value |", "|---|---|",
          f"| iterations | {g['iters']} |", f"| http_reqs | {g['reqs']} |", f"| http_req_failed | {f(overall_err, 2)}% |",
          f"| checks pass rate | {f(100 * g['checks_ok'] / (g['checks_ok'] + g['checks_bad']), 2) if g['checks_ok'] + g['checks_bad'] else 'n/a'}% |",
          f"| p95 duration (ms) | {f(_pct(g['dur'], 95))} |", f"| p99 duration (ms) | {f(_pct(g['dur'], 99))} |", f"| data sent / received (MB) | {g['sent'] / 1e6:.1f} / {g['recv'] / 1e6:.1f} |",
          "", "## 4. Results by Transaction", "| Transaction | Count | Error % | p90 | p95 | p99 | SLA | Notes |", "|---|---|---|---|---|---|---|---|"]
    o += [f"| {r['tx']} | {r['n']} | {f(r['err'], 2)} | {f(r['p']['p90'])} | {f(r['p']['p95'])} | {f(r['p']['p99'])} | {r['verdict']} | {'no data' if not r['n'] else ''} |" for r in rows]
    o += ["", "## 5. SLA Compliance Detail"]
    for r in rows:
        s = r["sla"]; th = ", ".join(f"{k}<={s[k]:.0f}ms" for k in ("p90", "p95", "p99") if k in s) + (f", error<={s['err']:.2f}%" if "err" in s else "")
        o += [f"- **{r['tx']}**: thresholds [{th or 'Not provided'}]; observed p90/p95/p99 = {f(r['p']['p90'])}/{f(r['p']['p95'])}/{f(r['p']['p99'])} ms, error {f(r['err'], 2)}%; {r['verdict']} - {'; '.join(r['why'])}"]
    o += ["", "## 6. Failures & Diagnostics"]
    o += [f"- Failing check: {k} x{v}" for k, v in chk.most_common(5)] or ["- Failing checks: none recorded"]
    codes = collections.Counter()
    for r in rows:
        for c, n in r["status"].items():
            if c != "?" and (c.startswith(("4", "5")) or c == "0"): codes[(r["tx"], c)] += n
    o += [f"- Status {c} on {t}: {n}" for (t, c), n in codes.most_common(5)] or ["- Error status codes: none recorded"]
    o += ["- Timeouts / data exhaustion: Not provided (needs framework log output)", "", "## 7. Recommendations (data-backed)"]
    rec = [f"{r['tx']}: {'; '.join(r['why'])} - investigate backend latency / capacity for this transaction." for r in fails]
    if overall == "INCONCLUSIVE": rec.append("Provide the SLA JSON and per-transaction (name-tagged) points to evaluate SLA.")
    o += [f"- {x}" for x in (rec[:7] or ["No issues supported by data."])]
    o += ["", "## 8. Appendix", f"- Inputs: points={points_path}, script={script_path or '-'}, sla={sla_path or '-'}",
          "- Assumptions: per-transaction metrics read from the `name` tag; SLA keys matched by name (p90/p95/p99, *err*/*fail*); error values >1 treated as percent."]
    open(out_md, "w").write("\n".join(o) + "\n")
    return {"report": out_md, "verdict": overall, "requests": g["reqs"], "error_pct": overall_err, "failed_tx": [r["tx"] for r in fails], "unknown_tx": [r["tx"] for r in rows if r["verdict"] == "UNKNOWN"]}
