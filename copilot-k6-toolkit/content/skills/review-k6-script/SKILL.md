---
name: review-k6-script
description: Strict gatekeeper review of a k6 script against the 100-point enterprise checklist.
disable-model-invocation: true
---
# /review-k6-script
Call review_script (k6-toolkit MCP) with the script path and return its markdown unchanged.
Then add judgement only for what a static check cannot verify: reference-script parity, framework exports actually used, logIfError/steps correctness, SLA file contents.
Do not re-read the framework or reference scripts unless a finding needs it. Do not suggest new frameworks or conventions.
