#!/usr/bin/env python3
"""
validate_spanner.py - check what an API call really wrote to Google Cloud Spanner.

The API tests (Playwright, etc.) write an expected.json. This program reads every table named in it, compares the
asserted columns, lists every other column as POPULATED / EMPTY, and writes an HTML + CSV report. Exit code 1 if
anything fails (0 = all good, 2 = could not run: bad input, no connection).

  pip install google-cloud-spanner
  gcloud auth application-default login            (or any other application default credentials)
  python validate_spanner.py --project P --instance I --database D --input expected.json --out report

See README.md for the expected.json format. No user text is ever put into SQL: rows are read with the Spanner Read API
(table and column names are checked against INFORMATION_SCHEMA) and the schema queries use query parameters.
"""
from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
import glob
import html
import json
import math
import os
import re
import sys
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

UTC = dt.timezone.utc
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
FAIL_RESULTS = {"MISMATCH", "NO COLUMN", "NOT FOUND", "ERROR"}
RESULT_ORDER = ["MATCH", "MISMATCH", "NO COLUMN", "NOT FOUND", "ERROR", "POPULATED", "EMPTY"]


class BadValue(Exception):
    """An expected value / key / path that cannot be used."""


# ---------------------------------------------------------------------------------------------------------------
# Types and value parsing
# ---------------------------------------------------------------------------------------------------------------
def base_type(t: str) -> str:
    t = t.strip().upper()
    if t.startswith("ARRAY<"):
        return "ARRAY"
    return re.split(r"[(<]", t, maxsplit=1)[0]


def array_inner(t: str) -> str:
    return t.strip()[6:-1]


_TS = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?)?\s*(Z|[+-]\d{2}(?::?\d{2})?)?$", re.I)


def parse_ts(v: Any) -> dt.datetime:
    """ISO-8601 string, epoch milliseconds / seconds, or datetime -> aware UTC datetime (microsecond precision)."""
    if isinstance(v, dt.datetime):
        d = v
    elif isinstance(v, bool):
        raise BadValue("not a timestamp")
    elif isinstance(v, (int, float)) or (isinstance(v, str) and re.fullmatch(r"-?\d{9,}(\.\d+)?", v.strip())):
        x = float(v)
        d = dt.datetime.fromtimestamp(x / 1000.0 if abs(x) > 1e11 else x, UTC)
    elif isinstance(v, str):
        m = _TS.match(v.strip())
        if not m:
            raise BadValue(f"cannot read '{v}' as a timestamp")
        y, mo, da, h, mi, s, frac, tz = m.groups()
        micro = int(((frac or "") + "000000")[:6])
        d = dt.datetime(int(y), int(mo), int(da), int(h or 0), int(mi or 0), int(s or 0), micro)
        if tz and tz.upper() != "Z":
            sign = 1 if tz[0] == "+" else -1
            digits = tz[1:].replace(":", "")
            off = dt.timedelta(hours=int(digits[:2]), minutes=int(digits[2:4] or 0))
            d = d.replace(tzinfo=dt.timezone(sign * off))
    else:
        raise BadValue("not a timestamp")
    if d.tzinfo is None:
        d = d.replace(tzinfo=UTC)
    return d.astimezone(UTC)


def parse_date(v: Any) -> dt.date:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v.strip()):
        return dt.date.fromisoformat(v.strip())
    raise BadValue(f"cannot read '{v}' as a date")


def plain(v: Any) -> Any:
    """Spanner JSON values (JsonObject) and nested containers -> plain Python."""
    if hasattr(v, "serialize") and not isinstance(v, (str, bytes)):
        try:
            return json.loads(v.serialize())
        except Exception:
            pass
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    return v


def shown(v: Any) -> str:
    """Full text form of a value, used for display, regex matchers and before/after comparison."""
    if v is None:
        return "NULL"
    if isinstance(v, dt.datetime):
        d = v if v.tzinfo else v.replace(tzinfo=UTC)
        s = d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
        ns = getattr(v, "nanosecond", None)
        frac = f"{ns:09d}".rstrip("0") if ns is not None else f"{v.microsecond:06d}".rstrip("0")
        return s + ("." + frac if frac else "") + "Z"
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return base64.b64encode(bytes(v)).decode()
    if isinstance(v, (dict, list)) or hasattr(v, "serialize"):
        return json.dumps(plain(v), sort_keys=True, separators=(",", ":"), default=str)
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def key_value(stype: str, v: Any) -> Any:
    """JSON value from expected.json -> Python value usable in a Spanner key."""
    b = base_type(stype)
    try:
        if b in ("INT64", "ENUM"):
            if isinstance(v, bool) or (isinstance(v, float) and v != int(v)):
                raise ValueError
            return int(v)
        if b in ("FLOAT64", "FLOAT32"):
            return float(v)
        if b == "BOOL":
            return v if isinstance(v, bool) else {"true": True, "false": False}[str(v).lower()]
        if b == "STRING":
            return v if isinstance(v, str) else str(v)
        if b == "TIMESTAMP":
            return parse_ts(v)
        if b == "DATE":
            return parse_date(v)
        if b == "BYTES":
            return base64.b64decode(v, validate=True)
        if b == "NUMERIC":
            return Decimal(str(v))
    except (ValueError, KeyError, InvalidOperation, TypeError) as e:
        raise BadValue(f"key value {v!r} is not a valid {stype}") from e
    raise BadValue(f"key column type {stype} is not supported")


