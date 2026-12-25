# Use generated k6 scripts without installing the toolkit

This route needs only an approved k6 executable and a JavaScript file. It does not require PowerShell, Python, MCP, or Copilot on the machine running the test.

1. Generate the `.js` script on a machine/environment where the toolkit or an approved assistant is available.
2. Review the script, target host, test profile, request payloads, environment variables and thresholds.
3. Copy the `.js` file to the test machine.
4. Open Command Prompt in the script folder and run:

```cmd
k6 version
k6 run script.js
```

For scripts that use environment variables, pass them explicitly, for example:

```cmd
k6 run -e BASE_API_URL=https://test.example.com -e API_TOKEN=REPLACE_ME script.js
```

Use the variable names actually present in the generated script. Never place production secrets in source code, chat transcripts, or shared files. Prefer your organization's approved secret-injection process.

## Important distinctions

- A native k6 script imports only k6 modules and can run without the toolkit repository.
- A framework-backed script may import internal modules such as shared request helpers, profiles, SLA files or reporting utilities. Copying only that script is not sufficient. Either make those dependencies available at the expected relative paths or regenerate in native mode.
- The MCP toolkit's host allowlist protects runs launched through its `run_k6`/`validate_script` tools. Running `k6 run` directly bypasses that toolkit guard. Independently verify that the target is approved and authorized before executing.
- Start with a smoke test. Do not run load/stress tests against public demo APIs or production systems without explicit authorization and an agreed test window.
