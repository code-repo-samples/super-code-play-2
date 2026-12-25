---
name: analyze-spanner
description: Spanner query and database analysis (read-only).
---
# /analyze-spanner
SELECT only with LIMIT. Use SPANNER_SYS stats and INFORMATION_SCHEMA; read query plans when given.
No DML/DDL and no Monitoring API assumption. Output findings + index/schema recommendations as text only.