def typed_equal(expected: Any, actual: Any, stype: str) -> bool:
    b = base_type(stype)
    if b in ("INT64", "ENUM"):
        if isinstance(expected, bool):
            return False
        try:
            return int(expected) == int(actual) and (not isinstance(expected, float) or expected == int(expected))
        except (ValueError, TypeError):
            return False
    if b in ("FLOAT64", "FLOAT32"):
        try:
            e, a = float(expected), float(actual)
        except (ValueError, TypeError):
            return False
        if math.isnan(e) or math.isnan(a):
            return math.isnan(e) and math.isnan(a)
        return math.isclose(e, a, rel_tol=1e-6 if b == "FLOAT32" else 1e-12, abs_tol=1e-12)
    if b == "NUMERIC":
        try:
            return Decimal(str(expected)) == Decimal(str(actual))
        except InvalidOperation:
            return False
    if b == "BOOL":
        e = expected if isinstance(expected, bool) else {"true": True, "false": False}.get(str(expected).lower())
        return e is not None and e == bool(actual)
    if b == "STRING":
        return (expected if isinstance(expected, str) else shown(expected)) == actual
    if b == "BYTES":
        a = actual if isinstance(actual, (bytes, bytearray)) else base64.b64decode(actual)
        return base64.b64decode(expected) == bytes(a)
    if b == "DATE":
        return parse_date(expected) == parse_date(actual)
    if b == "TIMESTAMP":
        return parse_ts(expected) == parse_ts(actual)
    if b == "JSON":
        e = json.loads(expected) if isinstance(expected, str) else expected
        return plain(e) == plain(actual)
    if b == "ARRAY":
        if not isinstance(expected, list) or not isinstance(actual, (list, tuple)) or len(expected) != len(actual):
            return False
        inner = array_inner(stype)
        return all((e is None and a is None) or (e is not None and a is not None and typed_equal(e, a, inner)) for e, a in zip(expected, actual))
    return shown(expected) == shown(actual)


def compare(expected: Any, actual: Any, stype: str) -> bool:
    """Special values: $NOT_NULL  $NULL  $ANY  $REGEX:<pattern>  ($$text = the literal text $text)."""
    if isinstance(expected, str) and expected.startswith("$"):
        if expected.startswith("$$"):
            expected = expected[1:]
        else:
            name, _, arg = expected.partition(":")
            if name == "$ANY":
                return True
            if name == "$NOT_NULL":
                return actual is not None
            if name == "$NULL":
                return actual is None
            if name == "$REGEX":
                try:
                    return actual is not None and re.search(arg, shown(actual)) is not None
                except re.error as e:
                    raise BadValue(f"bad regex: {e}") from e
            raise BadValue(f"unknown special value {expected}")
    if expected is None:
        return actual is None
    if actual is None:
        return False
    try:
        return typed_equal(expected, actual, stype)
    except (BadValue, ValueError, TypeError, base64.binascii.Error):
        raise BadValue(f"expected value {expected!r} cannot be compared with type {stype}")


_REF = re.compile(r"^\$(payload|request|response|query)(?=$|[.\[])")


def ref_get(ctx: dict, ref: str) -> Any:
    """'$response.data.id' / '$request.items[0].sku' / '$query.programId' -> value from what the test recorded."""
    m = _REF.match(ref)
    path = ref[m.end():]
    pos, cur = 0, ctx.get(m.group(1))
    for t in re.finditer(r"\.([^.\[\]]+)|\[(\d+)\]", path):
        if t.start() != pos:
            break
        pos = t.end()
        try:
            cur = cur[t.group(1)] if t.group(1) is not None else cur[int(t.group(2))]
        except (KeyError, IndexError, TypeError):
            raise BadValue(f"{ref} not found in the recorded {m.group(1)}")
    if pos != len(path):
        raise BadValue(f"cannot read reference {ref}")
    return cur


def make_ctx(tx: dict) -> dict:
    req = tx.get("request", tx.get("payload"))
    return {"payload": req, "request": req, "response": tx.get("response"), "query": tx.get("query")}


def resolve_refs(v: Any, ctx: dict) -> Any:
    if isinstance(v, str) and _REF.match(v):
        return ref_get(ctx, v)
    if isinstance(v, dict):
        return {k: resolve_refs(x, ctx) for k, x in v.items()}
    if isinstance(v, list):
        return [resolve_refs(x, ctx) for x in v]
    return v


# ---------------------------------------------------------------------------------------------------------------
# Database access (real Spanner, and a JSON file for dry runs / self tests)
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class TableInfo:
    name: str
    columns: "OrderedDict[str, str]" = field(default_factory=OrderedDict)    # column -> Spanner type, in table order
    nullable: dict = field(default_factory=dict)
    pk: list = field(default_factory=list)


