#!/usr/bin/env python3
"""
run_api_and_check.py - run your APIs from one file, then check what landed in Spanner after every step.

  FLOWS     the API calls in JSON form (method, url, headers, body, what a good reply looks like, values to carry to the next step)
  MAPPING   which Spanner table each call writes and how to find the row (same format as validate_spanner.py --mapping)

  pip install requests google-cloud-spanner
  export PROGRAM_MGMT_SERVICE=https://<host>/api/program-mgmt      # = {{program-mgmt-service}} in Postman
  export ENDPOINT=https://<host>/pcservices/rest/v7                # = {{Endpoint}}
  export COOKIE='<cookie header value>'  AUTH_USER=<user> AUTH_PASS=<pass>
  python run_api_and_check.py --project P --instance I --database D --csv pins.csv --iterations 5

Every API call is recorded to records.json, so the same calls can also be validated later with
  python validate_spanner.py --records records.json --mapping <mapping> ...        (add --no-db here to only run the APIs)

The table and column names in MAPPING, and the response fields used in "save"/"expect", are examples: change them to your real ones.
"""
import argparse
import csv
import datetime as dt
import json
import os
import random
import re
import string
import sys
import tempfile
import time
import urllib.parse
import uuid

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from spanner_recorder import Recorder  # noqa: E402

# ---------------------------------------------------------------------------------------------------------------
# 1. THE APIs.  {{name}} is replaced from: values set in the flow, the CSV row, built-ins (uuid, rand, future_date) or an
#    environment variable (program-mgmt-service -> PROGRAM_MGMT_SERVICE, Endpoint -> ENDPOINT, COOKIE ...).
#    "api" is the label used by MAPPING. "body": "@name" calls a Python function from BODY_BUILDERS below.
#    "expect": status = accepted HTTP codes, text = must appear in the reply, json = {path: exact value}.
#    "save": {name: path in the reply} keeps a value for the next steps (the id the API generated).
#    "query": extra values the database check can refer to as $query.x (the URL's query string is added automatically).
# ---------------------------------------------------------------------------------------------------------------
FLOWS = [
    {
        "name": "Program: create and read",
        "set": {},
        "steps": [
            {"name": "Create program", "api": "POST /programs", "method": "POST",
             "url": "{{program-mgmt-service}}/programs",
             "headers": {"content-type": "application/json", "Cookie": "{{COOKIE}}"},
             "body": "@program_body",
             "expect": {"status": [200, 201]},
             "save": {"programId": "id"}},
            {"name": "Get program", "api": "GET /programs/{programId}", "method": "GET",
             "url": "{{program-mgmt-service}}/programs/{{programId}}",
             "headers": {"content-type": "application/json", "Cookie": "{{COOKIE}}"},
             "query": {"programId": "{{programId}}"},
             "expect": {"status": [200], "text": ["{{programId}}"]}},
        ],
    },
    {
        "name": "Pincode: redeem, check status, unredeem",
        "data": "csv",                                    # one CSV row per run, never used twice in a run. Columns: promo, programId
        "set": {"consumerId": "{{uuid}}", "transactionId": "{{uuid}}"},        # new every run. For the same id in both use "{{consumerId}}"
        "steps": [
            {"name": "Redeem pincode", "api": "PUT /pincodes/{promo}", "method": "PUT",
             "url": "{{Endpoint}}/pincodes/{{promo}}.json?consumerId={{consumerId}}&transactionId={{transactionId}}&programId={{programId}}",
             "auth": "basic", "headers": {"content-type": "application/json"},
             "query": {"promo": "{{promo}}"},
             "expect": {"status": [200], "json": {"status": "REDEEMED"}}},
            {"name": "Pincode status", "api": "GET /pincodes/{promo}", "method": "GET",
             "url": "{{Endpoint}}/pincodes/{{promo}}.json?consumerId={{consumerId}}&transactionId={{transactionId}}&programId={{programId}}",
             "auth": "basic", "headers": {"content-type": "application/json"},
             "query": {"promo": "{{promo}}"},
             "expect": {"status": [200], "json": {"status": "REDEEMED"}}},
            {"name": "Unredeem pincode", "api": "DELETE /pincodes/{promo}", "method": "DELETE",
             "url": "{{Endpoint}}/pincodes/{{promo}}.json?consumerId={{consumerId}}&transactionId={{transactionId}}&programId={{programId}}",
             "auth": "basic", "headers": {"content-type": "application/json"},
             "query": {"promo": "{{promo}}"},
             "expect": {"status": [200]}},
        ],
    },
]

