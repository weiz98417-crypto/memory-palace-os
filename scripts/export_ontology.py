"""Export Memory Palace OS runtime facts to an RDF graph and run invariant audits.

Usage (SQLite local check):
    python scripts/export_ontology.py --sqlite data/memory_palace.db

Usage (PostgreSQL in deployment):
    DATABASE_URL=postgresql://... python scripts/export_ontology.py \
        --venue venue-hq --oxigraph-url http://localhost:7878/store --load
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.memory_palace.knowledge.db_client import AsyncDBClient
from src.memory_palace.knowledge.postgres_client import PostgresDBClient
from src.memory_palace.ontology import (
    audit_database,
    audit_oxigraph,
    build_shapes_turtle,
    export_turtle,
    ontology_version,
    reload_oxigraph,
    summarize_audit,
)


async def _run(args: argparse.Namespace) -> int:
    database = (
        AsyncDBClient(Path(args.sqlite)) if args.sqlite else PostgresDBClient()
    )
    try:
        print(f"Ontology version: {ontology_version()}")
        if args.shapes_out:
            shapes_path = Path(args.shapes_out)
            shapes_path.parent.mkdir(parents=True, exist_ok=True)
            shapes_path.write_text(build_shapes_turtle(), encoding="utf-8")
            print(f"SHACL shapes written to {shapes_path}")
        if args.oxigraph_url:
            result = await reload_oxigraph(
                database, venue_id=args.venue, base_url=args.oxigraph_url
            )
            print(
                f"Exported {result['exported']} -> {result['oxigraph_url']}"
            )
        turtle, counts = await export_turtle(database, venue_id=args.venue)
        if args.ttl_out:
            ttl_path = Path(args.ttl_out)
            ttl_path.parent.mkdir(parents=True, exist_ok=True)
            ttl_path.write_text(turtle, encoding="utf-8")
            print(f"Turtle written to {ttl_path} ({len(turtle)} bytes)")
        print("Classes:", json.dumps(counts, ensure_ascii=False, sort_keys=True))

        if args.oxigraph_url:
            report = await audit_oxigraph(base_url=args.oxigraph_url)
        else:
            report = await audit_database(database, venue_id=args.venue)
        if args.report_out:
            report_path = Path(args.report_out)
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(f"Audit report written to {report_path}")
        print(summarize_audit(report))
        shacl = report.get("shacl") or {}
        shacl_violations = int(shacl.get("violation_count") or 0) if shacl.get("available") else 0
        if args.fail_on_violations and (
            report.get("violation_count", 0) > 0 or shacl_violations > 0
        ):
            return 1
        return 0
    finally:
        close = getattr(database, "close", None)
        if close is not None:
            await close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", default="", help="SQLite database path (instead of PostgreSQL)")
    parser.add_argument("--venue", default=os.environ.get("DEFAULT_VENUE_ID", ""), help="venue_id filter")
    parser.add_argument("--ttl-out", default=str(PROJECT_ROOT / "artifacts" / "ontology" / "scenic.ttl"))
    parser.add_argument("--report-out", default=str(PROJECT_ROOT / "artifacts" / "ontology" / "audit-report.json"))
    parser.add_argument("--shapes-out", default="", help="optional path to write generated SHACL shapes Turtle")
    parser.add_argument("--oxigraph-url", default=os.environ.get("OXIGRAPH_URL", ""))
    parser.add_argument("--fail-on-violations", action="store_true")
    args = parser.parse_args()
    if args.venue == "":
        args.venue = None
    raise SystemExit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
