"""Ontology version governance: semver rules, changelog and baseline snapshots.

`ontology/scenic.yaml` is the single source of truth for the business ontology,
so every model change must be versioned:

- add class / attribute / slot / enum value -> MINOR bump (backward compatible)
- remove or change range / key / multivalued -> MAJOR bump (breaking)
- non-model metadata edits (descriptions, comments) -> no bump required

Baseline snapshots live in ``ontology/versions/scenic-<version>.yaml`` and
version notes in ``ontology/CHANGELOG.yaml``. This module is side-effect free
and is exercised from tests/CI so unversioned drift fails fast.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from .schema import REPO_ROOT, SEMVER_PATTERN, load_ontology

CHANGELOG_PATH = REPO_ROOT / "ontology" / "CHANGELOG.yaml"
VERSIONS_DIR = REPO_ROOT / "ontology" / "versions"
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_version(version: str) -> tuple[int, int, int] | None:
    match = SEMVER_PATTERN.match(str(version or "").strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _load_yaml_file(path: str | Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def diff_ontology(old: dict[str, Any], new: dict[str, Any]) -> dict[str, list[str]]:
    """Classify ontology model changes into breaking vs backward-compatible."""
    breaking: list[str] = []
    compatible: list[str] = []

    old_classes = old.get("classes") or {}
    new_classes = new.get("classes") or {}
    for name in sorted(set(old_classes) - set(new_classes)):
        breaking.append(f"class {name} removed")
    for name in sorted(set(new_classes) - set(old_classes)):
        compatible.append(f"class {name} added")
    for name in sorted(set(old_classes) & set(new_classes)):
        old_spec = old_classes.get(name) or {}
        new_spec = new_classes.get(name) or {}

        old_attrs = old_spec.get("attributes") or {}
        new_attrs = new_spec.get("attributes") or {}
        for attr in sorted(set(old_attrs) - set(new_attrs)):
            breaking.append(f"class {name}: attribute {attr} removed")
        for attr in sorted(set(new_attrs) - set(old_attrs)):
            compatible.append(f"class {name}: attribute {attr} added")
        for attr in sorted(set(old_attrs) & set(new_attrs)):
            old_attr = old_attrs.get(attr) or {}
            new_attr = new_attrs.get(attr) or {}
            if (old_attr.get("range") or "string") != (new_attr.get("range") or "string"):
                breaking.append(
                    f"class {name}: attribute {attr} range changed "
                    f"{old_attr.get('range') or 'string'} -> {new_attr.get('range') or 'string'}"
                )
            if bool(old_attr.get("key")) != bool(new_attr.get("key")):
                breaking.append(f"class {name}: attribute {attr} key flag changed")

        old_slots = set(old_spec.get("slots") or [])
        new_slots = set(new_spec.get("slots") or [])
        for slot in sorted(old_slots - new_slots):
            breaking.append(f"class {name}: relation {slot} removed")
        for slot in sorted(new_slots - old_slots):
            compatible.append(f"class {name}: relation {slot} added")

    old_slots_def = old.get("slots") or {}
    new_slots_def = new.get("slots") or {}
    for name in sorted(set(old_slots_def) - set(new_slots_def)):
        breaking.append(f"slot {name} removed")
    for name in sorted(set(new_slots_def) - set(old_slots_def)):
        compatible.append(f"slot {name} added")
    for name in sorted(set(old_slots_def) & set(new_slots_def)):
        old_slot = old_slots_def.get(name) or {}
        new_slot = new_slots_def.get(name) or {}
        if old_slot.get("range") != new_slot.get("range"):
            breaking.append(
                f"slot {name}: range changed {old_slot.get('range')} -> {new_slot.get('range')}"
            )
        if bool(old_slot.get("multivalued")) != bool(new_slot.get("multivalued")):
            breaking.append(f"slot {name}: multivalued flag changed")

    old_enums = old.get("enums") or {}
    new_enums = new.get("enums") or {}
    for name in sorted(set(old_enums) - set(new_enums)):
        breaking.append(f"enum {name} removed")
    for name in sorted(set(new_enums) - set(old_enums)):
        compatible.append(f"enum {name} added")
    for name in sorted(set(old_enums) & set(new_enums)):
        old_values = set(((old_enums.get(name) or {}).get("permissible_values") or {}).keys())
        new_values = set(((new_enums.get(name) or {}).get("permissible_values") or {}).keys())
        for value in sorted(old_values - new_values):
            breaking.append(f"enum {name}: value {value} removed")
        for value in sorted(new_values - old_values):
            compatible.append(f"enum {name}: value {value} added")

    return {"breaking": breaking, "compatible": compatible}


def required_bump(diff: dict[str, list[str]]) -> str:
    if diff.get("breaking"):
        return "major"
    if diff.get("compatible"):
        return "minor"
    return "none"


def minimum_next_version(old_version: str, bump: str) -> tuple[int, int, int] | None:
    parsed = parse_version(old_version)
    if parsed is None:
        return None
    major, minor, patch = parsed
    if bump == "major":
        return major + 1, 0, 0
    if bump == "minor":
        return major, minor + 1, 0
    return major, minor, patch


def check_version_transition(
    old_version: str, new_version: str, diff: dict[str, list[str]]
) -> list[str]:
    old_parsed = parse_version(old_version)
    new_parsed = parse_version(new_version)
    if old_parsed is None:
        return [f"invalid baseline version {old_version!r}"]
    if new_parsed is None:
        return [f"invalid current version {new_version!r}"]
    if new_parsed < old_parsed:
        return [f"ontology version moved backwards: {old_version} -> {new_version}"]
    bump = required_bump(diff)
    minimum = minimum_next_version(old_version, bump)
    assert minimum is not None
    if new_parsed < minimum:
        changes = (diff.get("breaking") or []) + (diff.get("compatible") or [])
        sample = "; ".join(changes[:5])
        suffix = " ..." if len(changes) > 5 else ""
        return [
            f"ontology changed ({bump} bump required since {old_version}) but version is "
            f"{new_version}; expected at least "
            f"{minimum[0]}.{minimum[1]}.{minimum[2]} [{sample}{suffix}]"
        ]
    return []


def list_baselines(versions_dir: str | Path | None = None) -> list[tuple[str, Path]]:
    directory = Path(versions_dir) if versions_dir else VERSIONS_DIR
    if not directory.exists():
        return []
    baselines: list[tuple[tuple[int, int, int], str, Path]] = []
    for path in sorted(directory.glob("scenic-*.yaml")):
        version = path.stem[len("scenic-") :]
        parsed = parse_version(version)
        if parsed is not None:
            baselines.append((parsed, version, path))
    baselines.sort(key=lambda item: item[0])
    return [(version, path) for _, version, path in baselines]


def load_changelog(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else CHANGELOG_PATH
    if not target.exists():
        return {}
    return _load_yaml_file(target)


def validate_governance(
    schema_path: str | Path | None = None,
    changelog_path: str | Path | None = None,
    versions_dir: str | Path | None = None,
) -> list[str]:
    """Validate ontology version, changelog entry and baseline compatibility."""
    current = load_ontology(schema_path)
    problems: list[str] = []

    version = str(current.get("version") or "").strip()
    parsed_current = parse_version(version)
    if parsed_current is None:
        return [f"ontology: missing or invalid version {version!r}"]

    changelog = load_changelog(changelog_path)
    entries = changelog.get("entries")
    if not isinstance(entries, list) or not entries:
        problems.append("CHANGELOG: missing entries list")
        entries = []
    seen_versions: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            problems.append("CHANGELOG: entry must be a mapping")
            continue
        entry_version = str(entry.get("version") or "").strip()
        if parse_version(entry_version) is None:
            problems.append(f"CHANGELOG: invalid entry version {entry_version!r}")
            continue
        if entry_version in seen_versions:
            problems.append(f"CHANGELOG: duplicate entry for version {entry_version}")
        seen_versions.add(entry_version)
        if not DATE_PATTERN.match(str(entry.get("date") or "")):
            problems.append(f"CHANGELOG {entry_version}: missing/invalid date")
        if not str(entry.get("change_note") or "").strip():
            problems.append(f"CHANGELOG {entry_version}: missing change_note")
    if entries and version not in seen_versions:
        problems.append(f"CHANGELOG: missing entry for current ontology version {version}")
    for entry_version in seen_versions:
        entry_parsed = parse_version(entry_version)
        if entry_parsed is not None and entry_parsed > parsed_current:
            problems.append(
                f"CHANGELOG: entry {entry_version} is newer than ontology version {version}"
            )

    baselines = list_baselines(versions_dir)
    if not baselines:
        problems.append("ontology: no baseline snapshot found in ontology/versions")
        return problems

    applicable: list[tuple[str, Path]] = []
    for baseline_version, path in baselines:
        baseline_doc = _load_yaml_file(path)
        declared = str(baseline_doc.get("version") or "").strip()
        if declared != baseline_version:
            problems.append(
                f"baseline {path.name}: declared version {declared!r} != filename {baseline_version}"
            )
        parsed_baseline = parse_version(baseline_version)
        if parsed_baseline is not None and parsed_baseline <= parsed_current:
            applicable.append((baseline_version, path))

    if not applicable:
        problems.append(
            f"ontology: no baseline snapshot at or below current version {version}"
        )
        return problems

    baseline_version, baseline_path = applicable[-1]
    baseline_doc = _load_yaml_file(baseline_path)
    diff = diff_ontology(baseline_doc, current)

    if baseline_version == version:
        if diff["breaking"] or diff["compatible"]:
            bump = required_bump(diff)
            changes = (diff["breaking"] or []) + (diff["compatible"] or [])
            problems.append(
                f"ontology changed without bumping version {version} (requires {bump} bump): "
                + "; ".join(changes[:5])
            )
    else:
        problems.extend(check_version_transition(baseline_version, version, diff))

    return problems


__all__ = [
    "CHANGELOG_PATH",
    "VERSIONS_DIR",
    "check_version_transition",
    "diff_ontology",
    "list_baselines",
    "load_changelog",
    "minimum_next_version",
    "parse_version",
    "required_bump",
    "validate_governance",
]
