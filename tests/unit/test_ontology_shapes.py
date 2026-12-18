"""Unit tests for SHACL shapes generated from the business ontology."""

from __future__ import annotations

import pytest

from src.memory_palace.ontology.schema import load_ontology
from src.memory_palace.ontology.shacl import validate_store, validate_turtle
from src.memory_palace.ontology.shapes import build_shapes_turtle, shape_stats
from src.memory_palace.ontology.store import InMemorySparqlStore

INST = "https://memory-palace.example.com/instance/"
PREFIXES = (
    "@prefix mp: <https://memory-palace.example.com/ontology/> .\n"
    f"@prefix mpi: <{INST}> .\n"
)


def test_shapes_are_generated_from_the_ontology() -> None:
    shapes = build_shapes_turtle()
    stats = shape_stats(shapes)
    class_count = len(load_ontology()["classes"])
    assert stats["node_shape_count"] == class_count == 26
    assert stats["property_shape_count"] >= 200

    # Key attribute is required; enum values are closed; relations are typed.
    assert "sh:targetClass mp:Incident" in shapes
    assert "sh:path mp:incident_id" in shapes
    assert "sh:minCount 1" in shapes
    assert '"DETECTED"' in shapes
    assert "sh:class mp:Task" in shapes


def test_valid_minimal_incident_conforms() -> None:
    turtle = (
        PREFIXES
        + f"<{INST}incident/inc-good> a mp:Incident ;\n"
        + '    mp:incident_id "inc-good" ;\n'
        + '    mp:lifecycle "TRIAGED" ;\n'
        + '    mp:priority "P1" .\n'
    )
    report = validate_turtle(turtle)
    assert report["available"] is True
    assert report["ok"] is True, report
    assert report["violation_count"] == 0
    assert report["ontology_version"] == "1.0.0"


def test_shacl_flags_bad_enum_missing_key_and_dangling_relation() -> None:
    turtle = (
        PREFIXES
        + f"<{INST}incident/inc-bad> a mp:Incident ;\n"
        + '    mp:lifecycle "NOT_A_STATE" ;\n'
        + '    mp:priority "P1" ;\n'
        + f"    mp:hasTask <{INST}task/missing> .\n"
    )
    report = validate_turtle(turtle)
    assert report["ok"] is False
    paths = {violation["path"] for violation in report["violations"]}
    assert "mp:lifecycle" in paths  # enum closed by sh:in
    assert "mp:incident_id" in paths  # key attribute minCount
    assert "mp:hasTask" in paths  # dangling relation target lacks rdf:type mp:Task
    constraints = {violation["constraint"] for violation in report["violations"]}
    assert {
        "sh:InConstraintComponent",
        "sh:MinCountConstraintComponent",
        "sh:ClassConstraintComponent",
    } <= constraints


def _violation_keys(report: dict) -> set[tuple[str, str, str]]:
    return {
        (
            str(item.get("focus_node")),
            str(item.get("path")),
            str(item.get("constraint")),
        )
        for item in report.get("violations", [])
    }


@pytest.mark.asyncio
async def test_sparql_store_validation_matches_pyshacl() -> None:
    graphs = [
        PREFIXES
        + f"<{INST}incident/inc-good> a mp:Incident ;\n"
        + '    mp:incident_id "inc-good" ;\n'
        + '    mp:lifecycle "TRIAGED" ;\n'
        + '    mp:priority "P1" .\n',
        PREFIXES
        + f"<{INST}incident/inc-bad> a mp:Incident ;\n"
        + '    mp:lifecycle "NOT_A_STATE" ;\n'
        + '    mp:priority "P1" ;\n'
        + '    mp:title 42 ;\n'
        + f"    mp:hasTask <{INST}task/missing> .\n",
    ]
    for turtle in graphs:
        store = InMemorySparqlStore()
        await store.replace(turtle)
        canonical = validate_turtle(turtle)
        fast = await validate_store(store)
        assert fast["engine"] == "sparql"
        assert fast["ok"] == canonical["ok"]
        assert fast["violation_count"] == canonical["violation_count"]
        assert _violation_keys(fast) == _violation_keys(canonical)
        assert fast["shape_count"] == canonical["shape_count"]
        assert fast["property_shape_count"] == canonical["property_shape_count"]
