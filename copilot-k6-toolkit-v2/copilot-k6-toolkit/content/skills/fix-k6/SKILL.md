---
name: fix-k6
description: Debug and auto-heal a k6 script with the smallest possible change.
---
# /fix-k6
1. Call heal_script (k6-toolkit MCP) with validate=true. It applies safe deterministic fixes to a healed copy and diagnoses run failures.
2. For items in `remaining_manual` or `diagnosis`, make the smallest edit to the healed copy; then re-run heal_script once.
3. Max 2 rounds, then stop and report. Server errors (5xx) are backend findings: report them, do not change the script.
Never loosen SLAs, thresholds or check expectations, never change hosts, and never read full console output.
Explain in at most 3 lines; copy the healed file over the original only when I confirm.
