"""Declarative action specifications (动作规格) and precondition evaluation.

`ontology/actions.yaml` declares each business action's target class, allowed
actor roles, ordered preconditions and documented effects. Command handlers
assemble a plain facts dictionary from PostgreSQL reads and call
``evaluate_action(action_id, facts)``; the first violated precondition carries
the error type and message that the HTTP/command layer raises.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from .schema import REPO_ROOT, load_ontology

ACTIONS_PATH = REPO_ROOT / "ontology" / "actions.yaml"

ALLOWED_OPS = frozenset(
    {
        "eq",
        "ne",
        "in",
        "not_in",
        "gte",
        "lte",
        "gt",
        "lt",
        "is_true",
        "is_false",
        "is_null",
        "not_null",
        "empty",
        "not_empty",
    }
)
ERROR_TYPES = frozenset({"conflict", "value_error", "permission_denied", "not_found", "stale"})
_VALUE_REQUIRED_OPS = frozenset({"eq", "ne", "in", "not_in", "gte", "lte", "gt", "lt"})
_ACTION_ID_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
_PLACEHOLDER_PATTERN = re.compile(r"\{([A-Za-z_][A-Za-z0-9_.]*)\}")
_MISSING = object()


@lru_cache(maxsize=8)
def _load_cached(path_key: str, mtime_ns: int) -> dict[str, Any]:
    with open(path_key, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def load_actions(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else ACTIONS_PATH
    resolved = target.resolve()
    try:
        mtime_ns = resolved.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    return _load_cached(str(resolved), mtime_ns)


def _normalize_action_id(action_id: Any) -> str:
    return str(action_id or "").strip().upper()


def _action_map(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    actions = data.get("actions")
    if not isinstance(actions, dict):
        return {}
    return {
        str(action_id): (spec if isinstance(spec, dict) else {})
        for action_id, spec in actions.items()
    }


def list_actions(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return every action specification (sorted by action id)."""
    actions = _action_map(load_actions(path))
    result: list[dict[str, Any]] = []
    for action_id in sorted(actions):
        result.append({"id": action_id, **actions[action_id]})
    return result


def get_action(
    action_id: str, path: str | Path | None = None
) -> dict[str, Any] | None:
    key = _normalize_action_id(action_id)
    spec = _action_map(load_actions(path)).get(key)
    if spec is None:
        return None
    return {"id": key, **spec}


def _validate_condition(
    condition: Any,
    label: str,
    problems: list[str],
    *,
    require_message: bool,
) -> None:
    if not isinstance(condition, dict):
        problems.append(f"{label}: condition must be a mapping")
        return
    fact = condition.get("fact")
    if not isinstance(fact, str) or not fact.strip():
        problems.append(f"{label}: missing fact")
    op = condition.get("op")
    if op not in ALLOWED_OPS:
        problems.append(f"{label}: unknown op {op!r}")
    if op in _VALUE_REQUIRED_OPS and "value" not in condition:
        problems.append(f"{label}: op {op} requires value")
    if require_message:
        if not str(condition.get("message") or "").strip():
            problems.append(f"{label}: missing message")
        error_type = condition.get("error_type") or "conflict"
        if error_type not in ERROR_TYPES:
            problems.append(f"{label}: unknown error_type {error_type!r}")
    when = condition.get("when")
    if when is not None:
        if not isinstance(when, list) or not when:
            problems.append(f"{label}: when must be a non-empty list")
        else:
            for index, nested in enumerate(when):
                _validate_condition(
                    nested,
                    f"{label}.when[{index}]",
                    problems,
                    require_message=False,
                )


def validate_actions(
    ontology_path: str | Path | None = None,
    actions_path: str | Path | None = None,
) -> list[str]:
    """Structural and ontology-reference checks for actions.yaml."""
    ontology = load_ontology(ontology_path)
    classes = ontology.get("classes") or {}
    data = load_actions(actions_path)
    actions = data.get("actions")
    problems: list[str] = []
    if not isinstance(actions, dict) or not actions:
        return ["actions: missing actions mapping"]

    for raw_id, spec in actions.items():
        action_id = str(raw_id)
        if not _ACTION_ID_PATTERN.match(action_id):
            problems.append(f"{action_id}: action id must be UPPER_SNAKE_CASE")
        if not isinstance(spec, dict):
            problems.append(f"{action_id}: action spec must be a mapping")
            continue
        if not str(spec.get("description") or "").strip():
            problems.append(f"{action_id}: missing description")
        target_class = spec.get("target_class")
        if target_class not in classes:
            problems.append(f"{action_id}: unknown target_class {target_class!r}")
        roles = spec.get("actor_roles")
        if (
            not isinstance(roles, list)
            or not roles
            or any(not isinstance(role, str) or not role.strip() for role in roles)
        ):
            problems.append(f"{action_id}: actor_roles must be a non-empty list of roles")
        effects = spec.get("effects", [])
        if not isinstance(effects, list) or any(
            not isinstance(effect, str) or not effect.strip() for effect in effects
        ):
            problems.append(f"{action_id}: effects must be a list of strings")
        preconditions = spec.get("preconditions", [])
        if not isinstance(preconditions, list):
            problems.append(f"{action_id}: preconditions must be a list")
            continue
        seen_ids: set[str] = set()
        for index, precondition in enumerate(preconditions):
            label = f"{action_id}.preconditions[{index}]"
            _validate_condition(precondition, label, problems, require_message=True)
            if not isinstance(precondition, dict):
                continue
            pre_id = str(precondition.get("id") or "").strip()
            if not pre_id:
                problems.append(f"{label}: missing id")
            elif pre_id in seen_ids:
                problems.append(f"{label}: duplicate id {pre_id}")
            else:
                seen_ids.add(pre_id)
    return problems


