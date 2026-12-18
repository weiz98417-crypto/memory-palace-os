"""Subgraph extraction for the incident relation view."""

from __future__ import annotations

from typing import Any

from .schema import instance_iri

# Only follow evidence-chain relations; shared hubs (venue/zone/user) and
# high-volume children (findings are excluded) would blow up the graph.
GRAPH_PREDICATES = frozenset(
    {
        "inVenue",
        "observedInZone",
        "firstSignal",
        "latestSignal",
        "convertedToIncident",
        "convertedFromAlert",
        "hasEvidence",
        "evidenceOfIncident",
        "submittedBy",
        "hasAdviceRun",
        "adviceRunForIncident",
        "hasDecision",
        "decisionOfAdviceRun",
        "decisionByUser",
        "hasTask",
        "taskForIncident",
        "repairTask",
        "diversionTask",
        "dependsOn",
        "assignedTo",
        "hasApproval",
        "approvalForIncident",
        "approvalForTask",
        "hasReceipt",
        "receiptForIncident",
        "receiptForTask",
        "hasKnowledgeHit",
        "hitForIncident",
        "hitReferencesSOP",
        "hasActivity",
        "activityOfIncident",
        "cardFromIncident",
        "cardFromInterview",
        "cardByExpert",
        "interviewWithExpert",
        "governedBy",
    }
)
LEAF_TYPES = frozenset({"Zone", "Venue", "User", "SOP", "ExpertProfile", "Definition"})


def _label_for(iri: str, labels: dict[str, str], props: dict[str, str]) -> str:
    return str(
        labels.get(iri)
        or props.get("title")
        or props.get("name")
        or props.get("display_name")
        or props.get("normalized_query")
        or props.get("description")
        or ""
    )


def incident_subgraph(
    graph: Any,
    incident_id: str,
    *,
    max_depth: int = 3,
    max_nodes: int = 300,
) -> dict[str, Any]:
    """Return a bounded neighbourhood (BFS) around one incident instance."""
    root = instance_iri("incident", incident_id)
    if root not in graph.types:
        return {"root": root, "found": False, "nodes": [], "edges": []}

    adjacency: dict[str, set[tuple[str, str]]] = {}
    for record in graph.records:
        if record.get("o_kind") != "iri":
            continue
        if record.get("p") not in GRAPH_PREDICATES:
            continue
        source, target = record["s"], record["o"]
        adjacency.setdefault(source, set()).add((target, record["p"]))
        adjacency.setdefault(target, set()).add((source, record["p"]))

    visited: set[str] = {root}
    frontier: set[str] = {root}
    depth = 0
    while frontier and depth < max_depth:
        next_frontier: set[str] = set()
        for node in sorted(frontier):
            if graph.types.get(node) in LEAF_TYPES:
                continue
            for neighbour, _predicate in sorted(adjacency.get(node, ())):
                if neighbour in visited:
                    continue
                if len(visited) >= max_nodes:
                    break
                visited.add(neighbour)
                next_frontier.add(neighbour)
        frontier = next_frontier
        depth += 1

    literal_props: dict[str, dict[str, str]] = {iri: {} for iri in visited}
    for record in graph.records:
        if record.get("o_kind") == "literal" and record["s"] in visited:
            literal_props.setdefault(record["s"], {})[record["p"]] = record["o"]

    nodes = []
    for iri in sorted(visited):
        props = literal_props.get(iri, {})
        nodes.append(
            {
                "id": iri,
                "type": graph.types.get(iri, ""),
                "label": _label_for(iri, graph.labels, props),
                "is_root": iri == root,
                "properties": props,
            }
        )

    edges = []
    seen_edges: set[tuple[str, str, str]] = set()
    for record in graph.records:
        if record.get("o_kind") != "iri":
            continue
        if record.get("p") not in GRAPH_PREDICATES:
            continue
        if record["s"] not in visited or record["o"] not in visited:
            continue
        edge = (record["s"], record["p"], record["o"])
        if edge in seen_edges:
            continue
        seen_edges.add(edge)
        edges.append({"source": record["s"], "predicate": record["p"], "target": record["o"]})

    return {"root": root, "found": True, "nodes": nodes, "edges": edges}


