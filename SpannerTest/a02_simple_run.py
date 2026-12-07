"""Plain Python: call your APIs with requests, and after each call ask Spanner whether the data landed.
   pip install requests google-cloud-spanner
   export PROGRAM_MGMT_SERVICE=https://host/api/program-mgmt  ENDPOINT=https://host/pcservices/rest/v7  COOKIE='...'  AUTH_USER=u  AUTH_PASS=p
   python simple_run.py pins.csv                      (add --fake-db file.json to try it without Spanner)"""
import csv, os, random, string, sys, uuid
import requests
from spanner_recorder import Recorder

PROGRAMS = os.environ["PROGRAM_MGMT_SERVICE"]
PINCODES = os.environ["ENDPOINT"] + "/pincodes"
HEADERS = {"content-type": "application/json", "Cookie": os.environ["COOKIE"]}
AUTH = (os.environ.get("AUTH_USER", ""), os.environ.get("AUTH_PASS", ""))

# What should be in Spanner after each call. $request / $response / $query = what you sent / got back / put in `query=`.
# Table and column names are examples: change them to yours.
MAPPING = {
    "POST /programs": [{"table": "Program", "key": "$response.id", "commitTimestamp": "CreatedAt",
                        "expected": {"Name": "$request.programSummary.name", "Country": "$request.programSummary.country",
                                     "MaxCount": "$request.codeDescriptor.maxCount"}}],
    "GET /programs": [{"table": "Program", "operation": "read", "key": "$query.programId",
                       "expected": {"Name": "$response.programSummary.name"}}],
    "PUT /pincodes": [{"table": "Pincode", "operation": "update", "key": "$query.promo", "commitTimestamp": "UpdatedAt",
                       "expected": {"Status": "REDEEMED", "ConsumerId": "$query.consumerId", "TransactionId": "$query.transactionId"}}],
    "GET /pincodes": [{"table": "Pincode", "operation": "read", "key": "$query.promo",
                       "expected": {"Status": "$response.status"}}],
    "DELETE /pincodes": [{"table": "Pincode", "operation": "update", "key": "$query.promo", "commitTimestamp": "UpdatedAt",
                          "expected": {"Status": "AVAILABLE", "ConsumerId": "$NULL"}}],
}

fake = sys.argv[sys.argv.index("--fake-db") + 1] if "--fake-db" in sys.argv else None
rec = Recorder.live(MAPPING, fake_db=fake, project=os.environ.get("SPANNER_PROJECT"), instance=os.environ.get("SPANNER_INSTANCE"),
                    database=os.environ.get("SPANNER_DATABASE"))


# ---- 1. program: create, then read it back ----------------------------------------------------------------------
body = {"programSummary": {"name": "Promotion_" + "".join(random.choices(string.ascii_lowercase, k=6)), "description": "",
                           "startDate": "2027-01-18T00:00:00.000Z", "endDate": "2027-07-01T00:00:00.000Z", "country": "US",
                           "ownerGroup": "44444444-4444-4444-8444-000000000001", "localStartTimezone": "UTC", "localEndTimezone": "UTC"},
        "codeDescriptor": {"profanityCheckEnabled": False, "luhnsChecksumEnabled": False, "length": 10, "prefix": "", "maxCount": 10000, "pointValue": 0, "dictionaryIds": [],
                           "characterSet": {"numbers": [{"code": c, "synonym": "", "id": str(uuid.uuid4()), "checked": True} for c in string.digits]}}}

r = rec.call("POST /programs", lambda: requests.post(f"{PROGRAMS}/programs", json=body, headers=HEADERS), request=body)
assert r.status_code in (200, 201), r.text
program_id = r.json()["id"]

r = rec.call("GET /programs", lambda: requests.get(f"{PROGRAMS}/programs/{program_id}", headers=HEADERS), query={"programId": program_id})
assert r.status_code == 200, r.text


# ---- 2. pincodes: redeem, check status, unredeem. One CSV row (promo, programId) per round, never reused ------------
for row in csv.DictReader(open(sys.argv[1])):
    ids = {"consumerId": str(uuid.uuid4()), "transactionId": str(uuid.uuid4())}
    params = {**ids, "programId": row["programId"]}
    url = f"{PINCODES}/{row['promo']}.json"
    q = {**params, "promo": row["promo"]}

    r = rec.call("PUT /pincodes", lambda: requests.put(url, params=params, auth=AUTH), query=q)
    assert r.status_code == 200 and r.json()["status"] == "REDEEMED", r.text

    r = rec.call("GET /pincodes", lambda: requests.get(url, params=params, auth=AUTH), query=q)
    assert r.status_code == 200 and r.json()["status"] == "REDEEMED", r.text

    r = rec.call("DELETE /pincodes", lambda: requests.delete(url, params=params, auth=AUTH), query=q)
    assert r.status_code == 200, r.text

sys.exit(rec.finish("spanner-report"))          # HTML + CSV of every step; exit 1 if any Spanner check failed
