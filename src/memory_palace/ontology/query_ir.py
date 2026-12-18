"""Ontology-constrained query IR: catalog, validation and rendering helpers.

The IR is a small, single-entity structured query over business facts. It is
validated strictly against ``ontology/scenic.yaml`` (classes / attribute ranges
/ enums) and ``ontology/mapping.yaml`` (queryable classes and column mapping).
No raw SQL is ever accepted from a model: only this IR crosses the boundary.
"""

from __future__ import annotations

import re
from typing import Any

from .mapping import load_mapping
from .schema import load_ontology

_SIMPLE_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")
MAX_FILTERS = 10
MAX_LIMIT = 50
DEFAULT_LIMIT = 10
MAX_STRING_VALUE = 200
MAX_IN_VALUES = 50

_OP_ALIASES = {
    "=": "eq",
    "==": "eq",
    "equals": "eq",
    "eq": "eq",
    "!=": "ne",
    "<>": "ne",
    "ne": "ne",
    "not_equals": "ne",
    ">": "gt",
    "gt": "gt",
    ">=": "gte",
    "gte": "gte",
    "<": "lt",
    "lt": "lt",
    "<=": "lte",
    "lte": "lte",
    "in": "in",
    "not_in": "not_in",
    "contains": "contains",
    "like": "contains",
}
OP_LABELS = {
    "eq": "=",
    "ne": "!=",
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "in": "in",
    "not_in": "not in",
    "contains": "包含",
}

_STRING_OPS = frozenset({"eq", "ne", "in", "not_in", "contains"})
_NUMERIC_OPS = frozenset({"eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte"})
_BOOL_OPS = frozenset({"eq", "ne"})
_NUMERIC_RANGES = frozenset({"integer", "decimal"})
_TIME_RANGES = frozenset({"integer", "decimal"})