class SpannerBackend:
    def __init__(self, project: str, instance: str, database: str):
        try:
            from google.cloud import spanner
            from google.cloud.spanner_v1 import KeyRange, KeySet, param_types
        except ImportError:
            raise SystemExit("google-cloud-spanner is not installed. Run: pip install google-cloud-spanner")
        self._KeySet, self._KeyRange, self._pt = KeySet, KeyRange, param_types
        client = spanner.Client(project=project)                       # application default credentials / SPANNER_EMULATOR_HOST
        self.db = client.instance(instance).database(database)
        self.db.reload()
        dialect = str(getattr(self.db, "database_dialect", "")).upper()
        if "POSTGRES" in dialect:
            raise SystemExit("PostgreSQL-dialect databases are not supported yet (GoogleSQL only).")

    def schema(self, tables: list) -> dict:
        out = {t: TableInfo(t) for t in tables}
        if not tables:
            return {}
        params, types = {"t": list(tables)}, {"t": self._pt.Array(self._pt.STRING)}
        with self.db.snapshot() as snap:
            for t, c, ty, nul in snap.execute_sql(
                "SELECT table_name, column_name, spanner_type, is_nullable FROM information_schema.columns "
                "WHERE table_schema = '' AND table_name IN UNNEST(@t) ORDER BY table_name, ordinal_position", params, types):
                out[t].columns[c] = ty
                out[t].nullable[c] = nul == "YES"
            for t, c in snap.execute_sql(
                "SELECT table_name, column_name FROM information_schema.index_columns "
                "WHERE table_schema = '' AND index_name = 'PRIMARY_KEY' AND table_name IN UNNEST(@t) ORDER BY table_name, ordinal_position",
                params, types):
                out[t].pk.append(c)
        return {t: i for t, i in out.items() if i.columns}

    def read(self, table: str, columns: list, key: list, prefix: bool) -> list:
        keyset = self._KeySet(ranges=[self._KeyRange(start_closed=key, end_closed=key)]) if prefix else self._KeySet(keys=[key])
        with self.db.snapshot() as snap:                                 # strong read
            rows = list(snap.read(table, columns, keyset, limit=2))
        return [dict(zip(columns, r)) for r in rows]


class FakeBackend:
    """Reads a JSON file instead of Spanner: {"tables": {"T": {"columns": {"C": "STRING(36)"}, "pk": ["C"], "rows": [{...}]}}}.
    A row may carry "_visible_after_s": it is hidden until that many seconds after start (to test the retry)."""

    def __init__(self, path: str):
        self.path, self.mtime, self.tables = path, None, {}
        self._refresh()
        self.t0 = time.monotonic()

    def _refresh(self):
        m = os.stat(self.path).st_mtime_ns
        if m != self.mtime:
            for _ in range(5):                       # the file may be mid-write when a mock API updates it
                try:
                    with open(self.path, encoding="utf-8") as f:
                        self.tables = json.load(f)["tables"]
                    break
                except json.JSONDecodeError:
                    time.sleep(0.05)
            self.mtime = m

    def schema(self, tables: list) -> dict:
        self._refresh()
        out = {}
        for t in tables:
            d = self.tables.get(t)
            if d:
                out[t] = TableInfo(t, OrderedDict(d["columns"]), {c: True for c in d["columns"]}, list(d["pk"]))
        return out

    def _py(self, stype: str, v: Any) -> Any:
        if v is None:
            return None
        b = base_type(stype)
        if b == "TIMESTAMP":
            return parse_ts(v)
        if b == "DATE":
            return parse_date(v)
        if b == "BYTES":
            return base64.b64decode(v)
        if b == "NUMERIC":
            return Decimal(str(v))
        return v

    def read(self, table: str, columns: list, key: list, prefix: bool) -> list:
        self._refresh()
        d = self.tables[table]
        pkcols = d["pk"][: len(key)]
        out = []
        for r in d["rows"]:
            if r.get("_visible_after_s", 0) > time.monotonic() - self.t0:
                continue
            if all(self._py(d["columns"][c], r.get(c)) == k for c, k in zip(pkcols, key)):
                out.append({c: self._py(d["columns"][c], r.get(c)) for c in columns})
        return out[:2]


# ---------------------------------------------------------------------------------------------------------------
# Validation engine
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class Line:
    column: str
    stype: str = ""
    expected: str = ""
    actual: str = ""
    result: str = ""
    note: str = ""
    before: str = ""
    change: str = ""


@dataclass
class CheckOut:
    table: str
    operation: str
    key_text: str
    lines: list = field(default_factory=list)


@dataclass
class TxOut:
    name: str
    api: str
    window: str
    checks: list = field(default_factory=list)
    note: str = ""
    call: dict = field(default_factory=dict)      # what the test recorded: request, query, response, status

    def counts(self) -> dict:
        c = {r: 0 for r in RESULT_ORDER}
        for ch in self.checks:
            for ln in ch.lines:
                c[ln.result] = c.get(ln.result, 0) + 1
        return c

    def failed(self, strict: bool) -> bool:
        c = self.counts()
        return not self.checks or any(c[r] for r in FAIL_RESULTS) or (strict and c["EMPTY"] > 0)


def line_fails(line: Line, strict: bool) -> bool:
    return line.result in FAIL_RESULTS or (strict and line.result == "EMPTY")


def before_id(table: str, key_map: dict) -> str:
    return table + "|" + json.dumps({k: shown(v) for k, v in key_map.items()}, sort_keys=True)


def build_key(chk: dict, expected: dict, info: TableInfo, payload: Any):
    """Primary key from the schema. The check gives the key values (dict, list or single value); if it gives none,
    key columns found in `expected` are used. Returns (values, is_prefix, {column: value})."""
    raw = chk.get("key")
    pk = info.pk
    if not pk:
        raise BadValue("table has no primary key information")
    if raw is None:
        raw = {c: expected[c] for c in pk if c in expected and not (isinstance(expected[c], str) and expected[c].startswith("$") and not expected[c].startswith("$$"))}
    raw = resolve_refs(raw, payload)
    if isinstance(raw, dict):
        given = dict(raw)
    elif isinstance(raw, list):
        given = dict(zip(pk, raw))
        if len(raw) > len(pk):
            raise BadValue(f"key has {len(raw)} values but the primary key has {len(pk)} columns ({', '.join(pk)})")
    else:
        given = {pk[0]: raw}
    unknown = [c for c in given if c not in pk]
    if unknown:
        raise BadValue(f"{', '.join(unknown)} is not part of the primary key ({', '.join(pk)})")
    vals, key_map = [], OrderedDict()
    for c in pk:
        if c not in given:
            break
        vals.append(key_value(info.columns[c], given[c]))
        key_map[c] = vals[-1]
    if not vals:
        raise BadValue(f"no key given; primary key is ({', '.join(pk)})")
    if len(vals) != len(given):
        raise BadValue(f"key must start with the first primary key columns ({', '.join(pk)})")
    return vals, len(vals) < len(pk), key_map


