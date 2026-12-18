"""Integration test: mapping.yaml reconciles against the live database schema."""

from __future__ import annotations

import copy

import pytest
import yaml

from src.memory_palace.ontology.mapping import (
    load_mapping,
    validate_mapping_against_database,
)
from tests.integration.test_ontology_export import _init_db


@pytest.mark.asyncio
async def test_mapping_columns_exist_in_database(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-mapping.db")
    try:
        assert await validate_mapping_against_database(database) == []
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_mapping_detects_missing_table_and_column(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-mapping-bad.db")
    try:
        data = copy.deepcopy(load_mapping())
        data["objects"]["Incident"]["fields"]["lifecycle"] = "no_such_column"
        data["objects"]["Task"]["source"] = "missing_table"
        mapping_path = tmp_path / "mapping.yaml"
        mapping_path.write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )

        problems = await validate_mapping_against_database(
            database, mapping_path=mapping_path
        )
        assert any(
            "Incident.lifecycle: column scenic_incidents.no_such_column" in item
            for item in problems
        )
        assert any(
            "Task: source table missing_table does not exist" in item
            for item in problems
        )
    finally:
        await database.close()