def _resolve_fact(fact_path: str, facts: dict[str, Any]) -> Any:
    current: Any = facts
    for part in str(fact_path or "").split("."):
        if not part:
            return _MISSING
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return _MISSING
    return current


def _compare(actual: Any, op: str, expected: Any) -> bool:
    if actual is _MISSING:
        return False
    try:
        if op == "eq":
            return actual == expected
        if op == "ne":
            return actual != expected
        if op == "in":
            return actual in (expected or [])
        if op == "not_in":
            return actual not in (expected or [])
        if op == "gte":
            return actual is not None and actual >= expected
        if op == "lte":
            return actual is not None and actual <= expected
        if op == "gt":
            return actual is not None and actual > expected
        if op == "lt":
            return actual is not None and actual < expected
        if op == "is_true":
            return bool(actual)
        if op == "is_false":
            return not bool(actual)
        if op == "is_null":
            return actual is None
        if op == "not_null":
            return actual is not None
        if op == "empty":
            return len(actual) == 0
        if op == "not_empty":
            return len(actual) > 0
    except TypeError:
        return False
    return False


def _render_message(template: str, facts: dict[str, Any]) -> str:
    def _replace(match: re.Match[str]) -> str:
        value = _resolve_fact(match.group(1), facts)
        if value is _MISSING:
            return match.group(0)
        if isinstance(value, list):
            return ", ".join(str(item) for item in value)
        return str(value)

    return _PLACEHOLDER_PATTERN.sub(_replace, str(template))


def evaluate_action(
    action_id: str,
    facts: dict[str, Any],
    *,
    actions_path: str | Path | None = None,
) -> dict[str, Any]:
    """Evaluate actor role and ordered preconditions for one action."""
    key = _normalize_action_id(action_id)
    spec = get_action(key, path=actions_path)
    if spec is None:
        return {
            "action": key,
            "ok": False,
            "violations": [
                {
                    "action": key,
                    "id": "unknown_action",
                    "description": "动作未在本体中声明",
                    "error_type": "conflict",
                    "message": f"unknown ontology action: {action_id}",
                }
            ],
            "spec": None,
        }

    violations: list[dict[str, Any]] = []
    actor = facts.get("actor") if isinstance(facts.get("actor"), dict) else {}
    role = actor.get("role")
    allowed_roles = spec.get("actor_roles") or []
    if allowed_roles and role not in allowed_roles:
        violations.append(
            {
                "action": key,
                "id": "actor_role",
                "description": "执行角色必须属于 " + "、".join(str(r) for r in allowed_roles),
                "fact": "actor.role",
                "op": "in",
                "expected": allowed_roles,
                "actual": role,
                "error_type": "permission_denied",
                "message": spec.get("permission_message")
                or "current role is not allowed to execute this command",
            }
        )

    for precondition in spec.get("preconditions") or []:
        when = precondition.get("when") or []
        if when and not all(
            _compare(
                _resolve_fact(str(condition.get("fact") or ""), facts),
                str(condition.get("op") or ""),
                condition.get("value"),
            )
            for condition in when
        ):
            continue
        actual = _resolve_fact(str(precondition.get("fact") or ""), facts)
        if _compare(actual, str(precondition.get("op") or ""), precondition.get("value")):
            continue
        violation: dict[str, Any] = {
            "action": key,
            "id": precondition.get("id"),
            "description": precondition.get("description") or "",
            "fact": precondition.get("fact"),
            "op": precondition.get("op"),
            "expected": precondition.get("value"),
            "error_type": precondition.get("error_type") or "conflict",
            "message": _render_message(
                precondition.get("message")
                or precondition.get("description")
                or str(precondition.get("id") or "precondition"),
                facts,
            ),
        }
        if actual is not _MISSING:
            violation["actual"] = actual
        if precondition.get("http_status") is not None:
            violation["http_status"] = precondition.get("http_status")
        if precondition.get("error_code"):
            violation["error_code"] = precondition.get("error_code")
        if precondition.get("suggestion"):
            violation["suggestion"] = precondition.get("suggestion")
        if precondition.get("details_fact"):
            details = _resolve_fact(str(precondition["details_fact"]), facts)
            if details is not _MISSING:
                violation["details"] = details
        violations.append(violation)

    return {"action": key, "ok": not violations, "violations": violations, "spec": spec}


__all__ = [
    "ACTIONS_PATH",
    "ALLOWED_OPS",
    "ERROR_TYPES",
    "evaluate_action",
    "get_action",
    "list_actions",
    "load_actions",
    "validate_actions",
]