def key_text(key_map: dict) -> str:
    return ", ".join(f"{k}={shown(v)}" for k, v in key_map.items())


class Validator:
    def __init__(self, backend, args, before: dict | None = None):
        self.be, self.args, self.before = backend, args, before or {}
        self.schema_cache: dict = {}

    def load_schema(self, transactions: list):
        """Reads the structure of every table the transactions mention (only tables not read before)."""
        asked = getattr(self, "_asked", set())
        names = sorted({c.get("table") for t in transactions for c in t.get("checks", []) if isinstance(c.get("table"), str) and IDENT.match(c["table"])} - asked)
        if names:
            self.schema_cache.update(self.be.schema(names))
            self._asked = asked | set(names)

    # -- one transaction -----------------------------------------------------------------------------------
    def run_transaction(self, tx: dict) -> TxOut:
        if tx.get("_unmapped"):
            o = TxOut(tx.get("name") or "(unnamed)", tx.get("api") or "", "")
            o.call = {k: tx[k] for k in ("request", "query", "response", "status") if tx.get(k) is not None}
            o.checks.append(CheckOut("(mapping)", "", "", [Line("(mapping)", "", "a mapping for this API call", "none", "ERROR", f"add '{tx.get('api')}' to the mapping file")]))
            return o
        start = parse_ts(tx["start"]) if tx.get("start") not in (None, "") else None
        end = parse_ts(tx["end"]) if tx.get("end") not in (None, "") else None
        window = f"{shown(start) if start else '?'} .. {shown(end) if end else '?'}" if (start or end) else ""
        out = TxOut(tx.get("name") or "(unnamed)", tx.get("api") or "", window)
        out.call = {k: tx[k] for k in ("request", "query", "response", "status") if tx.get(k) is not None}
        if "request" not in out.call and tx.get("payload") is not None:
            out.call["request"] = tx["payload"]
        budget = float(tx.get("retrySeconds", self.args.retry_seconds))
        deadline = time.monotonic() + budget            # shared by all checks of the transaction
        for chk in tx.get("checks", []):
            out.checks.append(self.run_check(tx, chk, start, end, deadline))
        return out

    # -- one table check -------------------------------------------------------------------------------------
    def run_check(self, tx: dict, chk: dict, start, end, deadline: float) -> CheckOut:
        table = chk.get("table")
        op = str(chk.get("operation", "insert")).lower()
        co = CheckOut(str(table), op, "")

        def err(msg, result="ERROR"):
            co.lines.append(Line("(check)", "", "", "", result, msg))
            return co

        if not isinstance(table, str) or not IDENT.match(table):
            return err(f"invalid table name {table!r}")
        if op not in ("insert", "update", "upsert", "read", "delete"):
            return err(f"unknown operation '{op}' (use insert, update, upsert, read or delete)")
        info = self.schema_cache.get(table)
        if info is None:
            return err("table does not exist in this database", "NOT FOUND")
        payload = make_ctx(tx)
        try:
            expected = resolve_refs(chk.get("expected") or {}, payload)
            if not isinstance(expected, dict):
                raise BadValue("'expected' must be an object {column: value}")
            key, is_prefix, key_map = build_key(chk, expected, info, payload)
        except BadValue as e:
            return err(str(e))
        co.key_text = key_text(key_map)
        cols = list(info.columns)
        cts_col = chk.get("commitTimestamp")
        before_row = self.before.get(before_id(table, key_map)) if not is_prefix else None

        while True:
            try:
                rows = self.be.read(table, cols, key, is_prefix)
            except Exception as e:                                      # connection, permission, bad column ...
                return err(f"read failed: {type(e).__name__}: {str(e)[:300]}")
            lines, ok = self.evaluate(op, info, expected, key_map, rows, cts_col, start, end, before_row, is_prefix)
            if ok or time.monotonic() >= deadline:
                break
            time.sleep(self.args.retry_interval)
        co.lines = lines
        return co

    def evaluate(self, op, info, expected, key_map, rows, cts_col, start, end, before_row, is_prefix):
        L: list = []
        ok = True
        if op == "delete":
            if rows:
                L.append(Line("(row)", "", "row deleted", "row still exists", "MISMATCH", "found after the DELETE call"))
                return L, False
            L.append(Line("(row)", "", "row deleted", "row does not exist", "MATCH"))
            return L, True
        if not rows:
            L.append(Line("(row)", "", "row exists", "no row with this key", "NOT FOUND"))
            for c in expected:
                if c not in info.columns:
                    L.append(Line(c, "", shown(expected[c]), "", "NO COLUMN", "column does not exist in the table"))
            return L, False
        if len(rows) > 1:
            L.append(Line("(row)", "", "one row", "more than one row", "ERROR", "the key matches several rows; give the full primary key"))
            return L, False
        row = rows[0]
        for c, stype in info.columns.items():
            actual = row.get(c)
            ln = Line(c, stype, "", shown(actual))
            if before_row is not None:
                ln.before = before_row.get(c, "")
                ln.change = "UNCHANGED" if ln.before == ln.actual else "CHANGED"
            if cts_col == c:
                ln.expected = f"within {shown(start) if start else '?'} .. {shown(end) if end else '?'} (+/-{self.args.window_slack_seconds:g}s)"
                if actual is None:
                    ln.result, ln.note = "MISMATCH", "commit timestamp is NULL"
                elif start is None and end is None:
                    ln.result, ln.note = "POPULATED", "no start/end given, so the time window was not proven"
                else:
                    a, slack = parse_ts(actual), dt.timedelta(seconds=self.args.window_slack_seconds)
                    if (start and a < start - slack) or (end and a > end + slack):
                        ln.result, ln.note = "MISMATCH", "written outside this call's time window: it belongs to another call"
                    else:
                        ln.result, ln.note = "MATCH", "written inside this call's time window"
            elif c in key_map:
                ln.expected, ln.result, ln.note = shown(key_map[c]), "MATCH", "primary key"
            elif c in expected:
                ln.expected = shown(expected[c]) if not isinstance(expected[c], str) else expected[c]
                try:
                    ln.result = "MATCH" if compare(expected[c], actual, stype) else "MISMATCH"
                except BadValue as e:
                    ln.result, ln.note = "ERROR", str(e)
            else:
                ln.result = "EMPTY" if actual is None else "POPULATED"
                if actual == "" or actual == []:
                    ln.note = "empty string" if actual == "" else "empty array"
            if ln.result in FAIL_RESULTS:
                ok = False
            L.append(ln)
        for c in expected:
            if c not in info.columns and c != cts_col:
                L.append(Line(c, "", shown(expected[c]), "", "NO COLUMN", "column does not exist in the table"))
                ok = False
        if cts_col and cts_col not in info.columns:
            L.append(Line(cts_col, "", "commit timestamp", "", "NO COLUMN", "commitTimestamp column does not exist in the table"))
            ok = False
        return L, ok


