"""High-level ontology service functions."""

from __future__ import annotations

from typing import Any

from .exporter import build_graph, export_turtle
from .graph import incident_graph_from_database, incident_subgraph
from .integrity import run_audit, summarize_audit
from .store import OxigraphHttpStore


async def audit_database(database: Any, *, venue_id: str | None = None) -> dict[str, Any]:
    """Export the current facts in-process and run every invariant query."""
    from .store import InMemorySparqlStore

    turtle, counts = await export_turtle(database, venue_id=venue_id)
    store = InMemorySparqlStore()
    await store.replace(turtle)
    report = await run_audit(store)
    report["venue_id"] = venue_id
    report["exported"] = counts
    return report


async def reload_oxigraph(
    database: Any, *, venue_id: str | None = None, base_url: str | None = None
) -> dict[str, Any]:
    """Export current facts into the Oxigraph HTTP store (full rebuild)."""
    turtle, counts = await export_turtle(database, venue_id=venue_id)
    store = OxigraphHttpStore(base_url)
    await store.replace(turtle)
    return {"venue_id": venue_id, "exported": counts, "oxigraph_url": store.base_url}


async def audit_oxigraph(
    *, base_url: str | None = None
) -> dict[str, Any]:
    """Run the invariant + SHACL audit against an already-loaded Oxigraph store."""
    store = OxigraphHttpStore(base_url)
    return await run_audit(store)


__all__ = [
    "audit_database",
    "audit_oxigraph",
    "build_graph",
    "export_turtle",
    "incident_graph_from_database",
    "incident_subgraph",
    "reload_oxigraph",
    "run_audit",
    "summarize_audit",
]
