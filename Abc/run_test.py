"""Usage: python run_test.py pin|viral
Env: PROJECT INSTANCE DATABASE PROGRAM_ID RELEASE_ID BASE_URL API_USER API_PASS
Optional: RATE DURATION ROLLBACK OFFSET (pin) CODE (viral) TOPUP (stock added mid-run)
"""
import os, re, subprocess, sys, time
from google.cloud import spanner
from google.cloud.spanner_v1 import param_types as T

mode = sys.argv[1]
TABLE = {"pin": "Lots", "viral": "Campaigns"}[mode]
KEY = {"pin": "code", "viral": "code, consumerid"}[mode]
# CHANGE column names here if yours differ
WHERE = "programid = @p AND releaseid = @r"
ACTIVE = "type IN ('RC', 'VC')"
db = (spanner.Client(project=os.environ["PROJECT"])
      .instance(os.environ["INSTANCE"]).database(os.environ["DATABASE"]))
P = {"p": os.environ["PROGRAM_ID"], "r": os.environ["RELEASE_ID"]}
PT = {"p": T.STRING, "r": T.STRING}


def query(sql, extra=None, extra_types=None):
    with db.snapshot() as s:
        return list(s.execute_sql(sql, params={**P, **(extra or {})},
                                  param_types={**PT, **(extra_types or {})}))


def snapshot():
    available, maximum, lowest = query(
        f"SELECT SUM(availablecount), SUM(maxredemptioncount), MIN(availablecount) FROM {TABLE} WHERE {WHERE}")[0]
    active = query(f"SELECT COUNT(*) FROM audit WHERE {WHERE} AND {ACTIVE}")[0][0]
    return available, maximum, lowest, active


before = snapshot()
if os.path.exists("results.log"):
    os.remove("results.log")
k6 = subprocess.run(["k6", "run", "--console-output=results.log", f"{mode}_test.js"])
time.sleep(60)
after = snapshot()

expected = {}  # txn -> True active, False not active, None unknown
with open("results.log") as f:
    for op, txn, code, ok in re.findall(r"TXN\|(\w+)\|([0-9a-f-]{36})\|(\d+)\|(\w+)\|END", f.read()):
        code = int(code)
        answered = code in (200, 400, 409, 422)
        if op == "PUT":
            expected[txn] = (ok == "true") if answered else None
        elif 200 <= code < 300:
            expected[txn] = False
        elif not answered:
            expected[txn] = None

ids, actual = list(expected), set()
for i in range(0, len(ids), 5000):
    actual |= {row[0] for row in query(
        f"SELECT transactionid FROM audit WHERE {WHERE} AND {ACTIVE} AND transactionid IN UNNEST(@ids)",
        {"ids": ids[i:i + 5000]}, {"ids": T.Array(T.STRING)})}

fail = []
lost = [t for t, e in expected.items() if e is True and t not in actual]
ghost = [t for t, e in expected.items() if e is False and t in actual]
if not actual:
    fail.append("No successful redemptions from this run: check setup")
if lost:
    fail.append(f"{len(lost)} told success but not redeemed in DB: {lost[:5]}")
if ghost:
    fail.append(f"{len(ghost)} told rejected/rolled back but redeemed in DB: {ghost[:5]}")
used = before[0] + int(os.environ.get("TOPUP", 0)) - after[0]
new = after[3] - before[3]
if used != new:
    fail.append(f"{TABLE} count dropped {used} but audit redemptions rose {new}")
if after[3] > after[1]:
    fail.append(f"Over max: {after[3]} redeemed, max {after[1]}")
if after[2] < 0:
    fail.append("Available count went negative")
dups = query(f"SELECT {KEY}, COUNT(*) FROM audit WHERE {WHERE} AND {ACTIVE} GROUP BY {KEY} HAVING COUNT(*) > 1")
if dups:
    fail.append(f"{len(dups)} duplicate redemptions, e.g. {dups[:3]}")

print(f"New redemptions: {new}, unknown outcomes: {sum(e is None for e in expected.values())}")
print("\n".join(fail) or "DATA CHECKS PASSED")
sys.exit(1 if fail or k6.returncode else 0)