# ---------------------------------------------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------------------------------------------
def load_inputs(paths: list) -> list:
    files = []
    for p in paths:
        if os.path.isdir(p):
            files += sorted(glob.glob(os.path.join(p, "*.json")))
        else:
            files += sorted(glob.glob(p)) or [p]
    txs = []
    for f in files:
        try:
            with open(f, encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, json.JSONDecodeError) as e:
            raise SystemExit(f"Cannot read {f}: {e}")
        items = doc.get("transactions") if isinstance(doc, dict) else doc
        if not isinstance(items, list):
            raise SystemExit(f"{f}: expected an object with a 'transactions' list")
        txs += items
    if not txs:
        raise SystemExit("No transactions found in the input.")
    return txs


_LOGMSG = re.compile(r'msg="((?:[^"\\]|\\.)*)"')


def records_from_lines(text: str) -> list:
    """JSON lines, or a k6 --console-output / --log-output file (time=... level=info msg="{...}"): keeps the lines fw.record() wrote."""
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if not line.startswith("{"):
            m = _LOGMSG.search(line)
            if not m:
                continue
            try:
                line = json.loads('"' + m.group(1) + '"')
            except json.JSONDecodeError:
                continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(d, dict) and d.get("api") and (d.get("_rec") == "spanner" or "request" in d or "response" in d):
            items.append(d)
    return items


def load_records(paths: list) -> list:
    """Records written by the API tests: [{api, name?, start?, end?, status?, request?, query?, response?}] (JSON array, {"records": [...]} or JSON lines)."""
    files = []
    for p in paths:
        files += sorted(glob.glob(os.path.join(p, "records*.json*")) + glob.glob(os.path.join(p, "records*.log"))) if os.path.isdir(p) else (sorted(glob.glob(p)) or [p])
    recs = []
    for f in files:
        try:
            text = open(f, encoding="utf-8").read()
            try:
                doc = json.loads(text)
                items = doc.get("records") if isinstance(doc, dict) else doc
            except json.JSONDecodeError:
                items = records_from_lines(text)
        except (OSError, json.JSONDecodeError) as e:
            raise SystemExit(f"Cannot read {f}: {e}")
        if not isinstance(items, list):
            raise SystemExit(f"{f}: expected a list of records")
        recs += items
    if not recs:
        raise SystemExit("No records found (in a folder, files named records*.json / records*.jsonl / records*.log are read).")
    return recs


def transactions_from_records(records: list, mapping_path: str) -> list:
    """Mapping file: {"defaults": {"expected": {...}}, "POST /programs": [ {table, operation, key, expected, commitTimestamp} ... ]}"""
    if isinstance(mapping_path, dict):                       # mapping given directly as a Python dict
        mapping = mapping_path
    else:
        try:
            with open(mapping_path, encoding="utf-8") as f:
                mapping = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            raise SystemExit(f"Cannot read mapping {mapping_path}: {e}")
    defaults = (mapping.get("defaults") or {}).get("expected") or {}
    txs = []
    for r in records:
        api = r.get("api", "")
        tx = {"name": r.get("name") or api, "api": api, "start": r.get("start"), "end": r.get("end"), "status": r.get("status"),
              "request": r.get("request"), "query": r.get("query"), "response": r.get("response"), "checks": []}
        if api not in mapping or not isinstance(mapping[api], list):
            tx["checks"] = [{"table": "(mapping)", "operation": "?"}]
            tx["_unmapped"] = True
        else:
            for c in mapping[api]:
                c = dict(c)
                c["expected"] = {**defaults, **(c.get("expected") or {})} if c.get("operation", "insert") != "delete" else {}
                tx["checks"].append(c)
        txs.append(tx)
    return txs


