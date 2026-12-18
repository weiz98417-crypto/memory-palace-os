"""Unit tests for RDF literal normalization in the ontology exporter."""

from __future__ import annotations

from datetime import datetime, timezone

from src.memory_palace.ontology.exporter import _literal


def test_datetime_literals_normalize_to_epoch_decimals() -> None:
    # Ontology timestamp attributes are modeled as epoch decimals.
    aware = datetime(2026, 9, 16, 11, 39, 45, tzinfo=timezone.utc)
    assert _literal(aware) == f'"{aware.timestamp()}"^^xsd:decimal'

    naive = datetime(2026, 9, 16, 11, 39, 45)
    assert _literal(naive) == _literal(aware)


def test_scalar_literals_keep_expected_datatypes() -> None:
    assert _literal("P1") == '"P1"'
    assert _literal(1200) == '"1200"^^xsd:integer'
    assert _literal(6.0) == '"6.0"^^xsd:decimal'
    assert _literal(True) == '"true"^^xsd:boolean'
