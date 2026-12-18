"""MCP server exposing the Memory Palace OS business ontology (read-only).

Tools:
- search_concept / get_concept / get_neighbors: read ontology/scenic.yaml
- get_ontology_meta: ontology version, update date and model counts
- list_definitions / get_definition: versioned operational definitions (口径)
- run_sparql: read-only SPARQL against the derived Oxigraph graph
- get_incident_graph: call the memory-palace API for the incident relation graph
- audit_ontology: run the SPARQL invariant + SHACL audit against Oxigraph

The MCP server never writes business state and never holds database credentials.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from .actions import get_action as _get_action, list_actions
from .definitions import get_definition as _get_definition, list_definitions
from .integrity import summarize_audit
from .schema import (
    get_concept as _get_concept,
    ontology_meta,
    search_concepts,
)
from .store import OxigraphHttpStore

_FORBIDDEN_SPARQL = re.compile(
    r"\b(INSERT|DELETE|DROP|CLEAR|LOAD|CREATE|MOVE|COPY|ADD|UPDATE)\b"
)
_QUERY_FORMS = re.compile(r"\b(SELECT|ASK|CONSTRUCT|DESCRIBE)\b")


def is_read_only_sparql(query: str) -> bool:
    """Reject SPARQL update keywords (naive string/comment scrubbing)."""
    scrubbed = re.sub(r"#.*", "", query or "")
    scrubbed = re.sub(r'"(?:[^"\\]|\\.)*"', '""', scrubbed)
    upper = scrubbed.upper()
    return bool(_QUERY_FORMS.search(upper)) and not _FORBIDDEN_SPARQL.search(upper)


def tool_search_concept(query: str) -> str:
    return json.dumps(
        {"concepts": search_concepts(query)}, ensure_ascii=False
    )


def tool_get_concept(concept: str) -> str:
    detail = _get_concept(concept)
    if detail is None:
        return json.dumps({"error": f"unknown concept: {concept}"}, ensure_ascii=False)
    return json.dumps(detail, ensure_ascii=False)


def tool_get_neighbors(concept: str) -> str:
    detail = _get_concept(concept)
    if detail is None:
        return json.dumps({"error": f"unknown concept: {concept}"}, ensure_ascii=False)
    payload = {
        "concept": detail.get("name"),
        "description": detail.get("description"),
        "outgoing": detail.get("relations", []),
        "incoming": detail.get("incoming", []),
    }
    return json.dumps(payload, ensure_ascii=False)


def tool_ontology_meta() -> str:
    """Return ontology version, update date, class/slot/enum counts and definitions."""
    meta = ontology_meta()
    meta["published_definition_count"] = len(list_definitions())
    return json.dumps(meta, ensure_ascii=False)


def tool_list_actions() -> str:
    """List ontology-declared business actions (roles, preconditions, effects)."""
    actions = list_actions()
    return json.dumps({"actions": actions, "count": len(actions)}, ensure_ascii=False)


def tool_get_action(action_id: str) -> str:
    """Return one ontology action specification by id (e.g. CLOSE_INCIDENT)."""
    action = _get_action(action_id)
    if action is None:
        return json.dumps({"error": f"unknown action: {action_id}"}, ensure_ascii=False)
    return json.dumps(action, ensure_ascii=False)


def tool_list_definitions(status: str = "PUBLISHED") -> str:
    """List versioned operational definitions (口径/定义)."""
    status_filter = (status or "").strip().upper()
    entries = list_definitions(
        status=None if status_filter in ("", "ALL") else status_filter
    )
    return json.dumps({"definitions": entries, "count": len(entries)}, ensure_ascii=False)


def tool_get_definition(definition_id: str) -> str:
    entry = _get_definition(definition_id)
    if entry is None:
        return json.dumps(
            {"error": f"unknown definition: {definition_id}"}, ensure_ascii=False
        )
    return json.dumps(entry, ensure_ascii=False)


async def tool_run_sparql(query: str) -> str:
    if not is_read_only_sparql(query):
        return json.dumps(
            {"error": "only read-only SELECT/ASK/CONSTRUCT/DESCRIBE SPARQL is allowed"},
            ensure_ascii=False,
        )
    try:
        rows = await OxigraphHttpStore().query(query)
    except Exception as exc:  # surface a short message, never credentials
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)
    return json.dumps({"rows": rows, "count": len(rows)}, ensure_ascii=False)


async def tool_get_incident_graph(incident_id: str) -> str:
    from .graph import incident_subgraph_from_store

    # Primary: read the derived graph directly from Oxigraph (no API key needed).
    try:
        payload = await incident_subgraph_from_store(OxigraphHttpStore(), incident_id)
        return json.dumps(payload, ensure_ascii=False)
    except Exception as store_error:
        error_text = f"{type(store_error).__name__}: {store_error}"

    # Fallback: call the memory-palace API endpoint when one is configured.
    import httpx

    base = (os.environ.get("MEMORY_PALACE_BASE_URL") or "http://127.0.0.1:8090").rstrip("/")
    api_key = (os.environ.get("MEMORY_PALACE_API_KEY") or "").strip()
    headers = {"X-API-Key": api_key} if api_key else {}
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            response = await client.get(
                f"{base}/api/v1/ontology/incidents/{incident_id}/graph",
                headers=headers,
            )
    except Exception as exc:
        return json.dumps(
            {"error": f"oxigraph unavailable ({error_text}); API error: {type(exc).__name__}: {exc}"},
            ensure_ascii=False,
        )
    if response.status_code != 200:
        return json.dumps(
            {
                "error": f"oxigraph unavailable ({error_text}); HTTP {response.status_code}",
                "detail": response.text[:500],
            },
            ensure_ascii=False,
        )
    return response.text


async def tool_audit_ontology() -> str:
    from .service import audit_oxigraph

    try:
        report = await audit_oxigraph()
    except Exception as exc:
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)
    return json.dumps(
        {"summary": summarize_audit(report), "report": report}, ensure_ascii=False
    )


def create_server() -> Any:
    from mcp.server.fastmcp import FastMCP

    server = FastMCP(
        "memory-palace-ontology",
        instructions=(
            "Memory Palace OS 业务本体（事件响应环 + 经验传承环）。"
            "先用 search_concept 找概念，get_concept 看定义、属性与归属，"
            "get_neighbors 看关系；get_ontology_meta 看本体版本；"
            "list_actions / get_action 查动作规格（角色、前置条件、效果）；"
            "list_definitions / get_definition 查运营口径；"
            "run_sparql 查导出的 RDF 图（只读）；"
            "get_incident_graph 查事件的证据链关系图；"
            "audit_ontology 跑不变量 + SHACL 审计。"
            "业务事实以 PostgreSQL 为准；本体与 RDF 图是语义投影。"
        ),
    )

    server.tool(name="search_concept")(tool_search_concept)
    server.tool(name="get_concept")(tool_get_concept)
    server.tool(name="get_neighbors")(tool_get_neighbors)
    server.tool(name="get_ontology_meta")(tool_ontology_meta)
    server.tool(name="list_actions")(tool_list_actions)
    server.tool(name="get_action")(tool_get_action)
    server.tool(name="list_definitions")(tool_list_definitions)
    server.tool(name="get_definition")(tool_get_definition)
    server.tool(name="run_sparql")(tool_run_sparql)
    server.tool(name="get_incident_graph")(tool_get_incident_graph)
    server.tool(name="audit_ontology")(tool_audit_ontology)
    return server


def main() -> None:
    create_server().run()


if __name__ == "__main__":
    main()
