#!/usr/bin/env python3
"""Find empty or sparsely filled columns in a Spanner database. Read-only; needs gcloud and Python 3.9+.

  python null_columns.py --project P --instance I --database D                 # quick sample
  python null_columns.py --project P --instance I --database D --verify        # also full-check empty columns

Quick mode reads the first --rows rows of each table in key order. That is NOT a random sample.
--verify counts the whole table for columns that looked empty (one full scan per such table).
"""
import argparse
import csv
import html
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "https://spanner.googleapis.com/v1/"


def write_html(rows, path):
    tables = {}
    for r in rows:
        tables.setdefault(r["table"], []).append(r)
    body = []
    for table, columns in tables.items():
        flagged = sum(r["status"] in ("EMPTY", "EMPTY IN SAMPLE", "SPARSE") for r in columns)
        body.append(f"<details{' open' if flagged else ''}><summary>{html.escape(table)} "
                    f"<small>{flagged} of {len(columns)} columns flagged</small></summary><table><tr>"
                    "<th>Column</th><th>Type</th><th>Rows checked</th><th>Not null</th><th>Null</th>"
                    "<th>Filled</th><th>Checked</th><th>Status</th></tr>")
        for r in columns:
            if r["status"].startswith("ERROR"):
                body.append(f'<tr><td colspan="8">{html.escape(r["status"])}</td></tr>')
                continue
            pct = float(r["filled_pct"])
            body.append(f"<tr><td>{html.escape(r['column'])}</td><td>{html.escape(r['type'])}</td>"
                        + "".join(f"<td class=n>{int(r[k]):,}</td>" for k in ("rows_checked", "not_null", "null"))
                        + f'<td><span class=bar><i style="width:{pct:.1f}%"></i></span> {pct:.2f}%</td>'
                        f"<td>{r['checked']}</td><td class='{r['status'].split()[0]}'>{r['status']}</td></tr>")
        body.append("</table></details>")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write('''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Null columns</title><style>body{font:13px system-ui,sans-serif;margin:12px;background:#f3f5f8;color:#1f2933}
details{background:#fff;border:1px solid #dbe2ea;border-radius:6px;margin:8px 0;padding:8px;overflow-x:auto}summary{font-weight:700;cursor:pointer}
table{width:100%;border-collapse:collapse;margin-top:6px}th,td{padding:4px 10px;border-bottom:1px solid #edf1f5;text-align:left}.n{text-align:right}
.bar{display:inline-block;width:120px;height:8px;background:#e5e9ef;border-radius:4px;overflow:hidden}.bar i{display:block;height:100%;background:#2563eb}
.EMPTY{color:#b91c1c;font-weight:700}.SPARSE{color:#a16207;font-weight:700}small{font-weight:400;color:#64748b}</style>
<h3>Column fill report</h3><p>"sample" rows are the first rows in key order, not a random sample.</p>''' + "".join(body))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("project", "instance", "database"):
        ap.add_argument("--" + name, required=True)
    ap.add_argument("--rows", type=int, default=1_000_000, help="rows to sample per table (default 1,000,000)")
    ap.add_argument("--sparse", type=float, default=5, help="flag columns filled in less than this %% (default 5)")
    ap.add_argument("--table", action="append", help="only this table (repeat for more)")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--output", default="null-columns.csv")
    args = ap.parse_args()
    database = f"projects/{args.project}/instances/{args.instance}/databases/{args.database}"
    gcloud = shutil.which("gcloud") or sys.exit("gcloud was not found")
    token = {"value": None, "time": 0}

    def call(url, method="POST", body=None):
        if time.time() - token["time"] > 1800:  # tokens expire; long runs need a fresh one
            done = subprocess.run([gcloud, "auth", "print-access-token"], capture_output=True, text=True)
            if done.returncode:
                sys.exit(done.stderr.strip() or "gcloud login failed")
            token.update(value=done.stdout.strip(), time=time.time())
        request = urllib.request.Request(API + url, method=method,
                                         data=None if body is None else json.dumps(body).encode())
        request.add_header("Authorization", "Bearer " + token["value"])
        request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=3600) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"HTTP {error.code}: {error.read().decode(errors='replace')[:300]}") from None

    try:
        session = call(database + "/sessions", body={})["name"]
    except (RuntimeError, OSError) as error:
        sys.exit(f"No access, nothing was scanned: {error}")

    def query(sql):
        return call(session + ":executeSql", body={
            "sql": sql, "requestOptions": {"priority": "PRIORITY_LOW"},
            "transaction": {"singleUse": {"readOnly": {"exactStaleness": "15s"}}}}).get("rows", [])

    def quote(name):
        return "`" + name.replace("`", "") + "`"

    def count(source, columns):
        parts = ", ".join(f"COUNTIF({quote(c)} IS NOT NULL)" for c in columns)
        values = [int(v) for v in query(f"SELECT COUNT(*), {parts} FROM {source}")[0]]
        return values[0], dict(zip(columns, values[1:]))

    try:
        tables = {}
        for table, column, kind in query(
                "SELECT c.TABLE_NAME, c.COLUMN_NAME, c.SPANNER_TYPE FROM INFORMATION_SCHEMA.COLUMNS c "
                "JOIN INFORMATION_SCHEMA.TABLES t ON t.TABLE_SCHEMA = c.TABLE_SCHEMA AND t.TABLE_NAME = c.TABLE_NAME "
                "WHERE c.TABLE_SCHEMA = '' AND t.TABLE_TYPE = 'BASE TABLE' AND c.IS_NULLABLE = 'YES' "
                "AND c.SPANNER_TYPE != 'TOKENLIST' ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION"):
            if not args.table or table in args.table:
                tables.setdefault(table, []).append((column, kind))
        print(f"{len(tables)} tables have nullable columns")

        with open(args.output, "w", newline="", encoding="utf-8") as handle:
            out = csv.writer(handle)
            out.writerow(["table", "column", "type", "rows_checked", "not_null", "null", "filled_pct", "checked", "status"])
            for number, (table, columns) in enumerate(tables.items(), 1):
                names = [c for c, _ in columns]
                started = time.time()
                try:
                    total, filled = count(f"(SELECT * FROM {quote(table)} LIMIT {args.rows})", names)
                    how = {c: ("full table" if total < args.rows else "sample") for c in names}
                    totals = dict.fromkeys(names, total)
                    empty = [c for c in names if not filled[c]]
                    if args.verify and empty and total >= args.rows:
                        full, exact = count(quote(table), empty)
                        for c in empty:
                            totals[c], filled[c], how[c] = full, exact[c], "full table"
                except (RuntimeError, OSError) as error:
                    print(f"[{number}/{len(tables)}] {table}: skipped ({error})")
                    out.writerow([table, "", "", "", "", "", "", "", f"ERROR: {error}"])
                    continue
                for column, kind in columns:
                    rows, used = totals[column], filled[column]
                    pct = used * 100 / rows if rows else 0
                    status = ("NO ROWS" if not rows else "EMPTY" if not used and how[column] == "full table"
                              else "EMPTY IN SAMPLE" if not used else "SPARSE" if pct < args.sparse else "USED")
                    out.writerow([table, column, kind, rows, used, rows - used, f"{pct:.4f}", how[column], status])
                handle.flush()
                print(f"[{number}/{len(tables)}] {table}: done in {time.time() - started:.0f} s")
    finally:
        try:
            call(session, "DELETE")
        except Exception:
            pass
    page = args.output.rsplit(".", 1)[0] + ".html"
    with open(args.output, encoding="utf-8", newline="") as handle:
        write_html(list(csv.DictReader(handle)), page)
    print(f"Reports written: {args.output} and {page}")


if __name__ == "__main__":
    main()
