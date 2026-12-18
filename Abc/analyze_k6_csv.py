#!/usr/bin/env python3
"""Stage summary + error root-cause hints from a raw k6 CSV (k6 run --out csv=raw.csv).

    python tools/analyze_k6_csv.py raw.csv --profile stress [--ramp 60 --hold 600] [--md report.md]

Stage boundaries come from the profile (same numbers as k6/simple-test.js) and the time of
the first iteration, so they are approximate to about a second. "Findings" separate what is
measured (facts) from what is suspected (hypotheses) and name the next check for each.
"""
import argparse
import re
import sys
from collections import Counter

import numpy as np
import pandas as pd

PROFILES = {"steady50": ([50], 120, 600), "stress": ([10, 20, 40, 60, 100], 60, 600)}
COLS = {  # metric -> columns kept (keeps memory small on million-row files)
    "http_req_duration": ["timestamp", "metric_value", "name"],
    "http_req_connecting": ["timestamp", "metric_value"],
    "http_req_failed": ["timestamp", "metric_value", "error", "error_code", "status", "name"],
    "tx_started": ["timestamp"], "tx_ok": ["timestamp"], "dropped_iterations": ["timestamp"],
    "tx_failed": ["timestamp", "error_code", "status", "extra_tags"],
    "tx_duration": ["timestamp", "metric_value"], "vus": ["timestamp", "metric_value"],
}


def load(path):
    parts = {k: [] for k in COLS}
    for chunk in pd.read_csv(path, chunksize=500_000, dtype=str, keep_default_na=False,
                             usecols=lambda c: c in {"metric_name", *sum(COLS.values(), [])}):
        for name, group in chunk[chunk.metric_name.isin(COLS)].groupby("metric_name"):
            parts[name].append(group[COLS[name]])
    data = {}
    for name, items in parts.items():
        frame = pd.concat(items, ignore_index=True) if items else pd.DataFrame(columns=COLS[name])
        frame["timestamp"] = frame["timestamp"].astype(float)
        if "metric_value" in frame:
            frame["metric_value"] = frame["metric_value"].astype(float)
        data[name] = frame
    data["http_req_failed"] = data["http_req_failed"].query("metric_value == 1")
    return data


def pct(series, q):
    return float(np.percentile(series, q)) if len(series) else None


def fmt(v, digits=1):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return f"{v:,.{digits}f}" if isinstance(v, float) else f"{v:,}" if isinstance(v, int) else str(v)


def table(rows, headers):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(fmt(c) for c in row) + " |" for row in rows]
    return "\n".join(out)


