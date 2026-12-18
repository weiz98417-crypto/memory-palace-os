"""Unit tests for the read-only ontology MCP tool surface."""

import json

from src.memory_palace.ontology import mcp_server


def test_sparql_guard_only_allows_read_queries() -> None:
    assert mcp_server.is_read_only_sparql("SELECT * WHERE { ?s ?p ?o }")
    assert mcp_server.is_read_only_sparql(
        "PREFIX mp: <https://x/> ASK { ?s a mp:Incident }"
    )
    assert not mcp_server.is_read_only_sparql("INSERT DATA { <a> <b> <c> }")
    assert not mcp_server.is_read_only_sparql("DROP ALL")
    assert not mcp_server.is_read_only_sparql("CLEAR GRAPH <x>")


def test_concept_tool_helpers_return_json() -> None:
    found = json.loads(mcp_server.tool_search_concept("Incident"))
    assert any(item["name"] == "Incident" for item in found["concepts"])
    detail = json.loads(mcp_server.tool_get_concept("Incident"))
    assert detail["kind"] == "class"
    neighbors = json.loads(mcp_server.tool_get_neighbors("Incident"))
    assert any(rel["name"] == "hasTask" for rel in neighbors["outgoing"])
    missing = json.loads(mcp_server.tool_get_concept("NoSuchConcept"))
    assert "error" in missing


def test_ontology_meta_tool_reports_version() -> None:
    meta = json.loads(mcp_server.tool_ontology_meta())
    assert meta["version"] == "1.0.0"
    assert meta["class_count"] >= 26
    assert meta["published_definition_count"] >= 6


def test_action_tools_expose_ontology_actions() -> None:
    listed = json.loads(mcp_server.tool_list_actions())
    assert any(item["id"] == "RESOLVE_INCIDENT" for item in listed["actions"])
    detail = json.loads(mcp_server.tool_get_action("resolve_incident"))
    assert detail["target_class"] == "Incident"
    assert detail["actor_roles"] == ["manager", "admin"]
    missing = json.loads(mcp_server.tool_get_action("NO_SUCH_ACTION"))
    assert "error" in missing