class QueryValidationError(ValueError):
    """Raised when a query IR fails ontology/mapping validation."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("; ".join(problems))


def build_query_catalog() -> dict[str, dict[str, Any]]:
    """Build the queryable entity catalog from ontology + mapping declarations."""
    ontology = load_ontology()
    mapping = load_mapping()
    classes = ontology.get("classes") or {}
    enums = ontology.get("enums") or {}
    objects = mapping.get("objects") or {}
    catalog: dict[str, dict[str, Any]] = {}

    for class_name, entry in objects.items():
        if class_name not in classes or not isinstance(entry, dict):
            continue
        source = str(entry.get("source") or "")
        table = re.split(r"[（(]", source)[0].strip()
        if not _SIMPLE_IDENTIFIER.match(table):
            continue
        class_spec = classes.get(class_name) or {}
        attributes = class_spec.get("attributes") or {}
        fields = entry.get("fields")
        if not isinstance(fields, dict):
            continue
        columns: dict[str, str] = {}
        for attr, column in fields.items():
            if attr not in attributes:
                continue
            column_name = str(column)
            if _SIMPLE_IDENTIFIER.match(column_name):
                columns[attr] = column_name
        pk = str(entry.get("pk") or "").strip()
        key_attr = next(
            (
                attr
                for attr, spec in attributes.items()
                if (spec or {}).get("key")
            ),
            None,
        )
        if (
            key_attr
            and key_attr not in columns
            and _SIMPLE_IDENTIFIER.match(pk)
        ):
            columns[key_attr] = pk
        if not columns:
            continue
        ranges = {
            attr: str((attributes.get(attr) or {}).get("range") or "string")
            for attr in columns
        }
        enum_values: dict[str, list[str]] = {}
        for attr, range_name in ranges.items():
            if range_name in enums:
                enum_values[attr] = list(
                    ((enums.get(range_name) or {}).get("permissible_values") or {}).keys()
                )
        description = str(class_spec.get("description") or "")
        label = description.split("。")[0].strip() if description else class_name
        catalog[class_name] = {
            "class": class_name,
            "label": label or class_name,
            "description": description,
            "table": table,
            "key_attr": key_attr,
            "pk": pk if _SIMPLE_IDENTIFIER.match(pk) else None,
            "fields": columns,
            "ranges": ranges,
            "enum_values": enum_values,
        }
    return catalog


def _ops_for(range_name: str, attr: str, info: dict[str, Any]) -> frozenset[str]:
    if attr in info.get("enum_values", {}):
        return _STRING_OPS
    if range_name in _NUMERIC_RANGES:
        return _NUMERIC_OPS
    if range_name == "boolean":
        return _BOOL_OPS
    return _STRING_OPS


def _normalize_op(op: Any) -> str | None:
    return _OP_ALIASES.get(str(op or "").strip().lower())


def _coerce_scalar(
    value: Any,
    *,
    attr: str,
    range_name: str,
    enum_values: dict[str, list[str]],
    label: str,
    problems: list[str],
) -> Any:
    if attr in enum_values:
        allowed = enum_values[attr]
        if not isinstance(value, str):
            problems.append(f"{label}: enum value for {attr} must be a string")
            return value
        canonical = next((item for item in allowed if item == value), None)
        if canonical is None:
            canonical = next(
                (item for item in allowed if item.lower() == value.strip().lower()),
                None,
            )
        if canonical is None:
            problems.append(
                f"{label}: value {value!r} is not a permissible {attr} value"
            )
            return value
        return canonical
    if range_name == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
            return value.strip().lower() == "true"
        problems.append(f"{label}: value for boolean field {attr} must be true/false")
        return value
    if range_name == "integer":
        if isinstance(value, bool):
            problems.append(f"{label}: value for integer field {attr} must be numeric")
            return value
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
            return int(value.strip())
        problems.append(f"{label}: value for integer field {attr} must be an integer")
        return value
    if range_name == "decimal":
        if isinstance(value, bool):
            problems.append(f"{label}: value for numeric field {attr} must be numeric")
            return value
        if isinstance(value, (int, float)):
            number = float(value)
            if number != number or number in (float("inf"), float("-inf")):
                problems.append(f"{label}: value for numeric field {attr} must be finite")
                return value
            return int(value) if isinstance(value, int) else number
        if isinstance(value, str):
            try:
                number = float(value.strip())
            except ValueError:
                problems.append(f"{label}: value for numeric field {attr} must be numeric")
                return value
            if number != number or number in (float("inf"), float("-inf")):
                problems.append(f"{label}: value for numeric field {attr} must be finite")
                return value
            return number
        problems.append(f"{label}: value for numeric field {attr} must be numeric")
        return value
    if not isinstance(value, str):
        problems.append(f"{label}: value for text field {attr} must be a string")
        return value
    if len(value) > MAX_STRING_VALUE:
        problems.append(
            f"{label}: value for {attr} exceeds {MAX_STRING_VALUE} characters"
        )
    return value


def _validate_filter(
    item: Any,
    index: int,
    info: dict[str, Any],
    class_name: str,
    problems: list[str],
) -> dict[str, Any] | None:
    label = f"filters[{index}]"
    if not isinstance(item, dict):
        problems.append(f"{label}: filter must be an object")
        return None
    raw_field = str(item.get("field") or "").strip()
    field = raw_field if raw_field in info["fields"] else None
    if field is None:
        field = next(
            (name for name in info["fields"] if name.lower() == raw_field.lower()),
            None,
        )
    if field is None:
        problems.append(
            f"{label}: field {raw_field!r} is not queryable on {class_name} "
            f"(allowed: {', '.join(sorted(info['fields']))})"
        )
        return None
    op = _normalize_op(item.get("op"))
    range_name = info["ranges"][field]
    allowed_ops = _ops_for(range_name, field, info)
    if op is None or op not in allowed_ops:
        problems.append(
            f"{label}: op {item.get('op')!r} is not allowed for {field} "
            f"(allowed: {', '.join(sorted(allowed_ops))})"
        )
        return None
    value = item.get("value")
    if op in {"in", "not_in"}:
        if not isinstance(value, list) or not value:
            problems.append(f"{label}: op {op} requires a non-empty list value")
            return None
        if len(value) > MAX_IN_VALUES:
            problems.append(f"{label}: at most {MAX_IN_VALUES} values allowed")
            return None
        coerced = [
            _coerce_scalar(
                element,
                attr=field,
                range_name=range_name,
                enum_values=info["enum_values"],
                label=f"{label}[{position}]",
                problems=problems,
            )
            for position, element in enumerate(value)
        ]
        return {"field": field, "op": op, "value": coerced}
    coerced = _coerce_scalar(
        value,
        attr=field,
        range_name=range_name,
        enum_values=info["enum_values"],
        label=label,
        problems=problems,
    )
    return {"field": field, "op": op, "value": coerced}


def validate_query_ir(
    raw: Any,
    catalog: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate and normalize a query IR dict against the ontology catalog."""
    catalog = catalog if catalog is not None else build_query_catalog()
    if not isinstance(raw, dict):
        raise QueryValidationError(["query IR must be a JSON object"])
    if isinstance(raw.get("query"), dict) and "class" not in raw:
        raw = raw["query"]

    problems: list[str] = []
    class_name = str(raw.get("class") or "").strip()
    resolved_class = class_name if class_name in catalog else None
    if resolved_class is None and class_name:
        resolved_class = next(
            (name for name in catalog if name.lower() == class_name.lower()), None
        )
    if resolved_class is None:
        raise QueryValidationError(
            [
                f"class {class_name!r} is not queryable "
                f"(queryable: {', '.join(sorted(catalog))})"
            ]
        )
    info = catalog[resolved_class]

    aggregate = str(raw.get("aggregate") or "list").strip().lower()
    if aggregate not in {"list", "count"}:
        problems.append(f"unsupported aggregate {aggregate!r} (expected list or count)")

    filters_raw = raw.get("filters") or []
    if not isinstance(filters_raw, list):
        problems.append("filters must be a list")
        filters_raw = []
    if len(filters_raw) > MAX_FILTERS:
        problems.append(f"at most {MAX_FILTERS} filters allowed")
        filters_raw = filters_raw[:MAX_FILTERS]
    filters = [
        normalized
        for index, item in enumerate(filters_raw)
        if (
            normalized := _validate_filter(
                item, index, info, resolved_class, problems
            )
        )
        is not None
    ]

    time_window = raw.get("time_window")
    normalized_time_window: dict[str, Any] | None = None
    if time_window is not None:
        if not isinstance(time_window, dict):
            problems.append("time_window must be an object")
        else:
            field = str(time_window.get("field") or "").strip()
            if field not in info["fields"]:
                problems.append(f"time_window.field {field!r} is not queryable on {resolved_class}")
            elif info["ranges"][field] not in _TIME_RANGES:
                problems.append(f"time_window.field {field!r} must be a numeric timestamp field")
            hours = time_window.get("last_hours")
            if isinstance(hours, bool) or not isinstance(hours, (int, float)):
                problems.append("time_window.last_hours must be a positive number")
            elif not (0 < float(hours) <= 24 * 365):
                problems.append("time_window.last_hours must be between 0 and 8760")
            elif field in info["fields"]:
                normalized_time_window = {
                    "field": field,
                    "last_hours": float(hours),
                }

    selected_fields: list[str] | None = None
    fields_raw = raw.get("fields")
    if fields_raw is not None:
        if not isinstance(fields_raw, list) or not fields_raw:
            problems.append("fields must be a non-empty list of field names")
        else:
            selected_fields = []
            for position, raw_field in enumerate(fields_raw):
                field = str(raw_field or "").strip()
                if field not in info["fields"]:
                    field = next(
                        (
                            name
                            for name in info["fields"]
                            if name.lower() == field.lower()
                        ),
                        field,
                    )
                if field not in info["fields"]:
                    problems.append(
                        f"fields[{position}]: field {raw_field!r} is not queryable on {resolved_class}"
                    )
                    continue
                if field not in selected_fields:
                    selected_fields.append(field)

    normalized_order: dict[str, str] | None = None
    order_raw = raw.get("order_by")
    if order_raw is not None:
        if aggregate == "count":
            problems.append("order_by is not supported with aggregate=count")
        elif isinstance(order_raw, str):
            normalized_order = {"field": order_raw, "direction": "desc"}
        elif isinstance(order_raw, dict):
            normalized_order = {
                "field": str(order_raw.get("field") or "").strip(),
                "direction": str(order_raw.get("direction") or "desc").strip().lower(),
            }
        else:
            problems.append("order_by must be an object or field name")
        if normalized_order is not None:
            raw_order_field = normalized_order["field"]
            order_field = raw_order_field if raw_order_field in info["fields"] else next(
                (
                    name
                    for name in info["fields"]
                    if name.lower() == raw_order_field.lower()
                ),
                None,
            )
            if order_field is None:
                problems.append(
                    f"order_by.field {raw_order_field!r} is not queryable on {resolved_class}"
                )
            if normalized_order["direction"] not in {"asc", "desc"}:
                problems.append("order_by.direction must be asc or desc")
            if order_field is not None and normalized_order["direction"] in {"asc", "desc"}:
                normalized_order = {"field": order_field, "direction": normalized_order["direction"]}
            else:
                normalized_order = None

    limit_raw = raw.get("limit", DEFAULT_LIMIT)
    if isinstance(limit_raw, bool) or not isinstance(limit_raw, (int, float)):
        problems.append("limit must be an integer")
        limit = DEFAULT_LIMIT
    else:
        if isinstance(limit_raw, float) and not limit_raw.is_integer():
            problems.append("limit must be an integer")
            limit = DEFAULT_LIMIT
        else:
            limit = int(limit_raw)
            if limit < 1:
                problems.append("limit must be at least 1")
                limit = DEFAULT_LIMIT
            elif limit > MAX_LIMIT:
                limit = MAX_LIMIT

    if problems:
        raise QueryValidationError(problems)
    return {
        "class": resolved_class,
        "filters": filters,
        "aggregate": aggregate,
        "fields": selected_fields,
        "order_by": normalized_order,
        "limit": limit,
        "time_window": normalized_time_window,
    }