# ---------------------------------------------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------------------------------------------
def clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def table_text(headers: list, rows: list) -> str:
    w = [max(len(str(x)) for x in col) for col in zip(headers, *rows)] if rows else [len(h) for h in headers]
    fmt = lambda r: " | ".join(str(x).ljust(w[i]) for i, x in enumerate(r))
    return "\n".join([fmt(headers), "-+-".join("-" * x for x in w)] + [fmt(r) for r in rows])


def summary_rows(txs: list, strict: bool) -> tuple:
    heads = ["Transaction", "API call", "Tables", "Columns", "MATCH", "MISMATCH", "NO COLUMN", "NOT FOUND", "ERROR", "POPULATED", "EMPTY", "Result"]
    rows = []
    for t in txs:
        c = t.counts()
        rows.append([t.name, t.api, len(t.checks), sum(c.values()), c["MATCH"], c["MISMATCH"], c["NO COLUMN"], c["NOT FOUND"], c["ERROR"], c["POPULATED"], c["EMPTY"],
                     "FAIL" if t.failed(strict) else "PASS"])
    return heads, rows


def problems(t: "TxOut", strict: bool, maxlen: int = 70) -> list:
    out = []
    for ch in t.checks:
        for ln in ch.lines:
            if line_fails(ln, strict):
                out.append(f"[{ln.result}] {t.name} / {ch.table} ({ch.operation}) {ch.key_text} / {ln.column}: "
                           f"expected {clip(ln.expected, maxlen)!r}, actual {clip(ln.actual, maxlen)!r}" + (f"  - {ln.note}" if ln.note else ""))
    if not t.checks:
        out.append(f"[FAIL] {t.name}: the transaction has no checks")
    return out


def print_terminal(txs: list, strict: bool, maxlen: int = 70):
    heads, rows = summary_rows(txs, strict)
    print("\n" + table_text(heads, rows) + "\n")
    bad = [(t, ch, ln) for t in txs for ch in t.checks for ln in ch.lines if line_fails(ln, strict)]
    if bad:
        print("Failures")
        for t, ch, ln in bad:
            print(f"  [{ln.result}] {t.name} / {ch.table} ({ch.operation}) {ch.key_text} / {ln.column}: "
                  f"expected {clip(ln.expected, maxlen)!r}, actual {clip(ln.actual, maxlen)!r}" + (f"  - {ln.note}" if ln.note else ""))
        print()
    for t in txs:
        if not t.checks:
            print(f"  [FAIL] {t.name}: the transaction has no checks")
    total_fail = sum(1 for t in txs if t.failed(strict))
    print(f"{len(txs) - total_fail} of {len(txs)} transaction(s) passed" + ("  (strict: EMPTY columns count as failures)" if strict else ""))


def csv_safe(s: str) -> str:
    return "'" + s if s[:1] in ("=", "+", "@", "\t", "\r") else s


def write_csv(path: str, txs: list):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["transaction", "api_call", "window", "table", "operation", "key", "column", "spanner_type", "expected", "actual", "before", "change", "result", "note"])
        for t in txs:
            for ch in t.checks:
                for ln in ch.lines:
                    w.writerow([csv_safe(x) for x in (t.name, t.api, t.window, ch.table, ch.operation, ch.key_text, ln.column, ln.stype,
                                                      ln.expected, ln.actual, ln.before, ln.change, ln.result, ln.note)])


CSS = """
:root{--bg:#fff;--fg:#1c2330;--mut:#667085;--line:#e3e7ee;--card:#f7f9fc;--ok:#067647;--okb:#d1fadf;--bad:#b42318;--badb:#fee4e2;--info:#175cd3;--infob:#d1e9ff;--warn:#93370d;--warnb:#fef0c7}
@media(prefers-color-scheme:dark){:root{--bg:#10141c;--fg:#e6e9ef;--mut:#98a2b3;--line:#2a3140;--card:#171c26;--ok:#75e0a7;--okb:#0b3b25;--bad:#fda29b;--badb:#4a1512;--info:#84caff;--infob:#10325c;--warn:#fec84b;--warnb:#4e3a08}}
*{box-sizing:border-box}body{margin:0;padding:24px 16px;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,Segoe UI,Roboto,sans-serif}
main{max-width:1200px;margin:0 auto}h1{font-size:22px;margin:0 0 4px}.mut{color:var(--mut)}
table{border-collapse:collapse;width:100%;margin:8px 0}th,td{padding:6px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--mut)}td.n{text-align:right;font-variant-numeric:tabular-nums}
td.v{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12.5px;word-break:break-word;max-width:340px}
.b{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600;white-space:nowrap}
.MATCH,.PASS{background:var(--okb);color:var(--ok)}.MISMATCH,.NO-COLUMN,.NOT-FOUND,.ERROR,.FAIL{background:var(--badb);color:var(--bad)}
.POPULATED{background:var(--infob);color:var(--info)}.EMPTY{background:var(--warnb);color:var(--warn)}
details{border:1px solid var(--line);border-radius:8px;margin:12px 0;background:var(--card)}summary{cursor:pointer;padding:10px 14px;font-weight:600}
.in{padding:0 14px 10px}h3{font-size:14px;margin:14px 0 2px}a{color:var(--info)}label{margin-right:14px}
.in table{table-layout:fixed}.in th.w1{width:13%}.in th.w2{width:11%}.in th.w3{width:19%}.in th.w4{width:19%}.in th.w5{width:9%}.in th.w6{width:9%}.in th.w7{width:10%}
.calls{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;padding:0 14px 8px}.calls pre{margin:4px 0 0;padding:8px;background:var(--bg);border:1px solid var(--line);border-radius:6px;font:12px/1.4 ui-monospace,Menlo,Consolas,monospace;white-space:pre-wrap;word-break:break-word;max-height:220px;overflow:auto}details.call{background:transparent;border:0;margin:6px 0}details.call>summary{font-weight:500;color:var(--mut);padding:4px 0}
tr.fail td{background:color-mix(in srgb,var(--badb) 40%,transparent)}
"""


