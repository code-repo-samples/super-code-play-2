# Framework compatibility and native fallback

`/create-k6-script` supports prose/conversational API flows as well as curl, URL, HAR and Postman inputs.

## Automatic mode selection

`generate_k6_script(..., generation_mode="auto")` selects the shared enterprise framework only when all of the following are present and compatible:

- `common-functionalities-k6/performance-framework.js` (configurable in `server/config/standard.json`);
- `config/profiles/load-profiles.js`;
- `performance-framework.manifest.json`;
- `config/<service>_sla.json` with a numeric, positive `p90` for every generated transaction;
- every required export declared by the manifest is actually exported by the corresponding source file.

The manifest is intentionally explicit. It prevents the generator from assuming helper names based on a static score or emitting imports that may not exist. Start from `server/templates/performance-framework.manifest.example.json`, adjust paths and names to the actual repository, and place the completed file at the repository root (or change `paths.manifest_file` in `standard.json`).

If any item is missing or incompatible, the generator reports the exact missing assets/errors and writes a standalone native-k6 script instead. The native script does not import absent framework modules.

## Prose behavior

- Explicit HTTP methods are converted into ordered requests.
- A method on a separate line is paired with the next URL.
- JSON bodies are associated with the preceding request.
- Standalone URLs remain endpoint definitions; they are not silently interpreted as GET.
- `{id}` and `:id` placeholders are correlated from a prior POST response when possible.
- Correlated values are URL-encoded before use.
- If correlation cannot be inferred, the generated output reports the unresolved variable and the dependent request safely stops rather than sending a literal placeholder.
- Unspecified success status means any 2xx response. Explicit expected status codes are retained.

## Native profile defaults

The standalone generator supports `smoke`, `warmup`, `load`, `stress`, `extreme_stress` and `spike`. `TARGET_ITERATIONS_PER_SECOND`, `TEST_DURATION`, `PREALLOCATED_VUS` and `MAX_VUS` are illustrative sample defaults and must be tuned for the system under test. No latency or error SLA is invented; the generated script includes a functional `checks: rate==1` gate, while latency and transaction-error performance thresholds remain unset until approved values are supplied.

## Safety

Credentials must be passed through environment variables. Audit records omit source bodies and environment values. Test execution still uses the host allowlist; generation itself does not send requests to the target.
