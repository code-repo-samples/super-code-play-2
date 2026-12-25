# Prose-to-k6 sample

- `prose_objects_api.input.txt` is the example prompt.
- `prose_objects_api.native.js` is the generated standalone native-k6 result.

The input includes two standalone endpoint URLs plus explicit POST, PUT and DELETE operations. The standalone URLs remain endpoint definitions, so the generated script contains **three** requests, not an invented GET. Add an explicit GET/read/retrieve/fetch/list operation if a read step is required.

The generated script:

- extracts the top-level `id` from the POST response;
- uses `encodeURIComponent(id)` in the PUT and DELETE URLs;
- stops the flow if create/status/correlation checks fail;
- defaults unspecified successful statuses to any 2xx response;
- uses `BASE_RESTFUL_API_DEV_URL` rather than embedding the target host;
- defaults to the one-iteration `smoke` profile;
- has a functional `checks: ['rate==1']` threshold but no invented latency or transaction-error SLA values.

For a controlled smoke run, set `BASE_RESTFUL_API_DEV_URL` and run `k6 run prose_objects_api.native.js`. The API host is a public demo service: do not run load, stress, spike or endurance tests against it unless you own it or have explicit authorization. For toolkit-managed execution, add the approved hostname to `server/config/allowed_hosts.txt` first.

`TARGET_ITERATIONS_PER_SECOND` controls complete business-flow iterations. Since this example sends three HTTP requests per iteration, request throughput can be up to three times the configured iteration rate.