# ---------------------------------------------------------------------------------------------------------------
# 2. WHAT SHOULD BE IN SPANNER. $request / $response / $query read from what was sent, returned and put in the URL.
#    operation: insert | update | upsert | read (GET: reply must equal the table) | delete (row must be gone).
# ---------------------------------------------------------------------------------------------------------------
MAPPING = {
    "_comment": "Example table and column names. Change them to your schema.",
    "defaults": {"expected": {}},
    "POST /programs": [
        {"table": "Program", "operation": "insert", "key": "$response.id", "commitTimestamp": "CreatedAt",
         "expected": {"Name": "$request.programSummary.name", "Description": "$request.programSummary.description",
                      "StartDate": "$request.programSummary.startDate", "EndDate": "$request.programSummary.endDate",
                      "Country": "$request.programSummary.country", "OwnerGroup": "$request.programSummary.ownerGroup",
                      "LocalStartTimezone": "$request.programSummary.localStartTimezone", "LocalEndTimezone": "$request.programSummary.localEndTimezone",
                      "ProfanityCheckEnabled": "$request.codeDescriptor.profanityCheckEnabled", "LuhnsChecksumEnabled": "$request.codeDescriptor.luhnsChecksumEnabled",
                      "PointValue": "$request.codeDescriptor.pointValue", "Length": "$request.codeDescriptor.length",
                      "Prefix": "$request.codeDescriptor.prefix", "MaxCount": "$request.codeDescriptor.maxCount"}}],
    "GET /programs/{programId}": [
        {"table": "Program", "operation": "read", "key": "$query.programId",
         "expected": {"Name": "$response.programSummary.name", "Country": "$response.programSummary.country"}}],
    "PUT /pincodes/{promo}": [
        {"table": "Pincode", "operation": "update", "key": "$query.promo", "commitTimestamp": "UpdatedAt",
         "expected": {"Status": "REDEEMED", "ConsumerId": "$query.consumerId", "TransactionId": "$query.transactionId",
                      "ProgramId": "$query.programId", "RedeemedAt": "$NOT_NULL"}}],
    "GET /pincodes/{promo}": [
        {"table": "Pincode", "operation": "read", "key": "$query.promo",
         "expected": {"Status": "$response.status", "ConsumerId": "$query.consumerId"}}],
    "DELETE /pincodes/{promo}": [
        {"table": "Pincode", "operation": "update", "key": "$query.promo", "commitTimestamp": "UpdatedAt",
         "expected": {"Status": "AVAILABLE", "ConsumerId": "$NULL", "TransactionId": "$NULL", "RedeemedAt": "$NULL"}}],
}


# ---------------------------------------------------------------------------------------------------------------
# 3. BODIES TOO BIG FOR A ONE-LINER.  Same shape as the Postman body for POST /programs. Add the other character sets from your body.
# ---------------------------------------------------------------------------------------------------------------
def _chars(chars):
    return [{"code": c, "synonym": "", "id": str(uuid.uuid4()), "checked": True} for c in chars]


def program_body(ctx):
    start = dt.datetime.now(dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=random.randint(10, 60))
    end = start + dt.timedelta(days=random.randint(90, 365))
    iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {
        "programSummary": {"name": "Promotion_" + _rand(6), "description": "", "startDate": iso(start), "endDate": iso(end), "country": os.environ.get("COUNTRY", "US"),
                           "ownerGroup": os.environ.get("OWNER_GROUP", "44444444-4444-4444-8444-000000000001"),
                           "localStartTimezone": "UTC", "localEndTimezone": "UTC"},
        "codeDescriptor": {"profanityCheckEnabled": False, "luhnsChecksumEnabled": False, "pointValue": 0, "dictionaryIds": [], "length": 10, "prefix": "",
                           "maxCount": 10000, "characterSet": {"numbers": _chars(string.digits), "upperCaseAlphabets": _chars(string.ascii_uppercase)}},
    }


BODY_BUILDERS = {"program_body": program_body}


