"""Business ontology schema loader for Memory Palace OS.

`ontology/scenic.yaml` is the single source of truth for business concepts,
relations and enums. This module only reads it - the database remains the source
of truth for runtime facts.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SCHEMA_PATH = REPO_ROOT / "ontology" / "scenic.yaml"

ONTO_PREFIX = "https://memory-palace.example.com/ontology/"
INST_PREFIX = "https://memory-palace.example.com/instance/"
SEMVER_PATTERN = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


@lru_cache(maxsize=8)
def _load_cached(path_key: str, mtime_ns: int) -> dict[str, Any]:
    with open(path_key, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def load_ontology(path: str | Path | None = None) -> dict[str, Any]:
    """Load the ontology YAML (cached per path + mtime so edits apply immediately)."""
    schema_path = Path(path) if path else DEFAULT_SCHEMA_PATH
    resolved = schema_path.resolve()
    try:
        mtime_ns = resolved.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    return _load_cached(str(resolved), mtime_ns)


def _resolve_class_name(name: str, classes: dict[str, Any]) -> str | None:
    if not name:
        return None
    key = name.strip()
    if key in classes:
        return key
    lowered = key.lower()
    for class_name, spec in classes.items():
        if class_name.lower() == lowered:
            return class_name
        aliases = (spec or {}).get("aliases") or []
        if any(str(alias).lower() == lowered for alias in aliases):
            return class_name
    for class_name, spec in classes.items():
        if lowered in class_name.lower():
            return class_name
        aliases = (spec or {}).get("aliases") or []
        if any(lowered in str(alias).lower() for alias in aliases):
            return class_name
    return None


def list_concepts(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return a compact list of every class concept."""
    data = load_ontology(path)
    concepts: list[dict[str, Any]] = []
    for name, spec in (data.get("classes") or {}).items():
        spec = spec or {}
        annotations = spec.get("annotations") or {}
        concepts.append(
            {
                "name": name,
                "kind": "class",
                "description": spec.get("description") or "",
                "owner": annotations.get("owner"),
                "source_table": annotations.get("source_table"),
            }
        )
    return concepts


def list_enums(path: str | Path | None = None) -> list[dict[str, Any]]:
    data = load_ontology(path)
    enums: list[dict[str, Any]] = []
    for name, spec in (data.get("enums") or {}).items():
        spec = spec or {}
        enums.append(
            {
                "name": name,
                "kind": "enum",
                "description": spec.get("description") or "",
                "values": list((spec.get("permissible_values") or {}).keys()),
            }
        )
    return enums


def get_concept(name: str, path: str | Path | None = None) -> dict[str, Any] | None:
    """Return concept detail including attributes, outgoing and incoming relations."""
    data = load_ontology(path)
    classes = data.get("classes") or {}
    slots = data.get("slots") or {}
    enums = data.get("enums") or {}

    class_name = _resolve_class_name(name, classes)
    if class_name is None:
        enum_key = next((k for k in enums if k.lower() == (name or "").strip().lower()), None)
        if enum_key:
            spec = enums[enum_key] or {}
            return {
                "name": enum_key,
                "kind": "enum",
                "description": spec.get("description") or "",
                "values": [
                    {"value": value, "label": label}
                    for value, label in (spec.get("permissible_values") or {}).items()
                ],
            }
        return None

    spec = classes[class_name] or {}
    annotations = spec.get("annotations") or {}
    attributes = []
    for attr_name, attr in (spec.get("attributes") or {}).items():
        attr = attr or {}
        attributes.append(
            {
                "name": attr_name,
                "description": attr.get("description") or "",
                "range": attr.get("range") or "string",
                "key": bool(attr.get("key")),
            }
        )

    outgoing = []
    for slot_name in spec.get("slots") or []:
        slot = slots.get(slot_name) or {}
        outgoing.append(
            {
                "name": slot_name,
                "description": slot.get("description") or "",
                "target": slot.get("range") or "string",
                "inverse": (slot.get("annotations") or {}).get("inverse"),
            }
        )

    incoming = []
    for slot_name, slot in slots.items():
        if (slot or {}).get("range") != class_name:
            continue
        for source_name, source_spec in classes.items():
            if slot_name in ((source_spec or {}).get("slots") or []):
                incoming.append(
                    {
                        "name": slot_name,
                        "description": (slot or {}).get("description") or "",
                        "source": source_name,
                        "inverse": ((slot or {}).get("annotations") or {}).get("inverse"),
                    }
                )

    return {
        "name": class_name,
        "kind": "class",
        "description": spec.get("description") or "",
        "owner": annotations.get("owner"),
        "source_table": annotations.get("source_table"),
        "attributes": attributes,
        "relations": outgoing,
        "incoming": incoming,
    }


