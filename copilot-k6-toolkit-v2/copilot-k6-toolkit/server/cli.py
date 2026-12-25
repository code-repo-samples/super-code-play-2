"""Use the toolkit without MCP. Needs only Python 3.10+ (no pip packages).
  python cli.py create --file request.txt --out k6/flow.js
  python cli.py review k6/flow.js
  python cli.py validate k6/flow.js -e BASE_SVC_URL=https://host
  python cli.py heal k6/flow.js"""
import argparse, json, sys
from pathlib import Path
import engine, review, heal, validate, guard

def main(argv=None):
    for s in (sys.stdin, sys.stdout):
        if hasattr(s, "reconfigure"): s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="k6 toolkit without MCP"); sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--file", help="request description / curl / .har / Postman file; '-' reads stdin")
    c.add_argument("--source", help="single URL or short text")
    c.add_argument("--out", default="script.js")
    for a in ("domain", "service", "csv-file"): c.add_argument(f"--{a}", default="")
    c.add_argument("--csv-columns", default=""); c.add_argument("--csv-mode", default="random")
    c.add_argument("--source-type", default="auto"); c.add_argument("--mode", default="auto", choices=["auto", "framework", "native"])
    c.add_argument("--auth-mode", default=""); c.add_argument("--think", type=float, default=-1); c.add_argument("--overwrite", action="store_true")
    for n in ("review", "heal", "validate"):
        p = sub.add_parser(n); p.add_argument("script")
        if n == "validate": p.add_argument("-e", action="append", default=[], metavar="KEY=VALUE")
    a = ap.parse_args(argv)
    if a.cmd == "create":
        if bool(a.file) == bool(a.source): ap.error("give exactly one of --file or --source")
        src = sys.stdin.read() if a.file == "-" else (a.source or a.file)
        if a.file and a.file != "-" and not Path(a.file).is_file(): ap.error(f"file not found: {a.file}")
        r = engine.create(src, a.out, a.domain, a.service, a.source_type, a.mode, a.overwrite, csv_file=a.csv_file,
                          csv_columns=[x.strip() for x in a.csv_columns.split(",") if x.strip()], think=a.think, csv_mode=a.csv_mode, auth_mode=a.auth_mode)
        print(json.dumps(r, indent=2)); return 0 if r.get("written") else 2
    script = Path(a.script); text = script.read_text(encoding="utf-8")
    if a.cmd == "review": print(review.render_md(review.review(text), a.script)); return 0
    if a.cmd == "heal":
        r = heal.heal(text)
        if r["applied"]:
            dst = script.with_name(script.stem + ".healed.js"); dst.write_text(r["text"], encoding="utf-8"); r["healed_copy"] = str(dst)
        print(json.dumps({k: v for k, v in r.items() if k != "text"}, indent=2)); return 0
    env = dict(x.split("=", 1) for x in a.e)
    bad = guard.check_run(text, env)
    if bad: print(json.dumps({"refused": True, "reason": "hosts not in config/allowed_hosts.txt", "hosts": bad})); return 2
    v = validate.validate(script, env, workdir=None); v["diagnosis"] = heal.diagnose(v); v.pop("console_errors", None) if v.get("ok") else None
    print(json.dumps(v, indent=2)); return 0 if v.get("ok") else 1

if __name__ == "__main__":
    sys.exit(main())
