"""Minimal example: time Spanner queries and print their query plan.

Setup:  pip install google-cloud-spanner
        gcloud auth application-default login
Run:    python simple_spanner_test.py
"""
import time
from google.cloud import spanner
from google.cloud.spanner_v1 import ExecuteSqlRequest

PROJECT, INSTANCE, DATABASE = "my-project", "my-instance", "my-database"
RUNS = 5  # how many times to time each query

QUERIES = [
    {"name": "get_orders",
     "sql": "SELECT * FROM Orders WHERE CustomerId = @id",
     "params": {"id": "C001"}},
    {"name": "top_products",
     "sql": "SELECT ProductId, COUNT(*) AS c FROM OrderItems GROUP BY ProductId LIMIT 20"},
]

db = spanner.Client(project=PROJECT).instance(INSTANCE).database(DATABASE)
Mode = ExecuteSqlRequest.QueryMode


def run(sql, params, mode):
    """Run the query once and return the result object (rows must be read first)."""
    with db.snapshot() as snap:
        result = snap.execute_sql(sql, params=params, query_mode=mode)
        list(result)
        return result


def print_plan(nodes, i=0, depth=0):
    """Print the query plan as an indented tree."""
    node = nodes[i]
    print("    " + "  " * depth + node.display_name, node.short_representation.description)
    for child in node.child_links:
        print_plan(nodes, child.child_index, depth + 1)


for q in QUERIES:
    params = q.get("params")
    print(f"\n=== {q['name']} ===")

    # 1) Timing: run several times and measure
    times = []
    for _ in range(RUNS):
        start = time.perf_counter()
        run(q["sql"], params, Mode.NORMAL)
        times.append((time.perf_counter() - start) * 1000)
    print(f"  time (ms): min={min(times):.1f}  avg={sum(times) / len(times):.1f}  max={max(times):.1f}")

    # 2) Plan + server stats: run once in PROFILE mode
    stats = run(q["sql"], params, Mode.PROFILE).stats
    info = dict(stats.query_stats)
    print(f"  server: elapsed={info.get('elapsed_time')}  cpu={info.get('cpu_time')}  "
          f"rows_scanned={info.get('rows_scanned')}  rows_returned={info.get('rows_returned')}")
    print("  plan:")
    print_plan(stats.query_plan.plan_nodes)
