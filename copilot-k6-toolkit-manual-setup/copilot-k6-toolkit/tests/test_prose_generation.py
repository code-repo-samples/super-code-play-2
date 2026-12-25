import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import specs
import native
import framework
import review
import guard
import generate


SAMPLE = '''Create a performance script for these endpoints:
https://api.restful-api.dev/objects
https://api.restful-api.dev/objects/{id}

POST https://api.restful-api.dev/objects
{
  "name": "Apple MacBook Pro 16",
  "data": {"year": 2019, "price": 1849.99}
}

GET https://api.restful-api.dev/objects/{id}

PUT
https://api.restful-api.dev/objects/{id}
{"name":"Apple MacBook Pro 16","data":{"price":2049.99,"color":"silver"}}

DELETE
https://api.restful-api.dev/objects/{id}
'''


class ProseGenerationTests(unittest.TestCase):
    def test_standalone_urls_are_not_implicit_gets(self):
        parsed, meta, notes = specs.from_prose("https://example.test/items\nhttps://example.test/items/{id}")
        self.assertEqual(parsed, [])
        self.assertEqual(len(meta["endpoints"]), 2)
        self.assertTrue(any("not GET" in n for n in notes))

    def test_crud_flow_and_response_correlation(self):
        parsed, meta, notes = specs.from_prose(SAMPLE)
        self.assertEqual([x["method"] for x in parsed], ["POST", "GET", "PUT", "DELETE"])
        self.assertEqual(parsed[0]["variablesToExtract"][0]["name"], "id")
        for request in parsed[1:]:
            self.assertIn("id", request["variablesRequired"])
        result = native.generate(parsed, "api", "restful_api_dev", 0, meta)
        script = result["script"]
        self.assertIn("encodeURIComponent(id)", script)
        self.assertIn("responseJson[\"id\"]", script)
        self.assertNotIn("https://api.restful-api.dev/objects/{id}", script)
        self.assertEqual(len(result["transactions"]), 4)
        self.assertEqual(review.review(script)["score"], 100)

    def test_method_on_separate_line_and_json_body(self):
        parsed, _, _ = specs.from_prose('''POST\nhttps://example.test/items\n{"name":"one"}\n''')
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["method"], "POST")
        self.assertEqual(json.loads(parsed[0]["body"]), {"name": "one"})

    def test_auto_detects_multiline_prose_and_redacts_auth_header(self):
        source = '''Base URL: https://api.example.test\nPOST /objects\nAuthorization: Bearer this-is-a-test-secret\n{"name":"one"}'''
        parsed, kind, _, _, meta = specs.load(source, "auto")
        self.assertEqual(kind, "prose")
        self.assertEqual(parsed[0]["url"], "https://api.example.test/objects")
        script = native.generate(parsed, "api", "example", 0, meta)["script"]
        self.assertNotIn("this-is-a-test-secret", script)
        self.assertIn("EXAMPLE_AUTHORIZATION", script)

    def test_prose_file_is_read_as_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flow.txt"
            path.write_text('POST https://example.test/items\n{\"name\":\"one\"}')
            parsed, kind, _, _, _ = specs.load(str(path), "auto")
            self.assertEqual(kind, "prose")
            self.assertEqual(parsed[0]["method"], "POST")

    def test_json_body_secrets_are_moved_to_environment(self):
        source = '''POST https://api.example.test/login\n{"username":"demo","password":"never-embed-this"}'''
        parsed, meta, _ = specs.from_prose(source)
        result = native.generate(parsed, "api", "example", 0, meta)
        self.assertNotIn("never-embed-this", result["script"])
        self.assertIn("__ENV.EXAMPLE_PASSWORD", result["script"])
        self.assertIn("EXAMPLE_PASSWORD", result["env_vars"])

    def test_framework_generator_also_redacts_json_body_secrets(self):
        source = '''POST https://api.example.test/login\n{"username":"demo","password":"never-embed-this"}'''
        parsed, _, _ = specs.from_prose(source)
        result = generate.generate(parsed, "api", "example")
        self.assertNotIn("never-embed-this", result["script"])
        self.assertIn("__ENV.EXAMPLE_PASSWORD", result["script"])

    def test_explicit_read_verb_creates_get(self):
        parsed, _, _ = specs.from_prose("Retrieve the object at https://example.test/items/123")
        self.assertEqual([x["method"] for x in parsed], ["GET"])
        parsed, _, _ = specs.from_prose("Retrieve the object:\nhttps://example.test/items/123")
        self.assertEqual([x["method"] for x in parsed], ["GET"])

    def test_unresolved_placeholder_is_reported_and_guarded(self):
        parsed, meta, notes = specs.from_prose("GET https://example.test/objects/{id}")
        self.assertIn("Unresolved placeholder {id}", " ".join(notes))
        script = native.generate(parsed, "api", "example", 0, meta)["script"]
        self.assertIn("if (!id)", script)
        self.assertNotIn("/objects/{id}", script)

    def test_native_script_is_valid_javascript_syntax(self):
        parsed, meta, _ = specs.from_prose(SAMPLE)
        script = native.generate(parsed, "api", "restful_api_dev", 0, meta)["script"]
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(script)
            path = f.name
        try:
            result = subprocess.run([node, "--check", path], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            Path(path).unlink(missing_ok=True)

    def test_framework_absence_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = framework.inspect(tmp, "restful_api_dev")
            self.assertFalse(result["compatible"])
            self.assertEqual(result["mode"], "native")
            self.assertTrue(result["missing_files"])

    def test_framework_manifest_and_sla_entries_are_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "common-functionalities-k6").mkdir()
            (root / "config" / "profiles").mkdir(parents=True)
            (root / "scripts").mkdir()
            fw_exports = ["createRequestHandler", "resolveRequestTimeoutSeconds", "buildOptions", "handleSummaryWrapper", "resolveSLA", "httpErrorRate", "slowResponses", "requestElapsed"]
            profiles = ["loadProfile", "stressProfile", "spikeProfile", "warmupProfile"]
            (root / "common-functionalities-k6" / "performance-framework.js").write_text("\n".join(f"export function {name}() {{}}" for name in fw_exports))
            (root / "config" / "profiles" / "load-profiles.js").write_text("\n".join(f"export function {name}() {{}}" for name in profiles))
            transaction = "api_example_post_items"
            sla_file = root / "config" / "example_sla.json"
            sla_file.write_text(json.dumps({transaction: {"p90": 100}}))
            manifest = {
                "framework": "common-functionalities-k6/performance-framework.js",
                "exports": {
                    "request_handler": "createRequestHandler",
                    "timeout_resolver": "resolveRequestTimeoutSeconds",
                    "options_builder": "buildOptions",
                    "summary_wrapper": "handleSummaryWrapper",
                    "sla_resolver": "resolveSLA",
                },
                "profiles": "config/profiles/load-profiles.js",
                "profileExports": profiles,
                "customMetrics": ["httpErrorRate", "slowResponses", "requestElapsed"],
            }
            (root / "performance-framework.manifest.json").write_text(json.dumps(manifest))
            report = framework.inspect(root / "scripts", "example")
            self.assertTrue(report["compatible"], report["errors"])
            self.assertEqual(framework.missing_sla_entries(report["sla_file"], [transaction]), [])
            self.assertEqual(framework.missing_sla_entries(report["sla_file"], [transaction, "missing_txn"]), ["missing_txn"])

    def test_native_target_host_is_checked_by_allowlist(self):
        old = __import__("os").environ.get("K6_ALLOWED_HOSTS")
        try:
            __import__("os").environ["K6_ALLOWED_HOSTS"] = "*.qa.example.com"
            target = guard.target_text_from_env({"BASE_TEST_URL": "https://api.qa.example.com"})
            self.assertEqual(guard.check_urls(target), [])
            target = guard.target_text_from_env({"BASE_TEST_URL": "https://unapproved.example.com"})
            self.assertEqual(guard.check_urls(target), ["unapproved.example.com"])
        finally:
            if old is None:
                __import__("os").environ.pop("K6_ALLOWED_HOSTS", None)
            else:
                __import__("os").environ["K6_ALLOWED_HOSTS"] = old

    def test_audit_source_and_env_values_are_redacted(self):
        self.assertTrue(guard._audit_value("source", "Authorization: Bearer very-secret-token").startswith("<omitted"))
        self.assertEqual(guard._audit_value("extra_env", {"API_TOKEN": "very-secret"}), {"API_TOKEN": "<redacted>"})


if __name__ == "__main__":
    unittest.main()
