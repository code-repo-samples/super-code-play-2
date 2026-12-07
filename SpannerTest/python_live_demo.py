"""Offline demo of per-step checking. It replays the program-demo calls through Recorder.live against the fake database.
Run from the spanner-validator folder:   python examples/python_live_demo.py
With a real API and Spanner, replace the lambda by your HTTP call and pass project / instance / database instead of fake_db."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from spanner_recorder import Recorder

HERE = os.path.join(os.path.dirname(__file__), "program-demo")
calls = json.load(open(f"{HERE}/records.json"))["records"]


class Reply:                      # stands in for a requests.Response
    def __init__(self, status, body): self.status_code, self._b = status, body
    def json(self): return self._b


# The fixture rows carry old timestamps; stamp them "now" so the time-window check has something real to compare (the 2 deliberate faults stay).
import datetime, tempfile
db = json.load(open(f"{HERE}/fake_db.json"))
now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
for t in db["tables"].values():
    for r in t["rows"]:
        r["CreatedAt"] = r["UpdatedAt"] = now
tmp = os.path.join(tempfile.mkdtemp(), "db.json")
json.dump(db, open(tmp, "w"))

rec = Recorder.live(f"{HERE}/mapping.json", file="records-live.json", fake_db=tmp, retry_seconds=1, retry_interval=0.5)
for c in calls:
    rec.call(c["api"], lambda c=c: Reply(c["status"], c["response"]), request=c["request"], query=c["query"], name=c["name"])
sys.exit(rec.finish("report-live"))
