"""Unit tests for the business ontology schema loader."""

from src.memory_palace.ontology import (
    get_concept,
    list_concepts,
    list_enums,
    search_concepts,
    validate_ontology,
)


def test_ontology_document_is_structurally_valid() -> None:
    assert validate_ontology() == []


def test_core_concepts_exist_in_both_loops() -> None:
    names = {concept["name"] for concept in list_concepts()}
    assert len(names) >= 25
    # Event response loop
    for required in {"Incident", "SituationAlert", "MonitoringSignal", "Task", "Approval", "AdviceRun", "AdviceDecision"}:
        assert required in names
    # Knowledge loop
    for required in {"SOP", "KnowledgeHit", "KnowledgeGap", "ExperienceCard", "ExpertProfile"}:
        assert required in names


def test_concept_detail_exposes_attributes_and_relations() -> None:
    concept = get_concept("Incident")
    assert concept is not None
    assert concept["kind"] == "class"
    assert concept["owner"]
    assert concept["source_table"] == "scenic_incidents"

    attribute_names = {item["name"] for item in concept["attributes"]}
    assert {"incident_id", "lifecycle", "priority", "resolved_at"} <= attribute_names

    relations = {item["name"]: item for item in concept["relations"]}
    assert relations["hasEvidence"]["target"] == "EventEvidence"
    assert relations["hasTask"]["target"] == "Task"
    assert relations["convertedFromAlert"]["target"] == "SituationAlert"

    incoming = {item["name"]: item for item in concept["incoming"]}
    assert incoming["convertedToIncident"]["source"] == "SituationAlert"
    assert incoming["evidenceOfIncident"]["source"] == "EventEvidence"


def test_concept_lookup_is_case_insensitive_and_searchable() -> None:
    assert get_concept("incident")["name"] == "Incident"
    hits = {item["name"] for item in search_concepts("事件")}
    assert "Incident" in hits
    enum_hits = {item["name"] for item in search_concepts("七态")}
    assert "IncidentLifecycle" in enum_hits


def test_enums_are_published() -> None:
    enums = {item["name"]: item for item in list_enums()}
    assert enums["IncidentLifecycle"]["values"] == [
        "DETECTED",
        "TRIAGED",
        "DISPATCHED",
        "ACKNOWLEDGED",
        "MITIGATING",
        "RESOLVED",
        "CLOSED",
    ]
    assert "GROUNDED" in enums["EvidenceStatus"]["values"]
    assert "ADOPT" in enums["DecisionType"]["values"]
