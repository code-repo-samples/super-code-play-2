-- =====================================================================
-- Spanner: get one row from each of 20 tables, with column names
-- Replace table1 ... table20 with your real table names.
-- Run in Spanner Studio, then use Export on the results panel (CSV/JSON).
-- Note: LIMIT 1 without ORDER BY returns an arbitrary row.
-- =====================================================================


-- ---------------------------------------------------------------------
-- OPTION 1: One result row, 20 columns (one JSON cell per table)
-- Column names appear as JSON keys. An empty table gives NULL.
-- ---------------------------------------------------------------------
SELECT
  TO_JSON_STRING((SELECT AS STRUCT * FROM table1  LIMIT 1)) AS table1,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table2  LIMIT 1)) AS table2,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table3  LIMIT 1)) AS table3,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table4  LIMIT 1)) AS table4,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table5  LIMIT 1)) AS table5,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table6  LIMIT 1)) AS table6,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table7  LIMIT 1)) AS table7,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table8  LIMIT 1)) AS table8,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table9  LIMIT 1)) AS table9,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table10 LIMIT 1)) AS table10,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table11 LIMIT 1)) AS table11,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table12 LIMIT 1)) AS table12,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table13 LIMIT 1)) AS table13,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table14 LIMIT 1)) AS table14,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table15 LIMIT 1)) AS table15,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table16 LIMIT 1)) AS table16,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table17 LIMIT 1)) AS table17,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table18 LIMIT 1)) AS table18,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table19 LIMIT 1)) AS table19,
  TO_JSON_STRING((SELECT AS STRUCT * FROM table20 LIMIT 1)) AS table20;


-- ---------------------------------------------------------------------
-- OPTION 2: 20 result rows (one per table), easier to read
-- Empty tables are simply omitted.
-- ---------------------------------------------------------------------
SELECT 'table1'  AS table_name, TO_JSON_STRING(t) AS row_data FROM (SELECT AS STRUCT * FROM table1  LIMIT 1) AS t
UNION ALL
SELECT 'table2',  TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table2  LIMIT 1) AS t
UNION ALL
SELECT 'table3',  TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table3  LIMIT 1) AS t
UNION ALL
SELECT 'table4',  TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table4  LIMIT 1) AS t
UNION ALL
SELECT 'table5',  TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table5  LIMIT 1) AS t
UNION ALL
SELECT 'table6',  TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table6  LIMIT 1) AS t
UNION ALL
SELECT 'table7',  TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table7  LIMIT 1) AS t
UNION ALL
SELECT 'table8',  TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table8  LIMIT 1) AS t
UNION ALL
SELECT 'table9',  TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table9  LIMIT 1) AS t
UNION ALL
SELECT 'table10', TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table10 LIMIT 1) AS t
UNION ALL
SELECT 'table11', TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table11 LIMIT 1) AS t
UNION ALL
SELECT 'table12', TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table12 LIMIT 1) AS t
UNION ALL
SELECT 'table13', TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table13 LIMIT 1) AS t
UNION ALL
SELECT 'table14', TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table14 LIMIT 1) AS t
UNION ALL
SELECT 'table15', TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table15 LIMIT 1) AS t
UNION ALL
SELECT 'table16', TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table16 LIMIT 1) AS t
UNION ALL
SELECT 'table17', TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table17 LIMIT 1) AS t
UNION ALL
SELECT 'table18', TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table18 LIMIT 1) AS t
UNION ALL
SELECT 'table19', TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table19 LIMIT 1) AS t
UNION ALL
SELECT 'table20', TO_JSON_STRING(t) FROM (SELECT AS STRUCT * FROM table20 LIMIT 1) AS t;


-- ---------------------------------------------------------------------
-- OPTION 3: Generate the Option 2 query automatically
-- Run this, copy the single result cell, paste it as a new query, run it.
-- Add a filter such as AND table_name IN ('table1', ..., 'table20')
-- if your database has more than these 20 tables.
-- ---------------------------------------------------------------------
SELECT STRING_AGG(
  FORMAT(
    "SELECT '%s' AS table_name, TO_JSON_STRING(t) AS row_data FROM (SELECT AS STRUCT * FROM `%s` LIMIT 1) AS t",
    table_name, table_name),
  "\nUNION ALL\n"
  ORDER BY table_name) AS generated_query
FROM information_schema.tables
WHERE table_schema = ''
  AND table_type = 'BASE TABLE';


-- ---------------------------------------------------------------------
-- OPTION 4: Real columns instead of JSON (one wide row)
-- You must alias every column yourself to avoid name collisions.
-- WARNING: if any table is empty, CROSS JOIN returns zero rows.
-- ---------------------------------------------------------------------
-- SELECT
--   t1.id  AS t1_id,  t1.name   AS t1_name,
--   t2.id  AS t2_id,  t2.amount AS t2_amount
--   -- ... add the columns of the remaining tables
-- FROM (SELECT * FROM table1 LIMIT 1) t1
-- CROSS JOIN (SELECT * FROM table2 LIMIT 1) t2;
-- -- CROSS JOIN (SELECT * FROM table3 LIMIT 1) t3 ... through table20


-- ---------------------------------------------------------------------
-- HELPER: list column names for all tables
-- Use this to build the aliased column list for Option 4.
-- ---------------------------------------------------------------------
SELECT table_name, column_name
FROM information_schema.columns
WHERE table_schema = ''
ORDER BY table_name, ordinal_position;


-- ---------------------------------------------------------------------
-- EXPORT: after running a query in Spanner Studio, use the Export
-- option on the results panel to download CSV or JSON.
-- ---------------------------------------------------------------------