def write_html(path: str, txs: list, args, started: str):
    strict = args.strict
    heads, rows = summary_rows(txs, strict)
    has_before = any(ln.before for t in txs for ch in t.checks for ln in ch.lines)
    esc = lambda x: html.escape(str(x))
    badge = lambda r: f'<span class="b {r.replace(" ", "-")}">{esc(r)}</span>'
    n = args.max_value_chars
    out = [f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
           f"<title>Spanner validation report</title><style>{CSS}</style></head><body><main>",
           "<h1>Spanner validation report</h1>",
           f"<p class=mut>{esc(args.database_path)} &middot; {esc(started)} &middot; strong reads &middot; retry up to {args.retry_seconds:g}s"
           f"{' &middot; strict' if strict else ''}</p>",
           "<table><thead><tr>" + "".join(f"<th>{esc(h)}</th>" for h in heads) + "</tr></thead><tbody>"]
    for i, r in enumerate(rows):
        cells = []
        for j, v in enumerate(r):
            if j == 0:
                cells.append(f'<td><a href="#t{i}">{esc(v)}</a></td>')
            elif j == len(r) - 1:
                cells.append(f"<td>{badge(v)}</td>")
            else:
                cells.append(f'<td class="{"n" if j > 1 else ""}">{esc(v)}</td>')
        out.append("<tr>" + "".join(cells) + "</tr>")
    out.append("</tbody></table><p><label><input type=checkbox id=onlyfail> show failures only</label></p>")
    for i, t in enumerate(txs):
        failed = t.failed(strict)
        out.append(f'<details id="t{i}" {"open" if failed else ""}><summary>{badge("FAIL" if failed else "PASS")} {esc(t.name)} '
                   f'<span class=mut>{esc(t.api)}{" &middot; " + esc(t.window) if t.window else ""}</span></summary><div class=in>')
        if t.call:
            out.append("<details class=call><summary>API call: what was sent and what came back</summary><div class=calls>")
            for k, label in (("request", "Request"), ("query", "Query string"), ("status", "HTTP status"), ("response", "Response")):
                if k in t.call:
                    v = t.call[k]
                    txt = v if isinstance(v, (str, int)) else json.dumps(v, indent=2, sort_keys=False, default=str)
                    out.append(f"<div><b>{label}</b><pre>{esc(clip(str(txt), 4000))}</pre></div>")
            out.append("</div></details>")
        if not t.checks:
            out.append("<p>This transaction has no checks.</p>")
        for ch in t.checks:
            out.append(f"<h3>{esc(ch.table)} <span class=mut>{esc(ch.operation)} &middot; {esc(ch.key_text)}</span></h3><table><thead><tr>"
                       "<th class=w1>Column</th><th class=w2>Spanner type</th><th class=w3>Expected</th><th class=w4>Actual in Spanner</th>"
                       + ("<th class=w3>Before</th><th class=w6>Change</th>" if has_before else "") + "<th class=w7>Result</th><th>Note</th></tr></thead><tbody>")
            for ln in ch.lines:
                bad = line_fails(ln, strict)
                out.append(f'<tr class="{"fail" if bad else "ok"}"><td>{esc(ln.column)}</td><td>{esc(ln.stype)}</td>'
                           f'<td class=v>{esc(clip(ln.expected, n))}</td><td class=v>{esc(clip(ln.actual, n))}</td>'
                           + (f"<td class=v>{esc(clip(ln.before, n))}</td><td>{esc(ln.change)}</td>" if has_before else "")
                           + f"<td>{badge(ln.result)}</td><td class=mut>{esc(ln.note)}</td></tr>")
            out.append("</tbody></table>")
        out.append("</div></details>")
    out.append("<script>document.getElementById('onlyfail').onchange=function(){document.querySelectorAll('tr.ok').forEach(function(r){r.style.display=this.checked?'none':''}.bind(this))}</script>")
    out.append("</main></body></html>")
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(out))


# ---------------------------------------------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------------------------------------------
def make_backend(project=None, instance=None, database=None, fake_db=None):
    """Returns (backend, database_path). Raises SystemExit for missing packages / unsupported dialect, other errors for connection problems."""
    if fake_db:
        return FakeBackend(fake_db), f"fake:{os.path.basename(fake_db)}"
    if not (project and instance and database):
        raise ValueError("project, instance and database are required")
    return SpannerBackend(project, instance, database), f"projects/{project}/instances/{instance}/databases/{database}"