async def incident_graph_from_database(
    database: Any, incident_id: str, *, venue_id: str | None = None
) -> dict[str, Any] | None:
    """Build the derived graph for an incident's venue and return its subtree."""
    from .exporter import build_graph

    if venue_id is None:
        row = await database.fetch_one(
            "SELECT venue_id FROM scenic_incidents WHERE incident_id = ?",
            (incident_id,),
        )
        if not row:
            return None
        venue_id = str(dict(row).get("venue_id") or "")
    graph = await build_graph(database, venue_id=venue_id)
    result = incident_subgraph(graph, incident_id)
    if not result.get("found"):
        return None
    return result


async def incident_subgraph_from_store(
    store: Any,
    incident_id: str,
    *,
    max_depth: int = 3,
    max_nodes: int = 300,
) -> dict[str, Any]:
    """Return a bounded incident neighbourhood from an RDF SPARQL store."""
    root = instance_iri("incident", incident_id)
    rdf_type = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
    rdfs_label = "http://www.w3.org/2000/01/rdf-schema#label"
    onto_prefix = "https://memory-palace.example.com/ontology/"

    labels = {
        row["s"]: row["l"]
        for row in await store.query(f"SELECT ?s ?l WHERE {{ ?s <{rdfs_label}> ?l }}")
    }
    types: dict[str, str] = {}
    for row in await store.query(f"SELECT ?s ?t WHERE {{ ?s <{rdf_type}> ?t }}"):
        if row.get("s") and row.get("t"):
            types[row["s"]] = str(row["t"]).rstrip("/").rsplit("/", 1)[-1]
    if root not in types:
        return {"root": root, "found": False, "nodes": [], "edges": []}

    visited: set[str] = {root}
    frontier: set[str] = {root}
    depth = 0
    edges: set[tuple[str, str, str]] = set()
    literal_props: dict[str, dict[str, str]] = {}

    while frontier and depth < max_depth:
        next_frontier: set[str] = set()
        for node in sorted(frontier):
            if len(visited) >= max_nodes:
                break
            if types.get(node) in LEAF_TYPES:
                continue
            query = (
                "SELECT ?s ?p ?o (isIRI(?o) AS ?oIsIri) WHERE {"
                f" {{ BIND(<{node}> AS ?s) ?s ?p ?o }}"
                f" UNION {{ ?s ?p <{node}> . BIND(<{node}> AS ?o) }}"
                " }"
            )
            for row in await store.query(query):
                subject, predicate, obj = row.get("s"), row.get("p"), row.get("o")
                if not subject or not predicate or obj is None:
                    continue
                if not str(predicate).startswith(onto_prefix):
                    continue
                local_predicate = str(predicate)[len(onto_prefix):]
                if row.get("oIsIri") == "true":
                    if local_predicate not in GRAPH_PREDICATES:
                        continue
                    edges.add((subject, local_predicate, obj))
                    for candidate in (subject, obj):
                        if candidate not in visited and len(visited) < max_nodes:
                            visited.add(candidate)
                            next_frontier.add(candidate)
                else:
                    literal_props.setdefault(subject, {})[local_predicate] = obj
        frontier = next_frontier
        depth += 1

    nodes = []
    for iri in sorted(visited):
        props = literal_props.get(iri, {})
        nodes.append(
            {
                "id": iri,
                "type": types.get(iri, ""),
                "label": _label_for(iri, labels, props),
                "is_root": iri == root,
                "properties": props,
            }
        )
    return {
        "root": root,
        "found": True,
        "nodes": nodes,
        "edges": [
            {"source": source, "predicate": predicate, "target": target}
            for source, predicate, target in sorted(edges)
        ],
    }


__all__ = [
    "GRAPH_PREDICATES",
    "LEAF_TYPES",
    "incident_graph_from_database",
    "incident_subgraph",
    "incident_subgraph_from_store",
]
