"""Static reconciliation tests for ontology/mapping.yaml."""

from __future__ import annotations

import copy

import yaml

from src.memory_palace.ontology.mapping import (
    load_mapping,
    validate_mapping,
)


def test_mapping_is_consistent_with_ontology() -> None:
    assert validate_mapping() == []


def test_mapping_detects_unknown_class_field_and_relation(tmp_path) -> None:
    data = copy.deepcopy(load_mapping())
    del data["objects"]["Incident"]
    data["objects"]["Venue"]["fields"]["not_an_attribute"] = "id"
    data["objects"]["Task"]["relations"]["not_a_slot"] = "id → Task"
    mapping_path = tmp_path / "mapping.yaml"
    mapping_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    problems = validate_mapping(mapping_path=mapping_path)
    assert any("Incident: missing mapping entry" in item for item in problems)
    assert any("Venue.not_an_attribute" in item for item in problems)
    assert any("Task.not_a_slot" in item for item in problems)
