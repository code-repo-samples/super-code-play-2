# Recommended k6 conventions (generic - adapt freely)

The toolkit generates and reviews scripts against these defaults. Every item is a setting in `standard.json`
(or a review toggle); nothing is hard-wired to one team. Your own scripts were the sample, not a template.

## 1. Script structure (one pattern for every script)
Banner -> imports -> custom-metrics export -> DATA (if CSV) -> CONFIGURATION -> ENV & HEADERS -> TEST FLOW -> SUMMARY.
Why: any engineer finds the same thing in the same place; reviews and auto-heal become mechanical.

## 2. Naming
- Transaction (one per request/step): `<domain>_<service>_<verb>_<resource>`, lowercase snake case, e.g. `retail_cart_post_item`.
- Ordered flows: turn on `number_steps` for `<domain>_<service>_t01_<verb>_<resource>`. Add a scenario/version token only if you run several flows per service.
- Rule: one name = one `APIS[]` entry = group name = `name:` tag = SLA key. Never reuse or rename silently (reports and run comparison key on it).
- Env vars: `<SERVICE>_TEST_PROFILE`, `BASE_<SERVICE>_URL`, `<SERVICE>_REQUEST_TIMEOUT_SECONDS`, `<SERVICE>_<HEADER>` for secrets. Service-prefixed so several services can run in one pipeline.
- Files: `<service>_<purpose>.js`; SLA `<service>_sla.json`; CSV `<purpose>.csv` (optional cloud prefix via `cloud_csv_prefix`).

## 3. Repo layout (auto-detected, any depth)
    <repo>/
      common-functionalities-k6/performance-framework.js   shared helpers
      <domain>/
        config/profiles/load-profiles.js   scenario profiles
        config/<service>_sla.json          p90 (required) + other SLA keys per transaction
        data/<service>/*.csv               test data
        scripts/<service>/*.js             generated scripts
Write the script inside the repo and import paths are detected; otherwise fix the paths in `standard.json`.

## 4. Profiles
smoke (1 VU, 1 iteration) -> warmup -> load -> stress -> extreme_stress -> spike. Same names everywhere. Open-model (arrival-rate) profiles recommended; numbers are per-service tuning.
Edit `review.required_profiles` if you want a smaller set.

## 5. Safety and data
No secrets in scripts (env or CSV only). Hosts come from env, never literals. Validate CSV (not empty, required columns). Allow-list target hosts. Throw early on missing config.

## 6. Quality gate (recommended)
Score >= 85, no critical findings, naming/secret checks pass. Think time and label strictness are advisory by default (`strict_think_time`, `check_label_must_equal_api`).

## 7. Framework compatibility manifest
Framework-backed generation is used only when the configured framework module, profile module, service SLA file (numeric positive `p90` for every generated transaction) and `performance-framework.manifest.json` are present. The manifest declares the exact helper exports, profile exports and custom metrics; the toolkit verifies those names against the source files before generating imports. Start from `server/templates/performance-framework.manifest.example.json` and align it with your repository and `standard.json`. If compatibility cannot be proven, the generator reports the missing items and creates a portable native-k6 script instead.

## 8. Prose inputs
Conversational API flows are normalized to the same request model as curl/HAR/Postman. Standalone URLs are endpoint definitions, not implicit GETs. State GET/read/retrieve/fetch/list explicitly. `{id}` and `:id` are correlated from a previous POST response when possible and encoded before being used in a URL. Unknown dependencies remain visible and dependent requests are guarded.