def step_of(name):
    return str(name).split(" ")[0] if name else "?"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--profile", choices=PROFILES, default="steady50")
    ap.add_argument("--ramp", type=int)
    ap.add_argument("--hold", type=int)
    ap.add_argument("--t0", type=float, help="test start (unix seconds); default = first iteration")
    ap.add_argument("--md", help="also write the report to this Markdown file")
    ap.add_argument("--csv-dir", help="write stage_summary.csv and errors.csv here")
    args = ap.parse_args()
    targets, ramp, hold = PROFILES[args.profile]
    ramp, hold = args.ramp or ramp, args.hold or hold
    d = load(args.csv)
    if d["tx_started"].empty:
        sys.exit("no tx_started rows: was this file produced by k6/simple-test.js with --out csv?")
    t0 = args.t0 or float(d["tx_started"].timestamp.min())
    lines, findings = [], []

    def within(frame, a, b):
        return frame[(frame.timestamp >= a) & (frame.timestamp < b)]

    # ---------------------------------------------------------------- stage summary
    stage_rows, per_stage_errors = [], {}
    for i, target in enumerate(targets):
        a = t0 + i * (ramp + hold)
        h0, b = a + ramp, a + ramp + hold
        ok, bad = within(d["tx_ok"], a, b), within(d["tx_failed"], a, b)
        ok_hold, started_hold = len(within(d["tx_ok"], h0, b)), len(within(d["tx_started"], h0, b))
        dur = within(d["tx_duration"], h0, b).metric_value
        req = within(d["http_req_duration"], h0, b)
        conn = within(d["http_req_connecting"], h0, b).metric_value
        failed_req = within(d["http_req_failed"], a, b)
        per_stage_errors[i + 1] = len(failed_req)
        steps = {s: pct(g.metric_value, 95) for s, g in req.groupby(req.name.map(step_of))}
        vus = within(d["vus"], a, b).metric_value
        total = len(ok) + len(bad)
        stage_rows.append([i + 1, target, ok_hold / hold, started_hold / hold, 100 * ok_hold / hold / target,
                           len(ok), len(bad), 100 * len(ok) / total if total else None,
                           len(within(d["dropped_iterations"], a, b)),
                           float(dur.mean()) if len(dur) else None, pct(dur, 95), pct(dur, 99),
                           steps.get("GET"), steps.get("PUT"), steps.get("DELETE"), len(req) / hold,
                           len(failed_req), int((failed_req.status == "0").sum()),
                           100 * float((conn > 0).mean()) if len(conn) else None, float(vus.max()) if len(vus) else None])
    heads = ["Stage", "Target TPS", "Actual TPS (hold)", "Started TPS", "Achieved %", "Tx ok", "Tx failed",
             "Success %", "Dropped", "Tx avg ms", "Tx P95", "Tx P99", "GET P95", "PUT P95", "DELETE P95",
             "HTTP req/s", "Failed reqs", "Status-0 reqs", "New-conn %", "Max VUs"]
    lines += ["## Stage summary (latency and TPS use each stage's hold window)", "", table(stage_rows, heads), ""]

    # ---------------------------------------------------------------- error breakdown
    failed = d["http_req_failed"].copy()
    if failed.empty:
        lines += ["## Errors", "", "No failed HTTP requests recorded.", ""]
    else:
        failed["step"] = failed.name.map(step_of)
        failed["stage"] = ((failed.timestamp - t0) // (ramp + hold)).clip(0, len(targets) - 1).astype(int) + 1
        failed["text"] = failed.error.str.replace(r"\d+\.\d+\.\d+\.\d+:\d+", "IP:PORT", regex=True).str[:100]
        groups = failed.groupby(["status", "error_code", "text", "step"])
        rows = []
        for (status, code, text, step), g in sorted(groups, key=lambda kv: -len(kv[1])):
            by_stage = " ".join(f"s{s}:{n}" for s, n in sorted(Counter(g.stage).items()))
            rows.append([status or "?", code or "-", text or "(status only)", step, len(g),
                         100 * len(g) / len(failed), by_stage])
        lines += ["## Failed HTTP requests by status / k6 error code / text", "",
                  table(rows, ["HTTP status (0=no response)", "k6 code", "Error text", "Step", "Count", "% of failures",
                               "By stage"]), ""]
        if args.csv_dir:
            pd.DataFrame(rows, columns=["status", "code", "text", "step", "count", "pct", "by_stage"]).to_csv(
                f"{args.csv_dir}/errors.csv", index=False)
        findings += diagnose(d, failed, stage_rows, t0, ramp, hold, targets)
    if args.csv_dir:
        pd.DataFrame(stage_rows, columns=heads).to_csv(f"{args.csv_dir}/stage_summary.csv", index=False)

    dropped = sum(r[8] for r in stage_rows)
    if dropped:
        findings.append(("FACT", f"k6 dropped {dropped} iterations (VU limit reached). Max VUs seen: "
                                 f"{max(r[19] or 0 for r in stage_rows):.0f}.",
                         "If latency was low, raise maxVUs / use a bigger generator; if latency was high the target was slow."))
    lines += ["## Findings", ""]
    for kind, text, check in findings or [("FACT", "No failures or dropped iterations in this file.", "")]:
        lines.append(f"- **{kind}:** {text}" + (f"  \n  *Next check:* {check}" if check else ""))
    report = "\n".join(lines)
    print(report)
    if args.md:
        open(args.md, "w", encoding="utf-8").write(report + "\n")


def diagnose(d, failed, stage_rows, t0, ramp, hold, targets):
    """Rule-based hints. Each returns (FACT|HYPOTHESIS, statement, what to verify)."""
    out, total_failed = [], len(failed)
    zero = failed[failed.status == "0"]
    text = " ".join(zero.error.str.lower().unique()) if len(zero) else ""
    codes = Counter(zero.error_code)
    out.append(("FACT", f"{total_failed} failed requests; {len(zero)} had no HTTP response (status 0); "
                        f"{total_failed - len(zero)} returned an error status.", ""))
    if len(zero):
        secs = Counter(zero.timestamp.astype(int))
        top5 = sum(n for _, n in secs.most_common(5))
        burst = 100 * top5 / len(zero)
        span = max(secs) - min(secs) + 1
        out.append(("FACT", f"Status-0 errors by code: {dict(codes)}. {burst:.0f}% fall in their busiest 5 seconds "
                            f"(spread over {span} s).", ""))
        rules = [
            ("cannot assign requested address", "Local ephemeral-port exhaustion on the load generator.",
             "Run `ss -s` during the test; compare TIME_WAIT count with `cat /proc/sys/net/ipv4/ip_local_port_range`."),
            ("too many open files", "File-descriptor limit of the k6 process.",
             "`cat /proc/$(pgrep -n k6)/limits | grep 'open files'`"),
            ("no such host", "DNS failure.", "Run `getent hosts <host>` repeatedly; check the runner's resolver."),
            ("x509", "TLS certificate problem.", "`openssl s_client -connect host:443 -servername host`"),
            ("connection refused", "Nothing accepting connections (server down/restarting, or accept queue full).",
             "Check server restarts/crash logs at those timestamps and its listen backlog."),
            ("connection reset by peer", "The peer or a device in between sent a TCP reset.",
             "Capture RST packets (tcpdump step in the workflow): a reset *from the server IP* means server/LB side."),
            ("broken pipe", "k6 wrote to a connection the other end had already closed (often idle keep-alive timeout).",
             "Compare the server/LB idle timeout with the gap between requests on one VU."),
            ("eof", "Connection closed by the other end mid-request.", "Same checks as reset-by-peer."),
            ("timeout", "Requests exceeded the timeout.",
             "Check whether the server's own latency rose, and whether k6 CPU was saturated."),
        ]
        for needle, claim, check in rules:
            if needle in text:
                out.append(("HYPOTHESIS", claim, check))
        if burst > 70 and span <= 15:
            out.append(("HYPOTHESIS", "Errors are one short burst, which looks like an outage/restart/failover "
                                      "rather than steady overload.", "Correlate the burst timestamps with server and LB events."))
        elif len(zero) > 20 and burst < 40:
            out.append(("HYPOTHESIS", "Errors are spread evenly, which fits idle-connection resets or a per-source "
                                      "limit rather than an outage.",
                        "Compare per-source-IP limits and idle timeouts; test from a second runner."))
    codes_http = Counter(failed[failed.status != "0"].status)
    if codes_http.get("429"):
        out.append(("HYPOTHESIS", f"{codes_http['429']} HTTP 429 responses: rate limiting by the target or a gateway.",
                    "Find the configured rate limit and whether it is per IP, per user or global."))
    if codes_http.get("401") or codes_http.get("403"):
        out.append(("HYPOTHESIS", "401/403 responses: credentials, permissions or token expiry.",
                    "Check the credential for this environment and the auth service logs."))
    if any(s.startswith("5") for s in codes_http):
        out.append(("HYPOTHESIS", f"5xx from the application: {dict((k, v) for k, v in codes_http.items() if k.startswith('5'))}.",
                    "Correlate the failing transaction IDs (errors.log) with application logs."))
    rates = [100 * r[16] / max(r[15] * hold, 1) for r in stage_rows]
    if len(rates) > 1 and rates[-1] > 2 * max(rates[0], 0.01) and rates == sorted(rates):
        out.append(("FACT", "Failed-request rate rises with every stage: " +
                    ", ".join(f"{t} TPS: {r:.2f}%" for t, r in zip(targets, rates)) + ".",
                    "Load-related: suspect capacity limits (pools, backlog, CPU) on the target or generator."))
    elif len(rates) > 1 and max(rates) > 0 and max(rates) < 3 * max(min(rates), 0.01):
        out.append(("FACT", "Failed-request rate is roughly flat across stages (" +
                    ", ".join(f"{r:.2f}%" for r in rates) + ").",
                    "Not load-driven: suspect idle timeouts, per-source limits, or a middlebox."))
    newconn = [r[18] for r in stage_rows if r[18] is not None]
    if newconn and max(newconn) > 50:
        out.append(("FACT", f"Up to {max(newconn):.0f}% of requests opened a new connection (connection reuse is poor).",
                    "Check for `Connection: close` or a very short keep-alive on the server/proxy."))
    return out


if __name__ == "__main__":
    main()
