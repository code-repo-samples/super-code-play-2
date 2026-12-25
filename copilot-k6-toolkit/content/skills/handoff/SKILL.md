---
name: handoff
description: Summarize current work so a new chat can continue.
disable-model-invocation: true
---
# /handoff
Output max ~300 words: goal; done; current state (files touched); decisions; open issues; next 3 steps; commands to rerun.
Print in chat. Offer to save it to %USERPROFILE%\.copilot\handoffs\<workspace>-<yyyymmdd>.md. Never write into the repo.
