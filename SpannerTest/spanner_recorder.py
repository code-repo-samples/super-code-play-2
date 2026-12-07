"""Records API calls for validate_spanner.py, and (optionally) checks Spanner right after each call. Any Python HTTP client works.

A) Record now, validate at the end (the original way):
    rec = Recorder("records.json")
    r = rec.call("POST /programs", lambda: requests.post(url, json=body, headers=h), request=body)
    rec.call("POST /releases", lambda: requests.post(url, params={"programId": pid}, json=b2), request=b2, query={"programId": pid})
    rec.save()
    rec.validate(mapping="mapping.json", project="p", instance="i", database="d")      # 0 / 1 / 2 like the command line

B) Check every step right after the call:
    rec = Recorder.live("mapping.json", project="p", instance="i", database="d", fail_fast=True)
    r = rec.call("POST /programs", lambda: requests.post(url, json=body), request=body)     # prints PASS / FAIL for this step,
    ...                                                                                     # raises SpannerCheckFailed if fail_fast
    code = rec.finish("spanner-report")       # saves records.json and writes one HTML + CSV report for all steps
"""
import datetime as _dt
import json


def _now():
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class SpannerCheckFailed(AssertionError):
    """A step's database check failed (only raised with fail_fast=True)."""


class Recorder:
    def __init__(self, file="records.json", checker=None, fail_fast=False, quiet=False):
        self.file, self.records, self.checker, self.fail_fast, self.quiet = file, [], checker, fail_fast, quiet
        self.last = None            # result of the last step check (validate_spanner.TxOut)

    @classmethod
    def live(cls, mapping, file="records.json", fail_fast=False, quiet=False, **spanner):
        """spanner = project=, instance=, database=  (or fake_db=path for a dry run), plus strict=, retry_seconds=, window_slack_seconds="""
        from validate_spanner import LiveValidator
        return cls(file, LiveValidator(mapping, **spanner), fail_fast, quiet)

    def call(self, api, send, request=None, query=None, name=None, check=None, fail_fast=None):
        """api = 'POST /programs' (the key in the mapping file). send = function that makes the HTTP call and returns the response.
        check: True / False to force or skip the database check for this step (default: check when a checker exists)."""
        start = _now()
        res = send()
        end = _now()
        try:
            body = res.json()
        except Exception:
            body = getattr(res, "text", None)
        rec = {"api": api, "name": name or api, "start": start, "end": end,
               "status": getattr(res, "status_code", None), "request": request, "query": query, "response": body}
        self.records.append(rec)
        if self.checker is not None and (check is None or check):
            self.check_last(fail_fast)
        return res

    def check_last(self, fail_fast=None):
        """Run the database check for the most recent call (use with call(..., check=False) when you want to verify the API reply first)."""
        from validate_spanner import problems
        rec = self.records[-1]
        tx = self.last = self.checker.check(rec)
        bad = tx.failed(self.checker.strict)
        if not self.quiet:
            print(f"[Spanner] {'FAIL' if bad else 'PASS'}  {rec['name']}")
            for line in (problems(tx, self.checker.strict) if bad else []):
                print("          " + line)
        if bad and (self.fail_fast if fail_fast is None else fail_fast):
            raise SpannerCheckFailed("\n".join(problems(tx, self.checker.strict)))
        return tx

    def save(self):
        with open(self.file, "w", encoding="utf-8") as f:
            json.dump({"records": self.records}, f, indent=2, default=str)
        return self.file

    def finish(self, out="spanner-report"):
        """Live mode: saves the records and writes the combined report. Returns 0 (all passed) or 1."""
        self.save()
        return self.checker.report(out)

    def validate(self, mapping, out="spanner-report", **spanner):
        """The original way: after the whole run."""
        import validate_spanner
        self.save()
        args = ["--records", self.file, "--mapping", mapping, "--out", out]
        for k in ("project", "instance", "database", "fake_db"):
            if spanner.get(k):
                args += ["--" + k.replace("_", "-"), spanner[k]]
        return validate_spanner.main(args)
