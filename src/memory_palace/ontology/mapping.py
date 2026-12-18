"""Executable reconciliation of ``ontology/mapping.yaml``.

The mapping file declares how ontology classes map to PostgreSQL/SQLite tables
and columns. This module turns that declaration into checks:

- every ontology class has a mapping entry (and no unknown entries exist)
- every mapped field key is a declared class attribute
- every mapped relation is a declared ontology slot and known target class
- every simple table/column reference exists in the live database schema

Unit tests run the static checks; integration tests run the database checks
against an initialized schema.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from .schema import REPO_ROOT, load_ontology

MAPPING_PATH = REPO_ROOT / "ontology" / "mapping.yaml"
_SIMPLE_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")
_TABLE_COLUMN = re.compile(r"^([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)$")
_ARROW_TARGET = re.compile(r"(?:→|->)\s*([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)")


@lru_cache(maxsize=8)
def _load_cached(path_key: str, mtime_ns: int) -> dict[str, Any]:
    with open(path_key, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def load_mapping(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else MAPPING_PATH
    resolved = target.resolve()
    try:
        mtime_ns = resolved.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    return _load_cached(str(resolved), mtime_ns)


def _iter_relations(entry: dict[str, Any]) -> list[tuple[str, str]]:
    relations = entry.get("relations")
    items: list[tuple[str, str]] = []
    if isinstance(relations, dict):
        items.extend(relations.items())
    elif isinstance(relations, list):
        for item in relations:
            if isinstance(item, dict):
                items.extend(item.items())
    return [(str(name), str(description)) for name, description in items]


def validate_mapping(
    ontology_path: str | Path | None = None,
    mapping_path: str | Path | None = None,
) -> list[str]:
    """Static checks: mapping structure agrees with the ontology schema."""
    ontology = load_ontology(ontology_path)
    classes = ontology.get("classes") or {}
    slots = ontology.get("slots") or {}
    data = load_mapping(mapping_path)
    objects = data.get("objects")
    problems: list[str] = []
    if not isinstance(objects, dict) or not objects:
        return ["mapping: missing objects mapping"]

    for class_name in sorted(set(classes) - set(objects)):
        problems.append(f"{class_name}: missing mapping entry")
    for object_name in sorted(set(objects) - set(classes)):
        problems.append(f"{object_name}: mapping entry has no matching ontology class")

    for class_name in sorted(set(classes) & set(objects)):
        entry = objects.get(class_name)
        if not isinstance(entry, dict):
            problems.append(f"{class_name}: mapping entry must be a mapping")
            continue
        source = entry.get("source")
        if not isinstance(source, str) or not source.strip():
            problems.append(f"{class_name}: missing source")
        pk = entry.get("pk")
        if not isinstance(pk, str) or not pk.strip():
            problems.append(f"{class_name}: missing pk")
        fields = entry.get("fields")
        if not isinstance(fields, dict) or not fields:
            problems.append(
                f"{class_name}: fields must be a non-empty attribute→column mapping"
            )
        else:
            attributes = set(
                ((classes.get(class_name) or {}).get("attributes") or {}).keys()
            )
            for attr, column in fields.items():
                if attr not in attributes:
                    problems.append(
                        f"{class_name}.{attr}: mapped field is not an attribute of the class"
                    )
                if not isinstance(column, str) or not column.strip():
                    problems.append(f"{class_name}.{attr}: mapped column must be a string")

        for relation_name, description in _iter_relations(entry):
            if relation_name not in slots:
                problems.append(
                    f"{class_name}.{relation_name}: relation is not a defined ontology slot"
                )
            for match in _ARROW_TARGET.finditer(description):
                target = match.group(1).split(".")[0]
                if target[:1].isupper() and target not in classes:
                    problems.append(
                        f"{class_name}.{relation_name}: unknown target class {target}"
                    )
    return problems


async def _table_columns(database: Any) -> dict[str, set[str]]:
    """Introspect table → column names for SQLite or PostgreSQL."""
    try:
        rows = await database.fetch_all(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    except Exception:
        rows = await database.fetch_all(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'public'"
        )
        tables: dict[str, set[str]] = {}
        for row in rows or []:
            item = dict(row)
            table_name = str(item.get("table_name") or "")
            column_name = str(item.get("column_name") or "")
            if table_name and column_name:
                tables.setdefault(table_name, set()).add(column_name)
        return tables

    tables = {}
    for row in rows or []:
        item = dict(row)
        table_name = str(item.get("name") or "")
        if not table_name:
            continue
        info = await database.fetch_all(f'PRAGMA table_info("{table_name}")')
        tables[table_name] = {
            str(dict(column).get("name")) for column in info or [] if column
        }
    return tables


async def validate_mapping_against_database(
    database: Any,
    ontology_path: str | Path | None = None,
    mapping_path: str | Path | None = None,
) -> list[str]:
    """Static checks plus live schema reconciliation against the database."""
    problems = validate_mapping(ontology_path, mapping_path)
    tables = await _table_columns(database)
    data = load_mapping(mapping_path)
    objects = data.get("objects") or {}

    for class_name, entry in objects.items():
        if not isinstance(entry, dict):
            continue
        source = str(entry.get("source") or "").strip()
        table_token = re.split(r"[（(]", source)[0].strip()
        if not _SIMPLE_IDENTIFIER.match(table_token):
            continue  # non-table source (static config / YAML registry)
        if table_token not in tables:
            problems.append(
                f"{class_name}: source table {table_token} does not exist in database"
            )
            continue
        columns = tables[table_token]
        fields = entry.get("fields")
        if isinstance(fields, dict):
            for attr, column in fields.items():
                column_name = str(column)
                if (
                    _SIMPLE_IDENTIFIER.match(column_name)
                    and column_name not in columns
                ):
                    problems.append(
                        f"{class_name}.{attr}: column {table_token}.{column_name} "
                        "does not exist in database"
                    )
        for relation_name, description in _iter_relations(entry):
            left = re.split(r"→|->", description)[0].strip()
            if _SIMPLE_IDENTIFIER.match(left):
                if left not in columns:
                    problems.append(
                        f"{class_name}.{relation_name}: column {table_token}.{left} "
                        "does not exist in database"
                    )
                continue
            match = _TABLE_COLUMN.match(left)
            if match:
                ref_table, ref_column = match.groups()
                if ref_table not in tables:
                    problems.append(
                        f"{class_name}.{relation_name}: referenced table {ref_table} "
                        "does not exist in database"
                    )
                elif ref_column not in tables[ref_table]:
                    problems.append(
                        f"{class_name}.{relation_name}: referenced column "
                        f"{ref_table}.{ref_column} does not exist in database"
                    )
    return problems


__all__ = [
    "MAPPING_PATH",
    "load_mapping",
    "validate_mapping",
    "validate_mapping_against_database",
]
