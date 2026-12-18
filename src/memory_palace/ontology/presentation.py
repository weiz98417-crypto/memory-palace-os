"""Business presentation labels for ontology Q&A answers.

Internal ontology codes (enums, rule codes, tool names, roles, field names)
are for validation and machine rules. This module maps them to concise
business-facing Chinese labels so answers read like operational updates
instead of raw ontology dumps. Grounding/data still carry the canonical codes.
"""

from __future__ import annotations

import time
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from .schema import REPO_ROOT, load_ontology

LABELS_PATH = REPO_ROOT / "ontology" / "labels.yaml"


@lru_cache(maxsize=8)
def _load_cached(path_key: str, mtime_ns: int) -> dict[str, Any]:
    with open(path_key, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def load_labels(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else LABELS_PATH
    resolved = target.resolve()
    try:
        mtime_ns = resolved.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    return _load_cached(str(resolved), mtime_ns)


def _enum_maps() -> dict[str, dict[str, str]]:
    ontology = load_ontology()
    labels = load_labels()
    overrides = labels.get("enum_overrides") or {}
    result: dict[str, dict[str, str]] = {}
    for enum_name, spec in (ontology.get("enums") or {}).items():
        values = (spec or {}).get("permissible_values") or {}
        mapping = {str(value): str(label or value) for value, label in values.items()}
        for value, label in (overrides.get(enum_name) or {}).items():
            mapping[str(value)] = str(label)
        result[enum_name] = mapping
    return result


def enum_label(enum_name: str, value: Any, default: str | None = None) -> str:
    text = str(value)
    label = (_enum_maps().get(enum_name) or {}).get(text)
    if label:
        return label
    return default if default is not None else text


def priority_label(value: Any) -> str:
    if value in (None, ""):
        return ""
    text = str(value)
    label = enum_label("Severity", text, default="")
    if not label:
        return "未知优先级"
    return label if label.endswith("优先级") else f"{label}优先级"


def lifecycle_label(value: Any) -> str:
    return enum_label("IncidentLifecycle", value)


def alert_status_label(value: Any) -> str:
    return enum_label("AlertStatus", value)


def task_status_label(value: Any) -> str:
    return enum_label("TaskStatus", value)


def approval_status_label(value: Any) -> str:
    return enum_label("ApprovalStatus", value)


def execution_status_label(value: Any) -> str:
    return enum_label("ExecutionStatus", value)


def gap_status_label(value: Any) -> str:
    return enum_label("GapStatus", value)


def evidence_status_label(value: Any) -> str:
    return enum_label("EvidenceStatus", value)


def decision_label(value: Any) -> str:
    return enum_label("DecisionType", value)


def _section(name: str) -> dict[str, Any]:
    value = load_labels().get(name)
    return value if isinstance(value, dict) else {}


def role_label(value: Any) -> str:
    return str(_section("roles").get(str(value), str(value)))


def rule_label(value: Any) -> str:
    mapping = _section("rules")
    return str(mapping.get(str(value), "异常事件"))


def tool_label(value: Any) -> str:
    mapping = _section("tools")
    return str(mapping.get(str(value), "高风险审批"))


def zone_label(value: Any) -> str:
    mapping = _section("zones")
    return str(mapping.get(str(value), str(value)))


def field_label(value: Any) -> str:
    mapping = _section("fields")
    return str(mapping.get(str(value), str(value)))


def activity_label(value: Any) -> str:
    mapping = _section("activities")
    return str(mapping.get(str(value), "有新的处理记录"))


def format_timestamp(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number <= 0:
        return "时间未知"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(number))


def format_field_value(
    field: str, value: Any, range_name: str | None = None
) -> str:
    """Render one fact field value in business language."""
    if value in (None, ""):
        return ""
    if field in {"priority", "severity"}:
        return enum_label("Severity", value)
    if field == "lifecycle":
        return lifecycle_label(value)
    if field == "rule_code":
        return rule_label(value)
    if field == "tool_name":
        return tool_label(value)
    if range_name:
        label = enum_label(range_name, value, default="")
        if label:
            return label
    if field.endswith("_at"):
        return format_timestamp(value)
    return str(value)


__all__ = [
    "LABELS_PATH",
    "activity_label",
    "alert_status_label",
    "approval_status_label",
    "decision_label",
    "enum_label",
    "evidence_status_label",
    "execution_status_label",
    "field_label",
    "format_field_value",
    "format_timestamp",
    "gap_status_label",
    "lifecycle_label",
    "load_labels",
    "priority_label",
    "role_label",
    "rule_label",
    "task_status_label",
    "tool_label",
    "zone_label",
]
