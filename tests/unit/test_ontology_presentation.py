"""Unit tests for business presentation labels used by ontology Q&A answers."""

from __future__ import annotations

from src.memory_palace.ontology.presentation import (
    activity_label,
    alert_status_label,
    approval_status_label,
    enum_label,
    field_label,
    format_field_value,
    format_timestamp,
    gap_status_label,
    lifecycle_label,
    priority_label,
    role_label,
    rule_label,
    task_status_label,
    tool_label,
    zone_label,
)


def test_enum_labels_come_from_ontology_with_business_overrides() -> None:
    assert lifecycle_label("DETECTED") == "发现"
    assert lifecycle_label("MITIGATING") == "处置中"
    assert lifecycle_label("RESOLVED") == "风险解除"
    assert priority_label("P1") == "高优先级"
    assert priority_label("P0") == "最高优先级"
    assert alert_status_label("ACTIVE") == "活跃"
    assert task_status_label("BLOCKED") == "被阻塞"  # labels.yaml override
    assert approval_status_label("PENDING") == "待审批"
    assert gap_status_label("OPEN") == "待处理"
    assert enum_label("ApprovalStatus", "APPROVED") == "已批准"


def test_business_names_replace_internal_codes() -> None:
    assert role_label("manager") == "值班经理"
    assert role_label("admin") == "管理员"
    assert role_label("operator") == "现场员工"
    assert tool_label("record_manager_decision") == "车辆处置决策审批"
    assert tool_label("send_in_app_alert") == "站内告警发送审批"
    assert tool_label("unknown_tool") == "高风险审批"
    assert rule_label("VEHICLE_12_RIGHT_REAR_WHEEL") == "12 号观光车右后轮异常"
    assert zone_label("vehicle-depot") == "观光车场站"
    assert field_label("lifecycle") == "阶段"
    assert activity_label("APPROVAL_APPROVED") == "审批通过"
    assert activity_label("SOMETHING_NEW") == "有新的处理记录"


def test_field_value_formatting_is_business_friendly() -> None:
    assert format_field_value("priority", "P1", "Severity") == "高"
    assert format_field_value("lifecycle", "CLOSED", "IncidentLifecycle") == "关闭"
    assert format_field_value("status", "BLOCKED", "TaskStatus") == "被阻塞"
    assert format_field_value("title", "雨后观光车异常") == "雨后观光车异常"
    formatted = format_timestamp(1789726162)
    assert formatted[:4] == "2026"
    assert ":" in formatted
