import csv, json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import validate_spanner as v

HERE = os.path.dirname(__file__)
DB = {"tables": {
    "T": {"columns": {"Id": "STRING(36)", "N": "INT64", "F": "FLOAT64", "Price": "NUMERIC", "Ok": "BOOL", "Raw": "BYTES(MAX)", "D": "DATE",
                      "Ts": "TIMESTAMP", "Arr": "ARRAY<INT64>", "J": "JSON", "S": "STRING(MAX)", "Gen": "STRING(36)", "Nul": "STRING(10)"},
          "pk": ["Id"], "rows": [{"Id": "a", "N": 5, "F": 0.1, "Price": "10.50", "Ok": True, "Raw": "aGk=", "D": "2027-01-02", "Ts": "2026-12-04T10:00:00.123456Z",
                                  "Arr": [1, 2], "J": {"x": [1]}, "S": "", "Gen": "g-1", "Nul": None}]},
    "C": {"columns": {"A": "INT64", "B": "STRING(5)", "V": "STRING(5)"}, "pk": ["A", "B"], "rows": [{"A": 1, "B": "x", "V": "1x"}, {"A": 1, "B": "y", "V": "1y"}]},
}}


def run(checks, extra=(), db=DB, tx_extra=None):
    d = tempfile.mkdtemp()
    open(f"{d}/db.json", "w").write(json.dumps(db))
    tx = {"name": "t", "api": "POST /x", "payload": {"n": 5, "ts": "2026-12-04T05:00:00.123456-05:00"}, "checks": checks}
    tx.update(tx_extra or {})
    open(f"{d}/e.json", "w").write(json.dumps({"transactions": [tx]}))
    rc = v.main(["--fake-db", f"{d}/db.json", "--input", f"{d}/e.json", "--out", f"{d}/r", "--retry-seconds", "0", *extra])
    rows = list(csv.DictReader(open(f"{d}/r.csv", encoding="utf-8-sig")))
    return rc, {r["column"]: r["result"] for r in rows}, rows