def search_concepts(query: str, path: str | Path | None = None) -> list[dict[str, Any]]:
    """Case-insensitive search over class name, description and aliases."""
    data = load_ontology(path)
    term = (query or "").strip().lower()
    if not term:
        return list_concepts(path)
    results: list[dict[str, Any]] = []
    for name, spec in (data.get("classes") or {}).items():
        spec = spec or {}
        haystack = " ".join(
            [
                name,
                spec.get("description") or "",
                " ".join(str(a) for a in (spec.get("aliases") or [])),
            ]
        ).lower()
        if term in haystack:
            annotations = spec.get("annotations") or {}
            results.append(
                {
                    "name": name,
                    "kind": "class",
                    "description": spec.get("description") or "",
                    "owner": annotations.get("owner"),
                    "source_table": annotations.get("source_table"),
                }
            )
    for enum_name, spec in (data.get("enums") or {}).items():
        spec = spec or {}
        haystack = f"{enum_name} {spec.get('description') or ''}".lower()
        if term in haystack:
            results.append(
                {
                    "name": enum_name,
                    "kind": "enum",
                    "description": spec.get("description") or "",
                }
            )
    return results


def instance_iri(kind: str, identifier: Any) -> str:
    """Build the full IRI for an instance (no surrounding angle brackets)."""
    from urllib.parse import quote

    return f"{INST_PREFIX}{kind}/{quote(str(identifier), safe='')}"


def ontology_classes(path: str | Path | None = None) -> list[str]:
    return list((load_ontology(path).get("classes") or {}).keys())


def ontology_version(path: str | Path | None = None) -> str:
    """Return the declared ontology version (semver string)."""
    return str(load_ontology(path).get("version") or "")


def ontology_meta(path: str | Path | None = None) -> dict[str, Any]:
    """Return compact ontology metadata (version, counts, identity)."""
    data = load_ontology(path)
    return {
        "id": data.get("id"),
        "name": data.get("name"),
        "title": data.get("title"),
        "description": data.get("description"),
        "version": str(data.get("version") or ""),
        "updated_at": data.get("updated_at"),
        "class_count": len(data.get("classes") or {}),
        "slot_count": len(data.get("slots") or {}),
        "enum_count": len(data.get("enums") or {}),
    }


def key_attribute(class_name: str, path: str | Path | None = None) -> str | None:
    """Return the first ``key: true`` attribute of an ontology class, if any."""
    spec = (load_ontology(path).get("classes") or {}).get(class_name) or {}
    for attr_name, attr in (spec.get("attributes") or {}).items():
        if (attr or {}).get("key"):
            return attr_name
    return None


def validate_ontology(path: str | Path | None = None) -> list[str]:
    """Lightweight structural checks so the YAML stays a usable single source."""
    data = load_ontology(path)
    problems: list[str] = []
    classes = data.get("classes") or {}
    slots = data.get("slots") or {}
    enums = data.get("enums") or {}
    scalar_ranges = {"string", "integer", "decimal", "boolean", "date", "datetime"}

    version = str(data.get("version") or "")
    if not version:
        problems.append("ontology: missing version")
    elif not SEMVER_PATTERN.match(version):
        problems.append(f"ontology: invalid version {version!r} (expected MAJOR.MINOR.PATCH)")

    for class_name, spec in classes.items():
        spec = spec or {}
        if not spec.get("description"):
            problems.append(f"class {class_name}: missing description")
        for attr_name, attr in (spec.get("attributes") or {}).items():
            attr = attr or {}
            rng = attr.get("range") or "string"
            if rng not in scalar_ranges and rng not in enums and rng not in classes:
                problems.append(f"class {class_name}.{attr_name}: unknown range {rng}")
        for slot_name in spec.get("slots") or []:
            if slot_name not in slots:
                problems.append(f"class {class_name}: unknown slot {slot_name}")
    for slot_name, slot in slots.items():
        slot = slot or {}
        rng = slot.get("range")
        if rng and rng not in classes and rng not in scalar_ranges:
            problems.append(f"slot {slot_name}: unknown range {rng}")
        if not slot.get("description"):
            problems.append(f"slot {slot_name}: missing description")
    for enum_name, spec in enums.items():
        if not (spec or {}).get("permissible_values"):
            problems.append(f"enum {enum_name}: no permissible values")
    return problems