class LiveValidator:
    """Validate one API call right after it was made (use from Python test code). Results are kept for one combined report.

        lv = LiveValidator("mapping.json", project="p", instance="i", database="d")
        tx = lv.check({"api": "POST /programs", "start": ..., "end": ..., "status": 201, "request": body, "query": None, "response": resp_json})
        if tx.failed(lv.strict): print(problems(tx, lv.strict))
        lv.report("spanner-report")      # html + csv + terminal summary of every step checked, returns 0 / 1
    """

    def __init__(self, mapping, project=None, instance=None, database=None, fake_db=None, strict=False, retry_seconds=5.0,
                 retry_interval=1.0, window_slack_seconds=5.0, max_value_chars=500):
        from types import SimpleNamespace
        be, path = make_backend(project, instance, database, fake_db)
        self.args = SimpleNamespace(strict=strict, retry_seconds=retry_seconds, retry_interval=retry_interval,
                                    window_slack_seconds=window_slack_seconds, max_value_chars=max_value_chars, database_path=path)
        self.strict, self.mapping, self.results = strict, mapping, []
        self._v = Validator(be, self.args)

    def check(self, record: dict) -> "TxOut":
        txs = transactions_from_records([record], self.mapping)
        self._v.load_schema(txs)
        out = self._v.run_transaction(txs[0])
        self.results.append(out)
        return out

    def report(self, out: str = "spanner-report") -> int:
        started = dt.datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        print_terminal(self.results, self.strict)
        write_csv(out + ".csv", self.results)
        write_html(out + ".html", self.results, self.args, started)
        print(f"Report: {out}.html  {out}.csv")
        return 1 if (not self.results or any(t.failed(self.strict) for t in self.results)) else 0


def snapshot_before(be, v: Validator, txs: list, path: str):
    """Read the current rows of every update check (or check with "captureBefore": true) and save them."""
    saved, skipped = {}, 0
    for tx in txs:
        for chk in tx.get("checks", []):
            if str(chk.get("operation", "")).lower() != "update" and not chk.get("captureBefore"):
                continue
            info = v.schema_cache.get(chk.get("table"))
            try:
                if info is None:
                    raise BadValue("table not found")
                expected = resolve_refs(chk.get("expected") or {}, make_ctx(tx))
                key, prefix, key_map = build_key(chk, expected, info, make_ctx(tx))
                rows = be.read(chk["table"], list(info.columns), key, prefix) if not prefix else []
            except (BadValue, Exception) as e:  # noqa: BLE001
                print(f"  skipped {chk.get('table')}: {e}", file=sys.stderr)
                skipped += 1
                continue
            if rows:
                saved[before_id(chk["table"], key_map)] = {c: shown(rows[0].get(c)) for c in info.columns}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(saved, f, indent=1)
    print(f"Saved {len(saved)} row(s) to {path}" + (f" ({skipped} skipped)" if skipped else ""))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Validate what API calls wrote to Cloud Spanner.")
    ap.add_argument("--project")
    ap.add_argument("--instance")
    ap.add_argument("--database")
    ap.add_argument("--input", nargs="+", help="expected.json file(s), folder(s) or glob(s) (explicit checks)")
    ap.add_argument("--records", nargs="+", help="API call records written by the tests (use with --mapping)")
    ap.add_argument("--mapping", help="mapping file: which tables each API call writes and how to find the rows")
    ap.add_argument("--out", default="spanner-report", help="report name without extension (writes .html and .csv)")
    ap.add_argument("--strict", action="store_true", help="NULL in a column that was not asserted fails")
    ap.add_argument("--retry-seconds", type=float, default=5.0, help="how long to keep re-reading per transaction (async writes)")
    ap.add_argument("--retry-interval", type=float, default=1.0)
    ap.add_argument("--window-slack-seconds", type=float, default=5.0, help="clock skew allowed around a transaction's start/end")
    ap.add_argument("--before", help="rows saved earlier by --snapshot-before; adds Before / Change columns")
    ap.add_argument("--snapshot-before", metavar="FILE", help="save the current rows of all update checks to FILE and exit")
    ap.add_argument("--max-value-chars", type=int, default=500, help="longest value shown in the HTML report")
    ap.add_argument("--fake-db", help="dry run against a JSON file instead of Spanner (self test)")
    args = ap.parse_args(argv)

    if not args.input and not (args.records and args.mapping):
        ap.error("give --input, or --records together with --mapping")
    txs_in = load_inputs(args.input) if args.input else []
    if args.records:
        if not args.mapping:
            ap.error("--records needs --mapping")
        txs_in += transactions_from_records(load_records(args.records), args.mapping)
    if not args.fake_db and not (args.project and args.instance and args.database):
        ap.error("--project, --instance and --database are required")
    try:
        be, args.database_path = make_backend(args.project, args.instance, args.database, args.fake_db)
    except SystemExit:
        raise
    except Exception as e:
        print(f"Cannot connect to Spanner: {type(e).__name__}: {e}", file=sys.stderr)
        return 2

    before = None
    if args.before:
        try:
            with open(args.before, encoding="utf-8") as f:
                before = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            print(f"Cannot read --before file: {e}", file=sys.stderr)
            return 2
    v = Validator(be, args, before)
    try:
        v.load_schema(txs_in)
    except Exception as e:
        print(f"Cannot read the Spanner schema: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    if args.snapshot_before:
        snapshot_before(be, v, txs_in, args.snapshot_before)
        return 0

    started = dt.datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    results = []
    for tx in txs_in:
        try:
            results.append(v.run_transaction(tx))
        except BadValue as e:
            r = TxOut(tx.get("name") or "(unnamed)", tx.get("api") or "", "")
            r.checks.append(CheckOut("(transaction)", "", "", [Line("(transaction)", "", "", "", "ERROR", str(e))]))
            results.append(r)
    print_terminal(results, args.strict)
    write_csv(args.out + ".csv", results)
    write_html(args.out + ".html", results, args, started)
    print(f"Report: {args.out}.html  {args.out}.csv")
    return 1 if any(t.failed(args.strict) for t in results) else 0


if __name__ == "__main__":
    sys.exit(main())
