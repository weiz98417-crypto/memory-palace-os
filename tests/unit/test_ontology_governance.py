"""Unit tests for ontology version governance (semver, changelog, baselines)."""

from __future__ import annotations

import copy
import shutil

from src.memory_palace.ontology.governance import (
    check_version_transition,
    diff_ontology,
    load_changelog,
    required_bump,
    validate_governance,
)
from src.memory_palace.ontology.schema import load_ontology, ontology_meta, ontology_version


def test_ontology_declares_version_and_meta() -> None:
    assert ontology_version() == "1.0.0"
    meta = ontology_meta()
    assert meta["version"] == "1.0.0"
    assert meta["class_count"] >= 26
    assert meta["slot_count"] >= 49
    assert meta["enum_count"] >= 16


def test_current_governance_files_are_valid() -> None:
    assert validate_governance() == []
    changelog = load_changelog()
    assert any(str(entry.get("version")) == "1.0.0" for entry in changelog["entries"])


def test_additive_change_requires_minor_bump() -> None:
    baseline = load_ontology()
    updated = copy.deepcopy(baseline)
    updated["classes"]["Incident"]["attributes"]["summary"] = {
        "description": "一句话摘要",
        "range": "string",
    }
    diff = diff_ontology(baseline, updated)
    assert diff["breaking"] == []
    assert any("summary added" in item for item in diff["compatible"])
    assert required_bump(diff) == "minor"

    errors = check_version_transition("1.0.0", "1.0.0", diff)
    assert errors and "minor bump required" in errors[0]
    assert check_version_transition("1.0.0", "1.1.0", diff) == []
    assert check_version_transition("1.0.0", "2.0.0", diff) == []


def test_breaking_change_requires_major_bump() -> None:
    baseline = load_ontology()
    updated = copy.deepcopy(baseline)
    del updated["enums"]["Severity"]["permissible_values"]["P1"]
    diff = diff_ontology(baseline, updated)
    assert any("Severity: value P1 removed" in item for item in diff["breaking"])
    assert required_bump(diff) == "major"

    assert check_version_transition("1.0.0", "1.1.0", diff)
    assert check_version_transition("1.0.0", "2.0.0", diff) == []


def test_range_change_is_breaking_but_description_edit_is_not() -> None:
    baseline = load_ontology()
    changed_range = copy.deepcopy(baseline)
    changed_range["classes"]["Incident"]["attributes"]["priority"]["range"] = "string"
    diff = diff_ontology(baseline, changed_range)
    assert any("range changed" in item for item in diff["breaking"])
    assert required_bump(diff) == "major"

    described = copy.deepcopy(baseline)
    described["classes"]["Incident"]["description"] = "更新后的描述"
    assert diff_ontology(baseline, described) == {"breaking": [], "compatible": []}
    assert required_bump(diff_ontology(baseline, described)) == "none"


def test_validate_governance_detects_unversioned_drift(tmp_path) -> None:
    schema_path = tmp_path / "scenic.yaml"
    changelog_path = tmp_path / "CHANGELOG.yaml"
    versions_dir = tmp_path / "versions"
    versions_dir.mkdir()
    shutil.copy("ontology/scenic.yaml", schema_path)
    shutil.copy("ontology/CHANGELOG.yaml", changelog_path)
    shutil.copy("ontology/versions/scenic-1.0.0.yaml", versions_dir / "scenic-1.0.0.yaml")

    assert validate_governance(schema_path, changelog_path, versions_dir) == []

    # Mutate the model without bumping the version -> drift must be reported.
    doc = load_ontology(schema_path)
    updated = copy.deepcopy(doc)
    del updated["enums"]["Severity"]["permissible_values"]["P4"]
    import yaml

    schema_path.write_text(
        yaml.safe_dump(updated, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    problems = validate_governance(schema_path, changelog_path, versions_dir)
    assert any("without bumping version 1.0.0" in item for item in problems)