class T(unittest.TestCase):
    def test_all_types_match(self):
        rc, res, _ = run([{"table": "T", "operation": "insert", "key": "a", "expected": {
            "N": "$payload.n", "F": 0.1, "Price": 10.5, "Ok": True, "Raw": "aGk=", "D": "2027-01-02", "Ts": "$payload.ts", "Arr": [1, 2],
            "J": {"x": [1]}, "S": "", "Gen": "$REGEX:^g-\\d$", "Nul": "$NULL"}}])
        self.assertEqual(rc, 0, res)
        self.assertEqual(res["Id"], "MATCH"); self.assertEqual(res["Ts"], "MATCH")

    def test_mismatch_and_noncolumn_and_notfound(self):
        rc, res, _ = run([{"table": "T", "operation": "insert", "key": "a", "expected": {"N": 6, "Nope": 1}}])
        self.assertEqual(rc, 1); self.assertEqual(res["N"], "MISMATCH"); self.assertEqual(res["Nope"], "NO COLUMN")
        rc, res, _ = run([{"table": "T", "operation": "insert", "key": "zzz", "expected": {}}])
        self.assertEqual((rc, res["(row)"]), (1, "NOT FOUND"))

    def test_populated_empty_and_strict(self):
        rc, res, _ = run([{"table": "T", "operation": "insert", "key": "a", "expected": {"N": 5}}])
        self.assertEqual(rc, 0); self.assertEqual(res["Nul"], "EMPTY"); self.assertEqual(res["S"], "POPULATED")
        rc, _, _ = run([{"table": "T", "operation": "insert", "key": "a", "expected": {"N": 5}}], ["--strict"])
        self.assertEqual(rc, 1)

    def test_delete(self):
        rc, res, _ = run([{"table": "T", "operation": "delete", "key": "gone"}]); self.assertEqual((rc, res["(row)"]), (0, "MATCH"))
        rc, res, _ = run([{"table": "T", "operation": "delete", "key": "a"}]); self.assertEqual((rc, res["(row)"]), (1, "MISMATCH"))

    def test_key_from_expected_and_prefix(self):
        rc, res, _ = run([{"table": "T", "operation": "insert", "expected": {"Id": "a", "N": 5}}]); self.assertEqual(rc, 0)
        rc, res, _ = run([{"table": "C", "operation": "insert", "key": {"A": 1}, "expected": {}}])
        self.assertEqual((rc, res["(row)"]), (1, "ERROR"))              # prefix matches two rows
        rc, res, _ = run([{"table": "C", "operation": "insert", "key": {"B": "x"}, "expected": {}}]); self.assertEqual(res["(check)"], "ERROR")
        rc, res, _ = run([{"table": "C", "operation": "insert", "key": [1, "y"], "expected": {"V": "1y"}}]); self.assertEqual(rc, 0)

    def test_window(self):
        w = {"start": "2026-12-04T10:00:00Z", "end": "2026-12-04T10:00:01Z"}
        ok = [{"table": "T", "operation": "insert", "key": "a", "commitTimestamp": "Ts", "expected": {}}]
        self.assertEqual(run(ok, tx_extra=w)[0], 0)
        self.assertEqual(run(ok, tx_extra={"start": "2026-12-04T11:00:00Z", "end": "2026-12-04T11:00:01Z"})[0], 1)
        self.assertEqual(run(ok, ["--window-slack-seconds", "0"], tx_extra={"start": "2026-12-04T10:00:00.2Z", "end": "2026-12-04T10:00:01Z"})[0], 1)

    def test_injection_like_names_rejected(self):
        rc, res, _ = run([{"table": "T; DROP TABLE T", "operation": "insert", "key": "a", "expected": {}}])
        self.assertEqual((rc, res["(check)"]), (1, "ERROR"))
        rc, res, _ = run([{"table": "T", "operation": "insert", "key": "a", "expected": {"N`; DROP": 1}}]); self.assertEqual(res["N`; DROP"], "NO COLUMN")

    def test_retry_sees_late_row(self):
        db = json.loads(json.dumps(DB)); db["tables"]["T"]["rows"][0]["_visible_after_s"] = 1.2
        d = tempfile.mkdtemp(); open(f"{d}/db.json", "w").write(json.dumps(db))
        open(f"{d}/e.json", "w").write(json.dumps([{"name": "t", "checks": [{"table": "T", "operation": "insert", "key": "a", "expected": {"N": 5}}]}]))
        self.assertEqual(v.main(["--fake-db", f"{d}/db.json", "--input", f"{d}/e.json", "--out", f"{d}/r", "--retry-seconds", "5", "--retry-interval", "0.3"]), 0)

    def test_csv_formula_guard(self):
        db = json.loads(json.dumps(DB)); db["tables"]["T"]["rows"][0]["S"] = "=HYPERLINK(1)"
        _, _, rows = run([{"table": "T", "operation": "insert", "key": "a", "expected": {}}], db=db)
        self.assertTrue([r for r in rows if r["column"] == "S"][0]["actual"].startswith("'="))

    def test_records_and_mapping_demo(self):
        d = os.path.join(HERE, "..", "examples", "program-demo")
        out = tempfile.mkdtemp() + "/r"
        rc = v.main(["--fake-db", f"{d}/fake_db.json", "--records", f"{d}/records.json", "--mapping", f"{d}/mapping.json", "--out", out, "--retry-seconds", "0"])
        self.assertEqual(rc, 1)
        rows = list(csv.DictReader(open(out + ".csv", encoding="utf-8-sig")))
        bad = {(r["table"], r["column"]) for r in rows if r["result"] == "MISMATCH"}
        self.assertEqual(bad, {("Program", "RealTimeEnabled"), ("Batch", "ReleaseId")})
        self.assertTrue(any(r["table"] == "Release" and r["column"] == "ProgramId" and r["result"] == "MATCH" for r in rows))

    def test_reads_k6_console_output_lines(self):
        line = 'time="2026-12-05T09:41:04-05:00" level=info msg="{\\"_rec\\":\\"spanner\\",\\"api\\":\\"POST /x\\",\\"response\\":{\\"id\\":\\"a\\"}}"'
        noise = 'time="t" level=error msg="{\\"level\\":\\"ERROR\\",\\"txn\\":\\"01\\"}"'
        recs = v.records_from_lines(line + "\n" + noise + "\n" + 'time="t" level=info msg=plain')
        self.assertEqual([r["api"] for r in recs], ["POST /x"])
        self.assertEqual(recs[0]["response"]["id"], "a")

    def test_live_per_step_check_and_fail_fast(self):
        import datetime, json as j
        sys.path.insert(0, os.path.join(HERE, ".."))
        from spanner_recorder import Recorder, SpannerCheckFailed
        d = os.path.join(HERE, "..", "examples", "program-demo")
        db = j.load(open(f"{d}/fake_db.json")); now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
        for t in db["tables"].values():
            for r in t["rows"]: r["CreatedAt"] = r["UpdatedAt"] = now
        tmp = tempfile.mkdtemp(); j.dump(db, open(f"{tmp}/db.json", "w"))
        recs = j.load(open(f"{d}/records.json"))["records"]

        class R:
            def __init__(s, c): s.status_code, s.c = c["status"], c
            def json(s): return s.c["response"]
        rec = Recorder.live(f"{d}/mapping.json", file=f"{tmp}/rec.json", fake_db=f"{tmp}/db.json", retry_seconds=0, quiet=True)
        verdicts = []
        for c in recs:
            rec.call(c["api"], lambda c=c: R(c), request=c["request"], query=c["query"]); verdicts.append(rec.last.failed(False))
        self.assertEqual(verdicts, [False, True, False, False, False, True, False])       # program (RealTimeEnabled) and batch (ReleaseId)
        self.assertEqual(rec.finish(f"{tmp}/rep"), 1)
        self.assertTrue(os.path.exists(f"{tmp}/rep.html") and os.path.exists(f"{tmp}/rec.json"))
        strict = Recorder.live(f"{d}/mapping.json", file=f"{tmp}/r2.json", fake_db=f"{tmp}/db.json", retry_seconds=0, quiet=True, fail_fast=True)
        strict.call(recs[0]["api"], lambda: R(recs[0]), request=recs[0]["request"])           # organization passes
        with self.assertRaises(SpannerCheckFailed):
            strict.call(recs[1]["api"], lambda: R(recs[1]), request=recs[1]["request"])

    def test_read_operation_compares_get_response_with_table(self):
        d = tempfile.mkdtemp(); json.dump(DB, open(f"{d}/db.json", "w")); json.dump({"GET /t/{id}": [{"table": "T", "operation": "read", "key": "$query.id", "expected": {"N": "$response.n", "S": "$response.s"}}]}, open(f"{d}/m.json", "w"))
        for resp, want in (({"n": 5, "s": ""}, 0), ({"n": 6, "s": ""}, 1)):
            json.dump({"records": [{"api": "GET /t/{id}", "status": 200, "query": {"id": "a"}, "response": resp}]}, open(f"{d}/r.json", "w"))
            self.assertEqual(v.main(["--fake-db", f"{d}/db.json", "--records", f"{d}/r.json", "--mapping", f"{d}/m.json", "--out", f"{d}/o", "--retry-seconds", "0"]), want)

    def test_unmapped_api_is_flagged(self):
        d = tempfile.mkdtemp()
        json.dump({"records": [{"api": "POST /unknown", "response": {"id": "x"}}]}, open(f"{d}/r.json", "w")); json.dump({}, open(f"{d}/m.json", "w"))
        json.dump(DB, open(f"{d}/db.json", "w"))
        rc = v.main(["--fake-db", f"{d}/db.json", "--records", f"{d}/r.json", "--mapping", f"{d}/m.json", "--out", f"{d}/o", "--retry-seconds", "0"])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
