"""Unit tests for ontology-constrained query IR validation and SQL compilation."""

from __future__ import annotations

import pytest

from src.memory_palace.ontology.query_compiler import compile_query
from src.memory_palace.ontology.query_ir import (
    QueryValidationError,
    build_query_catalog,
    validate_query_ir,
)


def test_catalog_contains_mapped_entities_only() -> None:
    catalog = build_query_catalog()
    assert {"Incident", "SituationAlert", "Task", "Approval", "SOP", "User"} <= set(catalog)
    assert "Definition" not in catalog  # YAML registry, not a fact table
    assert "Zone" not in catalog  # static config, not a fact table
    incident = catalog["Incident"]
    assert incident["table"] == "scenic_incidents"
    assert incident["fields"]["lifecycle"] == "lifecycle"
    assert incident["fields"]["incident_id"] == "incident_id"
    assert "CLOSED" in catalog["Incident"]["enum_values"]["lifecycle"]
    assert "P1" in catalog["Incident"]["enum_values"]["priority"]


def test_validate_normalizes_aliases_case_and_types() -> None:
    normalized = validate_query_ir(
        {
            "class": "incident",
            "filters": [
                {"field": "lifecycle", "op": "!=", "value": "closed"},
                {"field": "priority", "op": "in", "value": ["p0", "P1"]},
                {"field": "updated_at", "op": ">=", "value": "100"},
            ],
            "aggregate": "COUNT",
            "limit": 100,
        }
    )
    assert normalized["class"] == "Incident"
    assert normalized["aggregate"] == "count"
    assert normalized["filters"][0] == {
        "field": "lifecycle",
        "op": "ne",
        "value": "CLOSED",
    }
    assert normalized["filters"][1]["value"] == ["P0", "P1"]
    assert normalized["filters"][2]["value"] == 100
    assert normalized["limit"] == 50  # clamped to MAX_LIMIT


@pytest.mark.parametrize(
    "raw, expected",
    [
        ({"class": "Definition"}, "not queryable"),
        ({"class": "NoSuchClass"}, "not queryable"),
        (
            {"class": "Incident", "filters": [{"field": "secret", "op": "eq", "value": "x"}]},
            "not queryable",
        ),
        (
            {
                "class": "Incident",
                "filters": [{"field": "lifecycle", "op": "eq", "value": "BOGUS"}],
            },
            "permissible",
        ),
        (
            {
                "class": "Incident",
                "filters": [{"field": "title", "op": "gt", "value": "x"}],
            },
            "not allowed",
        ),
        (
            {
                "class": "Task",
                "filters": [{"field": "status", "op": "in", "value": []}],
            },
            "non-empty list",
        ),
        (
            {"class": "Incident", "aggregate": "sum"},
            "unsupported aggregate",
        ),
        (
            {
                "class": "Incident",
                "aggregate": "count",
                "order_by": {"field": "updated_at", "direction": "desc"},
            },
            "order_by",
        ),
        (
            {"class": "Incident", "time_window": {"field": "title", "last_hours": 24}},
            "numeric timestamp",
        ),
    ],
)
def test_validate_rejects_invalid_ir(raw, expected) -> None:
    with pytest.raises(QueryValidationError) as exc_info:
        validate_query_ir(raw)
    assert any(expected in problem for problem in exc_info.value.problems)


def test_compile_query_is_parameterized_and_tenant_scoped() -> None:
    hostile = "x' OR 1=1; DROP TABLE scenic_incidents; --"
    compiled = compile_query(
        {
            "class": "Incident",
            "filters": [
                {"field": "title", "op": "contains", "value": hostile},
                {"field": "lifecycle", "op": "ne", "value": "CLOSED"},
                {"field": "priority", "op": "in", "value": ["P0", "P1"]},
            ],
            "aggregate": "list",
            "fields": ["incident_id", "title", "priority"],
            "order_by": {"field": "updated_at", "direction": "desc"},
            "limit": 99,
        },
        venue_id="venue-hq",
    )
    sql = compiled["sql"]
    assert "DROP TABLE" not in sql
    assert hostile not in sql
    assert "SELECT incident_id AS incident_id, title AS title, priority AS priority" in sql
    assert "FROM scenic_incidents" in sql
    assert "venue_id = ?" in sql
    assert sql.endswith("LIMIT 50")
    assert compiled["params"][0] == "venue-hq"
    assert compiled["params"][1] == "%" + hostile.replace("_", "\\_") + "%"


def test_compile_query_time_window_and_contains_escaping() -> None:
    compiled = compile_query(
        {
            "class": "Task",
            "filters": [{"field": "description", "op": "contains", "value": "50%_off"}],
            "time_window": {"field": "created_at", "last_hours": 24},
            "aggregate": "list",
            "fields": ["task_id", "description"],
        },
        venue_id="venue-hq",
        now=2_000_000.0,
    )
    assert "LIKE ? ESCAPE '\\'" in compiled["sql"]
    assert "created_at >= ?" in compiled["sql"]
    assert compiled["params"] == (
        "venue-hq",
        "%50\\%\\_off%",
        2_000_000.0 - 24 * 3600,
    )


def test_compile_query_handles_venues_tenant_column() -> None:
    compiled = compile_query(
        {"class": "Venue", "aggregate": "count"},
        venue_id="venue-hq",
    )
    assert "FROM venues WHERE id = ?" in compiled["sql"]
    assert compiled["params"] == ("venue-hq",)
