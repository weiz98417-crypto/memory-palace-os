"""Unit tests for the operational definitions registry (口径/定义)."""

from src.memory_palace.ontology.definitions import (
    definition_for_rule,
    definition_value,
    get_definition,
    list_definitions,
    validate_definitions,
)
from src.memory_palace.scenic.adapters import DeviceAdapter
from src.memory_palace.scenic.operations import _ZONES


def test_definitions_registry_is_valid() -> None:
    assert validate_definitions() == []
    published = list_definitions()
    assert len(published) >= 6
    for entry in published:
        assert entry["status"] == "PUBLISHED"
        assert entry["owner"]
        assert entry["version"]
        assert entry["effective_from"]


def test_definition_values_match_runtime_constants() -> None:
    # 口径注册表是最新业务值的唯一定义；运行时 _ZONES / adapters 都从它派生。
    assert definition_value("DEF-ZONE-CAPACITY-EAST-GATE") == 1200
    assert definition_value("DEF-ZONE-CAPACITY-VEHICLE-DEPOT") == 180
    assert definition_value("DEF-ZONE-CAPACITY-MOUNTAIN-ROAD") == 650
    assert definition_value("DEF-ZONE-CAPACITY-LAKE-ZONE") == 900
    assert definition_value("DEF-VEHICLE-VIBRATION-THRESHOLD") == 6.0
    assert definition_value("DEF-CRITICAL-PRIORITY-LEVELS") == "P0,P1"

    capacities = {zone["id"]: zone["capacity"] for zone in _ZONES}
    assert capacities == {
        "east-gate": 1200,
        "vehicle-depot": 180,
        "mountain-road": 650,
        "lake-zone": 900,
    }
    crowd_payload = DeviceAdapter().story_signals()[0].payload
    assert crowd_payload["threshold_mm_s"] == 6.0


def test_rule_lookup_and_unknown_definition() -> None:
    matched = definition_for_rule("EAST_GATE_CAPACITY")
    assert matched is not None
    assert matched["id"] == "DEF-ZONE-CAPACITY-EAST-GATE"
    assert matched["value"] == 1200
    assert definition_for_rule("NO_SUCH_RULE") is None
    assert get_definition("DEF-NOT-EXIST") is None
    assert list_definitions(status="DRAFT") == []
