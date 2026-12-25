# Changelog

## Prose generation and framework fallback

- Added conversational/prose API flow parsing for explicit methods, URLs, headers and JSON/form bodies.
- Standalone URLs are endpoint definitions by default; GET is generated only when explicitly requested or clearly described as a read/retrieve/fetch/list operation.
- Added response correlation for `{id}` and `:id`, with URL encoding and safe dependency guards.
- Added automatic enterprise-framework compatibility checks using a capability manifest, actual export inspection, relative-import checks and per-transaction numeric p90 SLA validation.
- Added automatic standalone native-k6 fallback when framework assets or capabilities are missing/incompatible; reports missing files and required SLA entries rather than emitting unresolved imports.
- Added native profile support, transaction groups/checks/metrics, functional check threshold, machine-readable summary output and explicit environment configuration.
- Moved secret-like JSON body fields and sensitive headers to environment variables; redacted source and environment values from audit records.
- Tightened host allowlist validation for environment-based base URLs and made run-folder names collision-resistant.
- Added native-specific static review and automated unit/syntax tests.