# ---------------------------------------------------------------------------------------------------------------
# Engine (nothing to change below)
# ---------------------------------------------------------------------------------------------------------------
def _rand(n):
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def lookup(name, ctx):
    if name == "uuid":
        return str(uuid.uuid4())
    if name == "rand":
        return _rand(6)
    if name == "future_date":
        return (dt.date.today() + dt.timedelta(days=random.randint(10, 365))).isoformat()
    if name in ctx:
        return ctx[name]
    env = re.sub(r"[^A-Za-z0-9]", "_", name).upper()
    if env in os.environ:
        return os.environ[env]
    if env in ("AUTH_USER", "AUTH_PASS"):
        return ""
    raise KeyError(f"{{{{{name}}}}} has no value: set the environment variable {env}, or define it in the flow / CSV")


_VAR = re.compile(r"\{\{([\w\-.]+)\}\}")


def render(v, ctx):
    if isinstance(v, str):
        m = _VAR.fullmatch(v)
        if m:
            return lookup(m.group(1), ctx)
        return _VAR.sub(lambda m: str(lookup(m.group(1), ctx)), v)
    if isinstance(v, dict):
        return {k: render(x, ctx) for k, x in v.items()}
    if isinstance(v, list):
        return [render(x, ctx) for x in v]
    return v


def get_path(obj, path):
    cur = obj
    for part in re.findall(r"[^.\[\]]+|\[\d+\]", path):
        try:
            cur = cur[int(part[1:-1])] if part.startswith("[") else cur[part]
        except (KeyError, IndexError, TypeError):
            raise KeyError(path)
    return cur


def check_reply(step, res, ctx):
    """Returns a list of problems (empty = the reply is what the step expects)."""
    exp, bad = step.get("expect") or {}, []
    if "status" in exp and res.status_code not in exp["status"]:
        bad.append(f"HTTP {res.status_code}, expected {exp['status']}")
    for t in render(exp.get("text", []), ctx):
        if str(t) not in res.text:
            bad.append(f"text '{t}' not in the reply")
    if exp.get("json"):
        try:
            body = res.json()
        except ValueError:
            body = None
        for path, want in exp["json"].items():
            try:
                got = get_path(body, path)
            except KeyError:
                bad.append(f"'{path}' not in the reply")
                continue
            if got != render(want, ctx):
                bad.append(f"'{path}' is {got!r}, expected {render(want, ctx)!r}")
    return bad


def run_flow_once(flow, row, rec, args, tally):
    ctx = dict(row or {})
    for k, v in (flow.get("set") or {}).items():
        ctx[k] = render(v, ctx)
    label = f"{flow['name']}" + (f" [{next(iter(row.values()))}]" if row else "")
    print(f"\n=== {label}")
    for step in flow["steps"]:
        try:
            url = render(step["url"], ctx)
            headers = render(step.get("headers", {}), ctx)
            body = step.get("body")
            body = BODY_BUILDERS[body[1:]](ctx) if isinstance(body, str) and body.startswith("@") else render(body, ctx)
            query = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
            query.update(render(step.get("query", {}), ctx))
            auth = (str(lookup("AUTH_USER", ctx)), str(lookup("AUTH_PASS", ctx))) if step.get("auth") == "basic" else None
        except KeyError as e:
            print(f"[API] FAIL  {step['name']}: {e.args[0]}")
            tally["api_fail"] += 1
            return
        t0 = time.time()
        try:
            res = rec.call(step["api"], lambda: requests.request(step["method"], url, headers=headers, auth=auth, json=body, timeout=args.timeout),
                           request=body, query=query or None, name=f"{step['name']}", check=False)
        except requests.RequestException as e:
            print(f"[API] FAIL  {step['name']}: {type(e).__name__}: {str(e)[:200]}")
            tally["api_fail"] += 1
            return
        ms = int((time.time() - t0) * 1000)
        problems = check_reply(step, res, ctx)
        for name, path in ((step.get("save") or {}).items() if not problems else []):
            try:
                ctx[name] = get_path(res.json(), path)
            except (ValueError, KeyError):
                problems.append(f"could not read '{path}' from the reply to save {name}")
        if problems:
            print(f"[API] FAIL  {step['name']}  ({step['method']} {res.status_code}, {ms} ms)")
            for p in problems:
                print("          " + p)
            print("          reply: " + res.text[:300].replace("\n", " "))
            tally["api_fail"] += 1
            rec.records[-1]["status"] = res.status_code
            return                                   # the next steps need this one
        tally["api_ok"] += 1
        print(f"[API] PASS  {step['name']}  ({step['method']} {res.status_code}, {ms} ms)")
        if not args.no_db:
            tx = rec.check_last()
            if tx.failed(rec.checker.strict):
                tally["db_fail"] += 1
            else:
                tally["db_ok"] += 1


