"""Versioned operational definitions registry (口径/定义).

`ontology/definitions.yaml` records business-facing thresholds and rule
definitions with owner, status, version and effective date. Only PUBLISHED
definitions are used at runtime; every change is an explicit new version.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from .schema import REPO_ROOT

DEFINITIONS_PATH = REPO_ROOT / "ontology" / "definitions.yaml"
DEFINITION_STATUSES = frozenset({"DRAFT", "PUBLISHED", "DEPRECATED"})
REQUIRED_FIELDS = ("id", "name", "definition", "owner", "status", "version", "effective_from")


@lru_cache(maxsize=8)
def _load_cached(path_key: str, mtime_ns: int) -> dict[str, Any]:
    with open(path_key, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def load_definitions(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else DEFINITIONS_PATH
    resolved = target.resolve()
    try:
        mtime_ns = resolved.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    return _load_cached(str(resolved), mtime_ns)


def _all_entries(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [entry for entry in (data.get("definitions") or []) if isinstance(entry, dict)]


def list_definitions(
    *,
    status: str | None = "PUBLISHED",
    rule_code: str | None = None,
    path: str | Path | None = None,
) -> list[dict[str, Any]]:
    entries = _all_entries(load_definitions(path))
    result: list[dict[str, Any]] = []
    for entry in entries:
        if status is not None and str(entry.get("status") or "") != status:
            continue
        if rule_code is not None:
            entry_rule = str(entry.get("rule_code") or "")
            if entry_rule != rule_code:
                continue
        result.append(dict(entry))
    return result


def get_definition(
    definition_id: str, path: str | Path | None = None
) -> dict[str, Any] | None:
    key = (definition_id or "").strip()
    for entry in _all_entries(load_definitions(path)):
        if str(entry.get("id") or "") == key:
            return dict(entry)
    return None


def definition_for_rule(
    rule_code: str, *, status: str | None = "PUBLISHED", path: str | Path | None = None
) -> dict[str, Any] | None:
    for entry in list_definitions(status=status, rule_code=rule_code, path=path):
        return entry
    return None


def definition_value(definition_id: str, default: Any = None, *, path: str | Path | None = None) -> Any:
    entry = get_definition(definition_id, path=path)
    if entry is None or str(entry.get("status") or "") != "PUBLISHED":
        return default
    return entry.get("value", default)


def definition_value_set(definition_id: str, *, path: str | Path | None = None) -> set[str]:
    """Parse a comma-separated / list-valued definition into an uppercase set."""
    value = definition_value(definition_id, None, path=path)
    if value is None:
        return set()
    if isinstance(value, (list, tuple, set)):
        return {str(item).strip().upper() for item in value if str(item).strip()}
    return {part.strip().upper() for part in str(value).split(",") if part.strip()}


def validate_definitions(path: str | Path | None = None) -> list[str]:
    """Structural checks for the registry file."""
    data = load_definitions(path)
    problems: list[str] = []
    seen_ids: set[str] = set()
    for entry in _all_entries(data):
        definition_id = str(entry.get("id") or "") or "<missing id>"
        for field in REQUIRED_FIELDS:
            value = entry.get(field)
            if value in (None, ""):
                problems.append(f"{definition_id}: missing {field}")
        status = str(entry.get("status") or "")
        if status and status not in DEFINITION_STATUSES:
            problems.append(f"{definition_id}: unknown status {status}")
        if definition_id in seen_ids:
            problems.append(f"{definition_id}: duplicate id")
        seen_ids.add(definition_id)
    return problems


__all__ = [
    "DEFINITIONS_PATH",
    "DEFINITION_STATUSES",
    "definition_for_rule",
    "definition_value",
    "definition_value_set",
    "get_definition",
    "list_definitions",
    "load_definitions",
    "validate_definitions",
]
