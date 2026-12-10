#!/usr/bin/env python3
"""
Read-only Google Cloud Spanner metadata and query-probe utility.

This is separate from the k6 runtime. It uses Application Default Credentials.
It does not change Spanner configuration, schema, or data.

Usage:
  pip install -r spanner/requirements.txt
  gcloud auth application-default login
  python spanner/spanner_diagnostics.py --project PROJECT --instance INSTANCE --database DB
"""
import argparse
import json
import logging
from datetime import datetime, timezone

from google.cloud import spanner


def parse_args():
    """Parse required Spanner resource identifiers and optional output/query arguments."""
    parser = argparse.ArgumentParser(description="Read-only Spanner diagnostics")
    parser.add_argument("--project", required=True)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--sql", default="SELECT 1")
    parser.add_argument("--output", default="spanner-diagnostics.json")
    return parser.parse_args()


def collect(project, instance_id, database_id, sql):
    """Collect instance/database metadata and execute a read-only SQL probe.

    Args:
        project: Google Cloud project ID.
        instance_id: Cloud Spanner instance ID.
        database_id: Cloud Spanner database ID.
        sql: Read-only SQL statement to run.

    Returns:
        dict: JSON-serializable diagnostic snapshot.
    """
    client = spanner.Client(project=project)
    instance = client.instance(instance_id)
    database = instance.database(database_id)
    result = {
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "project": project, "instance_id": instance_id, "database_id": database_id,
        "instance": {}, "database": {}, "query_probe": {}, "errors": [],
    }
    try:
        instance.reload()
        result["instance"] = {
            "display_name": instance.display_name,
            "state": str(instance.state),
            "node_count": instance.node_count,
            "processing_units": instance.processing_units,
            "configuration": instance.configuration_name,
        }
    except Exception as exc:
        result["errors"].append({"stage": "instance_metadata", "error": str(exc)})
    try:
        database.reload()
        result["database"] = {
            "database_id": database.database_id,
            "state": str(database.state),
            "dialect": str(database.database_dialect),
        }
    except Exception as exc:
        result["errors"].append({"stage": "database_metadata", "error": str(exc)})
    try:
        with database.snapshot() as snapshot:
            rows = list(snapshot.execute_sql(sql))
        result["query_probe"] = {
            "sql": sql, "success": True, "row_count": len(rows),
            "sample_rows": [list(row) for row in rows[:5]],
        }
    except Exception as exc:
        result["query_probe"] = {"sql": sql, "success": False, "error": str(exc)}
    return result


def main():
    """Run diagnostics and write the result JSON; return a nonzero code on failure."""
    args = parse_args()
    logging.basicConfig(level=logging.INFO)
    report = collect(args.project, args.instance, args.database, args.sql)
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, default=str)
    print(json.dumps(report, indent=2, default=str))
    return 0 if report["query_probe"].get("success") else 2


if __name__ == "__main__":
    raise SystemExit(main())