def main():
    ap = argparse.ArgumentParser(description="Run the APIs in FLOWS and check Spanner after each step.")
    ap.add_argument("--project"); ap.add_argument("--instance"); ap.add_argument("--database")
    ap.add_argument("--fake-db", help="dry run against a JSON file instead of Spanner")
    ap.add_argument("--csv", help="data for flows with \"data\": \"csv\" (columns promo, programId)")
    ap.add_argument("--iterations", type=int, default=1, help="how many times to run each flow (a CSV flow uses the next row each time)")
    ap.add_argument("--flow", action="append", help="run only flows whose name contains this text (repeatable)")
    ap.add_argument("--apis", help="JSON file with {\"flows\": [...]} to use instead of FLOWS")
    ap.add_argument("--mapping", help="JSON mapping file to use instead of MAPPING")
    ap.add_argument("--no-db", action="store_true", help="only run the APIs and write records.json (validate later with validate_spanner.py)")
    ap.add_argument("--strict", action="store_true", help="NULL in a column that is not asserted fails")
    ap.add_argument("--retry-seconds", type=float, default=5.0)
    ap.add_argument("--timeout", type=float, default=60.0, help="HTTP timeout in seconds")
    ap.add_argument("--records", default="records.json")
    ap.add_argument("--report", default="spanner-report", help="report name without extension")
    args = ap.parse_args()

    flows = json.load(open(args.apis))["flows"] if args.apis else FLOWS
    if args.flow:
        flows = [f for f in flows if any(x.lower() in f["name"].lower() for x in args.flow)]
    if not flows:
        sys.exit("No flow selected.")
    rows = None
    if any(f.get("data") == "csv" for f in flows):
        if not args.csv:
            sys.exit("A selected flow needs data: pass --csv <file> (columns promo, programId).")
        rows = list(csv.DictReader(open(args.csv, encoding="utf-8-sig")))

    if args.no_db:
        rec = Recorder(args.records)
    else:
        mapping_path = args.mapping
        if not mapping_path:
            mapping_path = os.path.join(tempfile.mkdtemp(), "mapping.json")
            json.dump(MAPPING, open(mapping_path, "w"), indent=1)
        if not args.fake_db and not (args.project and args.instance and args.database):
            sys.exit("Pass --project, --instance and --database (or --no-db, or --fake-db for a dry run).")
        rec = Recorder.live(mapping_path, file=args.records, project=args.project, instance=args.instance, database=args.database,
                            fake_db=args.fake_db, strict=args.strict, retry_seconds=args.retry_seconds)

    tally = {"api_ok": 0, "api_fail": 0, "db_ok": 0, "db_fail": 0}
    used = 0
    for flow in flows:
        for _ in range(max(1, args.iterations)):
            row = None
            if flow.get("data") == "csv":
                if used >= len(rows):
                    print(f"\n=== {flow['name']}: no unused CSV rows left, stopping this flow")
                    break
                row, used = rows[used], used + 1
            run_flow_once(flow, row, rec, args, tally)

    code = 0
    if args.no_db:
        rec.save()
        print(f"\nAPI steps: {tally['api_ok']} passed, {tally['api_fail']} failed. Records: {args.records}")
        print(f"Validate later: python validate_spanner.py --project P --instance I --database D --records {args.records} --mapping <mapping.json>")
    else:
        code = rec.finish(args.report)
        print(f"\nAPI steps: {tally['api_ok']} passed, {tally['api_fail']} failed.   Database checks: {tally['db_ok']} passed, {tally['db_fail']} failed.")
    sys.exit(1 if (code or tally["api_fail"]) else 0)


if __name__ == "__main__":
    main()