def describe_filters(ir: dict[str, Any]) -> str:
    """Return a human-readable Chinese summary of the IR's filter predicates."""
    parts: list[str] = []
    for item in ir.get("filters") or []:
        op = OP_LABELS.get(str(item.get("op")), str(item.get("op")))
        value = item.get("value")
        if isinstance(value, list):
            value_text = "[" + ", ".join(str(element) for element in value) + "]"
        elif item.get("op") == "contains":
            value_text = f"*{value}*"
        else:
            value_text = str(value)
        parts.append(f"{item.get('field')} {op} {value_text}")
    time_window = ir.get("time_window")
    if isinstance(time_window, dict):
        hours = time_window.get("last_hours")
        hours_text = int(hours) if float(hours).is_integer() else hours
        parts.append(f"{time_window.get('field')} 最近 {hours_text} 小时")
    return "、".join(parts)


def catalog_prompt_lines(catalog: dict[str, dict[str, Any]]) -> list[str]:
    """Compact, deterministic catalog description for the LLM prompt."""
    lines: list[str] = []
    for class_name in sorted(catalog):
        info = catalog[class_name]
        field_parts: list[str] = []
        ordered_fields = list(info["fields"].keys())
        if info.get("key_attr") in ordered_fields:
            ordered_fields.remove(info["key_attr"])
            ordered_fields.insert(0, info["key_attr"])
        for attr in ordered_fields:
            range_name = info["ranges"][attr]
            if attr in info["enum_values"]:
                values = "|".join(info["enum_values"][attr])
                field_parts.append(f"{attr}(enum:{values})")
            elif attr == info.get("key_attr"):
                field_parts.append(f"{attr}({range_name},key)")
            else:
                field_parts.append(f"{attr}({range_name})")
        lines.append(
            f"- {class_name}（{info['label']}）: " + ", ".join(field_parts)
        )
    return lines


__all__ = [
    "DEFAULT_LIMIT",
    "MAX_FILTERS",
    "MAX_LIMIT",
    "OP_LABELS",
    "QueryValidationError",
    "build_query_catalog",
    "catalog_prompt_lines",
    "describe_filters",
    "validate_query_ir",
]
