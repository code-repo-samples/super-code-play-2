---
name: generate-html-report
description: Generate a self-contained HTML report or dashboard from test or DB results.
---
# /generate-html-report
Single HTML file, inline CSS/SVG, no CDN or external requests. Sections driven by flags (summary, transaction table, charts).
Keep the generator reusable (Python); do not embed raw data over ~1 MB, aggregate instead.
