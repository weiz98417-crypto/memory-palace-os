"""Unit tests for ontology/actions.yaml and the declarative action evaluator."""

from __future__ import annotations

import copy

import yaml

from src.memory_palace.ontology.actions import (
    evaluate_action,
    get_action,
    list_actions,
    load_actions,
    validate_actions,
)


def test_actions_spec_is_valid_and_covers_core_commands() -> None:
    assert validate_actions() == []
    actions = {item["id"]: item for item in list_actions()}
    assert {
        "CONVERT_ALERT",
        "ADD_EVIDENCE",
        "DECIDE_ADVICE",
        "CREATE_REPAIR_TASK",
        "CREATE_DIVERSION_TASK",
        "RESOLVE_INCIDENT",
        "CLOSE_INCIDENT",
        "APPROVE_REQUEST",
    } <= set(actions)
    close = get_action("close_incident")
    assert close is not None
    assert close["id"] == "CLOSE_INCIDENT"
    assert close["target_class"] == "Incident"
    assert close["actor_roles"] == ["manager", "admin"]
    assert any(item["id"] == "incident_resolved" for item in close["preconditions"])
    assert close["effects"]
    assert get_action("NO_SUCH_ACTION") is None


def test_evaluator_checks_role_before_preconditions() -> None:
    result = evaluate_action(
        "CLOSE_INCIDENT",
        {
            "actor": {"role": "operator"},
            "incident": {"exists": True, "lifecycle": "DETECTED"},
        },
    )
    assert result["ok"] is False
    first = result["violations"][0]
    assert first["id"] == "actor_role"
    assert first["error_type"] == "permission_denied"
    assert first["message"] == "current role is not allowed to execute this command"


def test_evaluator_ordered_preconditions_and_messages() -> None:
    base = {"actor": {"role": "manager"}, "incident": {"exists": True}}
    ok = evaluate_action(
        "CLOSE_INCIDENT",
        {**base, "incident": {"exists": True, "lifecycle": "RESOLVED"}},
    )
    assert ok["ok"] is True
    failed = evaluate_action(
        "CLOSE_INCIDENT",
        {**base, "incident": {"exists": True, "lifecycle": "DETECTED"}},
    )
    assert failed["ok"] is False
    violation = failed["violations"][0]
    assert violation["id"] == "incident_resolved"
    assert violation["error_type"] == "conflict"
    assert violation["message"] == "incident must be RESOLVED before it can be CLOSED"


def test_when_conditions_skip_conditional_preconditions() -> None:
    facts = {
        "actor": {"role": "operator"},
        "payload": {"has_text": True},
        "incident": {"exists": True, "lifecycle": "TRIAGED"},
        "attachment": {"provided": False, "available": False, "scan_passed": False},
    }
    assert evaluate_action("ADD_EVIDENCE", facts)["ok"] is True

    facts["attachment"]["provided"] = True
    result = evaluate_action("ADD_EVIDENCE", facts)
    assert result["ok"] is False
    ids = [item["id"] for item in result["violations"]]
    assert ids[:2] == ["attachment_available", "attachment_scan_passed"]

    facts["attachment"]["available"] = True
    facts["attachment"]["scan_passed"] = True
    assert evaluate_action("ADD_EVIDENCE", facts)["ok"] is True


def test_message_templates_render_fact_paths() -> None:
    result = evaluate_action(
        "DECIDE_ADVICE",
        {
            "actor": {"role": "manager"},
            "incident": {"exists": True},
            "payload": {
                "decision": "ADOPT",
                "reason_required": False,
                "reason_code_valid": False,
                "reason_other": False,
                "reason_text_present": False,
            },
            "advice": {
                "exists": True,
                "run_id_matches": True,
                "decision_allowed": True,
                "expected_state_matches": True,
            },
            "facts": {"fresh": False, "stale_text": "priority, evidence"},
            "durable_run": {
                "exists": False,
                "not_superseded": True,
                "matches_advice_state": True,
            },
        },
    )
    assert result["ok"] is False
    violation = result["violations"][0]
    assert violation["id"] == "advice_facts_fresh"
    assert violation["message"] == (
        "advice facts changed since generation (priority, evidence); "
        "regenerate the advice before adopting"
    )


def test_action_spec_change_in_yaml_changes_runtime_gate(tmp_path) -> None:
    data = copy.deepcopy(load_actions())
    data["actions"]["CLOSE_INCIDENT"]["preconditions"].append(
        {
            "id": "closure_not_frozen",
            "description": "关闭窗口冻结期不允许关闭",
            "fact": "incident.frozen",
            "op": "is_false",
            "message": "incident closure is frozen",
        }
    )
    actions_path = tmp_path / "actions.yaml"
    actions_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    facts = {
        "actor": {"role": "manager"},
        "incident": {"exists": True, "lifecycle": "RESOLVED", "frozen": True},
    }
    assert evaluate_action("CLOSE_INCIDENT", facts)["ok"] is True
    custom = evaluate_action("CLOSE_INCIDENT", facts, actions_path=actions_path)
    assert custom["ok"] is False
    assert custom["violations"][0]["id"] == "closure_not_frozen"
    assert custom["violations"][0]["message"] == "incident closure is frozen"
