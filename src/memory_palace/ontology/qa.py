"""Ontology-grounded question answering over Memory Palace OS business facts.

The answerer combines three sources into one grounded response:

- ontology concepts / enums from ``ontology/scenic.yaml`` (what is X)
- published definitions from ``ontology/definitions.yaml`` (口径 / 阈值)
- current PostgreSQL business facts (state queries, incident progress, zone occupancy)

Every answer returns ``grounding`` (concepts, definitions with version, data as-of)
so the reply can be audited and never claims facts outside the checked sources.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from typing import Any

from .actions import get_action
from .definitions import get_definition, list_definitions
from .presentation import (
    activity_label,
    alert_status_label,
    approval_status_label,
    gap_status_label,
    lifecycle_label,
    priority_label,
    role_label,
    rule_label,
    task_status_label,
    tool_label,
    zone_label,
)
from .schema import get_concept, ontology_version, search_concepts

_QUESTION_HINTS = (
    "哪些", "什么", "多少", "几个", "几辆", "几条", "是否", "有没有", "吗", "？", "?",
    "进展", "到哪", "状态", "情况", "列出", "列表", "查询", "查一下", "帮我查", "看看", "还有",
    "条件", "角色", "权限", "要求", "最紧急", "最紧要", "最要紧", "优先", "先处理", "首先处理",
)
_PRIORITY_HINTS = (
    "最紧急", "最紧要", "最要紧", "最优先", "优先处理", "先处理",
    "先做什么", "先干啥", "当前重点", "重点关注", "首先处理", "立即处理",
)
_CONCEPT_HINTS = ("什么", "定义", "含义", "意思", "解释", "区别", "关系")
_DEFINITION_HINTS = ("阈值", "容量", "口径", "上限", "限值", "标准", "定义", "是什么")
_ACTION_HINTS = (
    "条件", "前置条件", "需要什么", "需要哪些", "哪些角色", "什么角色",
    "谁可以", "谁能", "权限", "要求",
)
_NL_FILTER_HINTS = (
    "P0", "P1", "P2", "P3", "P4", "优先级", "严重度", "阻塞",
    "执行成功", "执行失败", "失败", "巡检发现", "finding",
    "模型调用", "知识命中", "通知回执", "回执", "经验卡", "专家",
    "分组", "排序", "降序", "升序", "最多", "最少", "top",
    "大于", "小于", "不低于", "不高于", "近24小时", "最近24小时", "过去",
)


def _has_unhandled_filter(question: str) -> bool:
    """Detect filters the deterministic list templates do not implement."""
    return any(token in question for token in _NL_FILTER_HINTS)


def _is_priority_question(question: str) -> bool:
    return any(token in question for token in _PRIORITY_HINTS)


# ---------------------------------------------------------------- 最紧要事项

async def answer_priority_status(
    database: Any, question: str, venue_id: str
) -> dict[str, Any] | None:
    """Answer "what is most urgent" with a short, business-language summary."""
    if not _is_priority_question(question):
        return None
    alert_rows = await database.fetch_all(
        "SELECT title, rule_code, zone_id, incident_id FROM scenic_situation_alerts "
        "WHERE venue_id = ? AND status = 'ACTIVE'",
        (venue_id,),
    )
    alerts = [dict(row) for row in alert_rows or []]
    unconverted = [row for row in alerts if not row.get("incident_id")]
    groups: Counter[str] = Counter()
    group_zones: dict[str, set[str]] = {}
    for row in alerts:
        title = str(row.get("title") or "").strip() or rule_label(row.get("rule_code"))
        groups[title] += 1
        group_zones.setdefault(title, set()).add(zone_label(row.get("zone_id")))
    top_title, top_count = groups.most_common(1)[0] if groups else ("", 0)

    pending_row = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM approval_requests WHERE venue_id = ? AND status = 'PENDING'",
        (venue_id,),
    )
    pending = int(dict(pending_row).get("total") or 0) if pending_row else 0
    blocking_row = await database.fetch_one(
        """
        SELECT COUNT(*) AS total
        FROM approval_requests a
        JOIN scenic_incidents i
          ON i.venue_id = a.venue_id AND i.event_id = a.event_id
        WHERE a.venue_id = ? AND a.status = 'PENDING' AND i.lifecycle = 'DISPATCHED'
        """,
        (venue_id,),
    )
    blocking = int(dict(blocking_row).get("total") or 0) if blocking_row else 0
    detected_row = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM scenic_incidents "
        "WHERE venue_id = ? AND lifecycle = 'DETECTED'",
        (venue_id,),
    )
    detected = int(dict(detected_row).get("total") or 0) if detected_row else 0
    blocked_row = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM tasks WHERE venue_id = ? AND status = 'BLOCKED'",
        (venue_id,),
    )
    blocked_tasks = int(dict(blocked_row).get("total") or 0) if blocked_row else 0

    lines: list[str] = []
    if alerts:
        places = sorted(group_zones.get(top_title) or [])
        place = "、".join(places)
        subject = f"{place}“{top_title}”" if place else f"“{top_title}”"
        if top_count < len(alerts):
            intro = (
                f"最紧要的是{subject}：当前共有 {len(alerts)} 条告警仍未恢复，"
                f"其中“{top_title}”占 {top_count} 条"
            )
        else:
            intro = f"最紧要的是{subject}：当前有 {len(alerts)} 条告警仍未恢复"
        if unconverted:
            intro += (
                f"，其中 {len(unconverted)} 条还没转成事件、没有跟进人，"
                "需要立即核实并升级事件或确认恢复。"
            )
        else:
            intro += "，需要立即核实处置并确认恢复。"
        lines.append(intro)
    else:
        lines.append("当前没有仍未恢复的告警。")

    if blocking:
        suffix = f"（全景区共 {pending} 条审批待处理）" if pending > blocking else ""
        lines.append(
            f"其次，有 {blocking} 个已派单事件正等待审批{suffix}，批准后才能继续处置。"
        )
    elif pending:
        lines.append(f"另外还有 {pending} 条审批待处理。")

    extras: list[str] = []
    if detected:
        extras.append(f"{detected} 个事件还停在“发现”阶段待研判")
    if blocked_tasks:
        extras.append(f"{blocked_tasks} 条任务被阻塞")
    if extras:
        lines.append("同时，" + "，".join(extras) + "。")
    if not alerts and not pending and not extras:
        lines.append("当前没有需要立即处理的事项。")

    return _result(
        "priority",
        "\n".join(lines),
        concepts=["SituationAlert", "Incident", "Approval", "Task"],
        tables=[
            "scenic_situation_alerts",
            "scenic_incidents",
            "approval_requests",
            "tasks",
        ],
        as_of=time.time(),
        data={
            "active_alerts": len(alerts),
            "unconverted_alerts": len(unconverted),
            "top_alert_title": top_title,
            "pending_approvals": pending,
            "dispatched_waiting_approval": blocking,
            "detected_incidents": detected,
            "blocked_tasks": blocked_tasks,
        },
    )
_ACTION_ALIASES = {
    "关闭运营事件": "CLOSE_INCIDENT",
    "关闭事件": "CLOSE_INCIDENT",
    "事件关闭": "CLOSE_INCIDENT",
    "解除事件": "RESOLVE_INCIDENT",
    "解除风险": "RESOLVE_INCIDENT",
    "告警升级": "CONVERT_ALERT",
    "升级告警": "CONVERT_ALERT",
    "告警转事件": "CONVERT_ALERT",
    "补充现场证据": "ADD_EVIDENCE",
    "提交现场证据": "ADD_EVIDENCE",
    "上传现场证据": "ADD_EVIDENCE",
    "采纳建议": "DECIDE_ADVICE",
    "忽略建议": "DECIDE_ADVICE",
    "建议决定": "DECIDE_ADVICE",
    "创建检修任务": "CREATE_REPAIR_TASK",
    "检修任务": "CREATE_REPAIR_TASK",
    "创建分流任务": "CREATE_DIVERSION_TASK",
    "分流任务": "CREATE_DIVERSION_TASK",
    "批准审批": "APPROVE_REQUEST",
    "批准请求": "APPROVE_REQUEST",
    "审批批准": "APPROVE_REQUEST",
}

# 中文业务术语 → 本体类（把用户语言锚定到本体概念）
_CLASS_ALIASES = {
    "运营事件": "Incident",
    "事件": "Incident",
    "态势告警": "SituationAlert",
    "告警": "SituationAlert",
    "监测信号": "MonitoringSignal",
    "信号": "MonitoringSignal",
    "现场证据": "EventEvidence",
    "证据": "EventEvidence",
    "建议运行": "AdviceRun",
    "人工决定": "AdviceDecision",
    "建议决定": "AdviceDecision",
    "处置任务": "Task",
    "任务": "Task",
    "高风险审批": "Approval",
    "审批": "Approval",
    "通知回执": "NotificationReceipt",
    "回执": "NotificationReceipt",
    "事件活动": "EventActivity",
    "巡检发现": "Finding",
    "模型调用": "ModelCall",
    "知识命中": "KnowledgeHit",
    "标准作业程序": "SOP",
    "知识缺口": "KnowledgeGap",
    "知识主题": "KnowledgeTopic",
    "缺口主题": "KnowledgeTopic",
    "专家档案": "ExpertProfile",
    "专家访谈": "ExperienceInterview",
    "经验卡": "ExperienceCard",
    "经验卡版本": "ExperienceVersion",
    "经验使用记录": "ExperienceUsage",
    "场地": "Venue",
    "区域": "Zone",
    "用户": "User",
    "业务定义": "Definition",
    "口径": "Definition",
}

_ENUM_ALIASES = {
    "生命周期": "IncidentLifecycle",
    "七态": "IncidentLifecycle",
    "运营事件七态": "IncidentLifecycle",
    "证据状态": "EvidenceStatus",
    "证据三态": "EvidenceStatus",
    "建议状态": "AdviceState",
    "建议五态": "AdviceState",
    "审批状态": "ApprovalStatus",
    "决定类型": "DecisionType",
    "理由码": "ReasonCode",
    "任务状态": "TaskStatus",
    "严重度": "Severity",
    "优先级": "Severity",
    "执行状态": "ExecutionStatus",
    "缺口状态": "GapStatus",
    "发现状态": "FindingStatus",
    "定义状态": "DefinitionStatus",
    "命令模式": "CommandMode",
    "运行模式": "CommandMode",
}


def _decode_json(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _fmt_time(ts: Any) -> str:
    try:
        value = float(ts)
    except (TypeError, ValueError):
        return "未知时间"
    if value <= 0:
        return "未知时间"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(value))


def _has_question_hint(text: str) -> bool:
    return any(hint in text for hint in _QUESTION_HINTS)


def _result(
    kind: str,
    answer: str,
    *,
    concepts: list[str] | None = None,
    definitions: list[dict[str, Any]] | None = None,
    tables: list[str] | None = None,
    as_of: Any = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "matched": True,
        "kind": kind,
        "answer": answer,
        "grounding": {
            "concepts": concepts or [],
            "definitions": definitions or [],
            "tables": tables or [],
            "as_of": float(as_of) if as_of is not None else time.time(),
            "ontology_version": ontology_version(),
        },
        "data": data or {},
    }


def _definition_brief(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": entry.get("id"),
        "name": entry.get("name"),
        "value": entry.get("value"),
        "unit": entry.get("unit"),
        "version": entry.get("version"),
        "status": entry.get("status"),
        "owner": entry.get("owner"),
        "effective_from": entry.get("effective_from"),
    }


# ---------------------------------------------------------------- 定义 / 口径


def _rank_definitions(question: str) -> list[tuple[int, dict[str, Any]]]:
    ranked: list[tuple[int, dict[str, Any]]] = []
    upper_question = question.upper()
    for entry in list_definitions(status="PUBLISHED"):
        score = 0
        for keyword in entry.get("keywords") or []:
            if keyword and str(keyword) in question:
                score += len(str(keyword))
        name = str(entry.get("name") or "")
        if name and name in question:
            score += len(name)
        rule_code = str(entry.get("rule_code") or "")
        if rule_code and rule_code.upper() in upper_question:
            score += 20
        definition_id = str(entry.get("id") or "")
        if definition_id and definition_id.upper() in upper_question:
            score += 20
        if score:
            ranked.append((score, entry))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return ranked


def answer_definition(question: str) -> dict[str, Any] | None:
    ranked = _rank_definitions(question)
    if not ranked:
        return None
    if not any(hint in question for hint in _DEFINITION_HINTS):
        return None
    top_score = ranked[0][0]
    selected = [entry for score, entry in ranked if score == top_score]
    lines = []
    briefs = []
    for entry in selected:
        unit = str(entry.get("unit") or "")
        lines.append(
            f"{entry.get('name')}：{entry.get('definition')}。"
            f"当前值 {entry.get('value')}{unit}"
            f"（版本 {entry.get('version')}，负责人 {entry.get('owner')}，"
            f"生效日期 {entry.get('effective_from')}）"
        )
        briefs.append(_definition_brief(entry))
    return _result(
        "definition",
        "\n".join(lines),
        definitions=briefs,
        as_of=time.time(),
        data={"definitions": [dict(entry) for entry in selected]},
    )


# ---------------------------------------------------------------- 动作规格

def _find_action(question: str) -> str | None:
    for alias, action_id in sorted(
        _ACTION_ALIASES.items(), key=lambda item: len(item[0]), reverse=True
    ):
        if alias in question:
            return action_id
    return None


def answer_action(question: str) -> dict[str, Any] | None:
    """Answer questions about an action's roles, preconditions and effects."""
    action_id = _find_action(question)
    if not action_id:
        return None
    if not any(hint in question for hint in _ACTION_HINTS):
        return None
    action = get_action(action_id)
    if action is None:
        return None
    roles = "、".join(
        role_label(role) for role in (action.get("actor_roles") or [])
    ) or "—"
    lines = [
        f"{action.get('label') or action.get('id')}：{action.get('description') or ''}",
        f"允许操作人：{roles}",
        "需要满足：",
    ]
    preconditions = action.get("preconditions") or []
    if preconditions:
        for index, precondition in enumerate(preconditions, start=1):
            detail = (
                precondition.get("description")
                or precondition.get("message")
                or precondition.get("id")
            )
            suffix = "（条件性校验）" if precondition.get("when") else ""
            lines.append(f"{index}. {detail}{suffix}")
    else:
        lines.append("无额外前置条件")
    effects = action.get("effects") or []
    if effects:
        lines.append("处理结果：")
        lines.extend(f"- {effect}" for effect in effects)
    target_class = action.get("target_class")
    return _result(
        "action",
        "\n".join(lines),
        concepts=[target_class] if target_class else [],
        as_of=time.time(),
        data={"action": action},
    )


# ---------------------------------------------------------------- 概念 / 枚举


def _concept_candidates(question: str) -> list[str]:
    candidates: list[str] = []
    patterns = (
        r"(?:什么是|什么叫|解释一下|解释下|解释|介绍一下|介绍下|说明一下)\s*([^\s，。？！?；;]+)",
        r"([^\s，。？！?；;]{1,14}?)(?:是什么|的含义|的定义|的意思)",
    )
    for pattern in patterns:
        match = re.search(pattern, question)
        if match:
            candidate = match.group(1).strip("的 ")
            if candidate and candidate not in candidates:
                candidates.append(candidate)
    return candidates


def _find_classes_in_question(question: str) -> list[str]:
    found: list[str] = []
    for alias, class_name in sorted(_CLASS_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True):
        if alias in question and class_name not in found:
            found.append(class_name)
    for candidate in _concept_candidates(question):
        concept = get_concept(candidate)
        if concept and concept.get("kind") == "class" and concept["name"] not in found:
            found.append(concept["name"])
    if not found:
        for hit in search_concepts(question)[:2]:
            if hit.get("kind") == "class" and hit["name"] not in found:
                found.append(hit["name"])
    return found


def _enum_for_question(question: str) -> str | None:
    for alias, enum_name in sorted(_ENUM_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True):
        if alias in question:
            return enum_name
    return None


def answer_concept(question: str) -> dict[str, Any] | None:
    if not any(hint in question for hint in _CONCEPT_HINTS):
        return None
    enum_name = _enum_for_question(question)
    if enum_name:
        concept = get_concept(enum_name)
        if concept and concept.get("kind") == "enum":
            values = "；".join(
                f"{item['value']}（{item['label']}）" for item in concept.get("values", [])
            )
            return _result(
                "enum",
                f"{concept['description']}：{values}",
                concepts=[enum_name],
                as_of=time.time(),
                data={"enum": enum_name, "values": concept.get("values")},
            )
    classes = _find_classes_in_question(question)
    if not classes:
        return None
    details = [get_concept(name) for name in classes]
    details = [item for item in details if item and item.get("kind") == "class"]
    if not details:
        return None
    if len(details) == 1:
        detail = details[0]
        attributes = "、".join(item["name"] for item in detail.get("attributes", [])[:10])
        relations = "；".join(
            f"{item['name']} → {item['target']}" for item in detail.get("relations", [])[:8]
        )
        answer = (
            f"{detail['name']}：{detail.get('description')}\n"
            f"主要属性：{attributes or '—'}\n"
            f"关键关系：{relations or '—'}\n"
            f"负责人：{detail.get('owner') or '—'}；事实来源：{detail.get('source_table') or '—'}"
        )
    else:
        answer = "\n".join(
            f"{item['name']}：{item.get('description')}" for item in details
        )
    return _result(
        "concept",
        answer,
        concepts=[item["name"] for item in details],
        as_of=time.time(),
        data={"details": details},
    )


# ---------------------------------------------------------------- 事件进展


def _match_score(text: str, question: str) -> int:
    score = 0
    for number in re.findall(r"\d+", text):
        if number in question:
            score += 5
    trimmed = re.sub(r"\s+", "", text)
    for index in range(len(trimmed) - 1):
        bigram = trimmed[index : index + 2]
        if bigram and bigram in question:
            score += 1
    return score


async def _find_incident(database: Any, question: str, venue_id: str) -> dict[str, Any] | None:
    rows = await database.fetch_all(
        """
        SELECT i.incident_id, i.event_id, i.title, i.lifecycle, i.priority, i.updated_at,
               COALESCE(e.raw_text, '') AS raw_text
        FROM scenic_incidents i
        LEFT JOIN confirmed_events e
          ON e.venue_id = i.venue_id AND e.event_id = i.event_id
        WHERE i.venue_id = ?
        ORDER BY i.updated_at DESC
        """,
        (venue_id,),
    )
    rows = [dict(row) for row in rows or []]
    for row in rows:
        if str(row["incident_id"]) in question or str(row["event_id"]) in question:
            return row
    best: dict[str, Any] | None = None
    best_score = 0
    for row in rows:
        text = f"{row.get('title') or ''} {(row.get('raw_text') or '')[:160]}"
        score = _match_score(text, question)
        if score > best_score:
            best, best_score = row, score
    return best if best_score >= 2 else None


async def answer_incident_progress(
    database: Any, question: str, venue_id: str
) -> dict[str, Any] | None:
    if not any(hint in question for hint in ("进展", "到哪一步", "到哪了", "处理到哪", "什么状态", "状态如何", "情况如何")):
        return None
    row = await _find_incident(database, question, venue_id)
    if row is None:
        return None
    incident_id = str(row["incident_id"])
    event_id = str(row["event_id"])
    evidence_row = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM scenic_event_evidence WHERE venue_id = ? AND incident_id = ?",
        (venue_id, incident_id),
    )
    hit_row = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM scenic_knowledge_hits WHERE venue_id = ? AND incident_id = ?",
        (venue_id, incident_id),
    )
    task_rows = await database.fetch_all(
        "SELECT status, COUNT(*) AS total FROM tasks WHERE venue_id = ? AND event_id = ? GROUP BY status",
        (venue_id, event_id),
    )
    approval_rows = await database.fetch_all(
        "SELECT status, COUNT(*) AS total FROM approval_requests WHERE venue_id = ? AND event_id = ? GROUP BY status",
        (venue_id, event_id),
    )
    activity = await database.fetch_one(
        "SELECT activity_type, created_at FROM event_activities WHERE venue_id = ? AND event_id = ? "
        "ORDER BY created_at DESC, id DESC LIMIT 1",
        (venue_id, event_id),
    )
    task_summary = "、".join(
        f"{task_status_label(item['status'])} {item['total']}"
        for item in task_rows or []
    ) or "无任务"
    approval_summary = "、".join(
        f"{approval_status_label(item['status'])} {item['total']}"
        for item in approval_rows or []
    ) or "无审批"
    lifecycle = str(row.get("lifecycle") or "")
    lines = [
        f"《{row.get('title')}》当前处于「{lifecycle_label(lifecycle)}」，"
        f"优先级：{priority_label(row.get('priority'))}。",
        f"关联情况：现场证据 {evidence_row['total'] if evidence_row else 0} 条 · "
        f"相关知识 {hit_row['total'] if hit_row else 0} 条 · 任务（{task_summary}） · 审批（{approval_summary}）。",
    ]
    if activity:
        lines.append(
            f"最近动态：{activity_label(activity.get('activity_type'))}（{_fmt_time(activity.get('created_at'))}）。"
        )
    return _result(
        "incident_progress",
        "\n".join(lines),
        concepts=["Incident", "EventEvidence", "KnowledgeHit", "Task", "Approval"],
        tables=["scenic_incidents", "scenic_event_evidence", "scenic_knowledge_hits", "tasks", "approval_requests"],
        as_of=row.get("updated_at"),
        data={
            "incident_id": incident_id,
            "event_id": event_id,
            "lifecycle": lifecycle,
            "priority": row.get("priority"),
            "evidence_count": int(evidence_row["total"]) if evidence_row else 0,
            "knowledge_hit_count": int(hit_row["total"]) if hit_row else 0,
            "tasks": {str(item["status"]): int(item["total"]) for item in task_rows or []},
            "approvals": {str(item["status"]): int(item["total"]) for item in approval_rows or []},
        },
    )


# ---------------------------------------------------------------- 区域客流


async def answer_zone_status(
    database: Any, question: str, venue_id: str
) -> dict[str, Any] | None:
    if not any(hint in question for hint in ("多少人", "人数", "客流", "拥挤", "超过", "超没超", "多少", "情况")):
        return None
    from ..scenic.operations import _ZONE_CAPACITY_DEFINITIONS, _ZONES

    zone = None
    for candidate in _ZONES:
        if candidate["name"] in question or candidate["id"] in question or candidate["name"][:2] in question:
            zone = candidate
            break
    if zone is None:
        return None
    row = await database.fetch_one(
        "SELECT id, payload_json, simulated_at, signal_type FROM scenic_monitoring_signals "
        "WHERE venue_id = ? AND zone_id = ? ORDER BY simulated_at DESC, recorded_at DESC LIMIT 1",
        (venue_id, zone["id"]),
    )
    if row is None:
        return _result(
            "zone_status",
            f"暂时没有{zone['name']}的监测信号。",
            concepts=["Zone", "MonitoringSignal"],
            tables=["scenic_monitoring_signals"],
            as_of=time.time(),
        )
    payload = _decode_json(row.get("payload_json"))
    definition = get_definition(_ZONE_CAPACITY_DEFINITIONS.get(zone["id"], ""))
    if definition is not None and str(definition.get("status") or "") != "PUBLISHED":
        definition = None
    capacity = definition.get("value") if definition else zone.get("capacity")
    people = payload.get("people")
    if people is None:
        return _result(
            "zone_status",
            f"{zone['name']}最近一条监测信号类型为 {row.get('signal_type')}（{_fmt_time(row.get('simulated_at'))}），没有客流人数。",
            concepts=["Zone", "MonitoringSignal"],
            tables=["scenic_monitoring_signals"],
            as_of=row.get("simulated_at"),
            data={"zone_id": zone["id"], "signal_type": row.get("signal_type")},
        )
    exceeded = capacity is not None and int(people) > int(capacity)
    definition_note = (
        f"（依据：{definition.get('name')}，版本 {definition.get('version')}）"
        if definition
        else ""
    )
    answer = (
        f"{zone['name']}最新客流为 {people} 人（信号时间 {_fmt_time(row.get('simulated_at'))}）。"
        f"容量阈值 {capacity} 人{definition_note}，当前{'已超过' if exceeded else '未超过'}阈值。"
    )
    definitions = [_definition_brief(definition)] if definition else []
    return _result(
        "zone_status",
        answer,
        concepts=["Zone", "MonitoringSignal", "Definition"] if definition else ["Zone", "MonitoringSignal"],
        definitions=definitions,
        tables=["scenic_monitoring_signals"],
        as_of=row.get("simulated_at"),
        data={
            "zone_id": zone["id"],
            "people": int(people),
            "capacity": int(capacity) if capacity is not None else None,
            "exceeded": exceeded,
        },
    )


# ---------------------------------------------------------------- 状态列表查询


async def _answer_incidents(database: Any, question: str, venue_id: str) -> dict[str, Any] | None:
    if "事件" not in question and "incident" not in question.lower():
        return None
    if "未关闭" in question or "没关闭" in question or "没有关闭" in question:
        where, label = "lifecycle != 'CLOSED'", "未关闭"
    elif "已关闭" in question or "关闭的" in question:
        where, label = "lifecycle = 'CLOSED'", "已关闭"
    elif "全部" in question or "所有" in question:
        where, label = "1 = 1", "全部"
    else:
        where, label = "lifecycle != 'CLOSED'", "未关闭"
    count_row = await database.fetch_one(
        f"SELECT COUNT(*) AS total FROM scenic_incidents WHERE venue_id = ? AND {where}",
        (venue_id,),
    )
    rows = await database.fetch_all(
        f"SELECT title, lifecycle, priority, COUNT(*) AS total, MAX(updated_at) AS updated_at "
        f"FROM scenic_incidents WHERE venue_id = ? AND {where} "
        f"GROUP BY title, lifecycle, priority ORDER BY MAX(updated_at) DESC LIMIT 10",
        (venue_id,),
    )
    rows = [dict(row) for row in rows or []]
    total = int(count_row["total"]) if count_row else sum(int(row.get("total") or 0) for row in rows)
    if total == 0:
        answer = f"当前场地没有{label}事件。"
    else:
        lines = [f"当前场地共有 {total} 个{label}事件："]
        for index, row in enumerate(rows, start=1):
            lines.append(
                f"{index}. 《{row.get('title')}》—— {lifecycle_label(row.get('lifecycle'))} · "
                f"{priority_label(row.get('priority'))} · {int(row.get('total') or 0)} 个"
            )
        grouped_total = sum(int(row.get("total") or 0) for row in rows)
        if total > grouped_total:
            lines.append(f"（以上为最近 {len(rows)} 类，共 {total} 个）")
        answer = "\n".join(lines)
    as_of = max((float(row.get("updated_at") or 0) for row in rows), default=time.time())
    return _result(
        "incident_list",
        answer,
        concepts=["Incident"],
        tables=["scenic_incidents"],
        as_of=as_of,
        data={"total": total, "incidents": rows},
    )


async def _answer_alerts(database: Any, question: str, venue_id: str) -> dict[str, Any] | None:
    if "告警" not in question and "alert" not in question.lower():
        return None
    if "恢复" in question:
        where, label = "status = 'RECOVERED'", "已恢复"
    elif "全部" in question or "所有" in question:
        where, label = "1 = 1", "全部"
    else:
        where, label = "status = 'ACTIVE'", "活跃"
    count_row = await database.fetch_one(
        f"SELECT COUNT(*) AS total FROM scenic_situation_alerts WHERE venue_id = ? AND {where}",
        (venue_id,),
    )
    rows = await database.fetch_all(
        f"SELECT title, severity, status, zone_id, COUNT(*) AS total, MAX(updated_at) AS updated_at "
        f"FROM scenic_situation_alerts WHERE venue_id = ? AND {where} "
        f"GROUP BY title, severity, status, zone_id ORDER BY MAX(updated_at) DESC LIMIT 10",
        (venue_id,),
    )
    rows = [dict(row) for row in rows or []]
    total = int(count_row["total"]) if count_row else sum(int(row.get("total") or 0) for row in rows)
    lines = [f"当前场地共有 {total} 条{label}告警："] if total else [f"当前场地没有{label}告警。"]
    for index, row in enumerate(rows, start=1):
        lines.append(
            f"{index}. {row.get('title')} · {priority_label(row.get('severity'))} · "
            f"{zone_label(row.get('zone_id'))} · {alert_status_label(row.get('status'))} · "
            f"{int(row.get('total') or 0)} 条"
        )
    grouped_total = sum(int(row.get("total") or 0) for row in rows)
    if total and total > grouped_total:
        lines.append(f"（以上为最近 {len(rows)} 类，共 {total} 条）")
    as_of = max((float(row.get("updated_at") or 0) for row in rows), default=time.time())
    return _result(
        "alert_list",
        "\n".join(lines),
        concepts=["SituationAlert"],
        tables=["scenic_situation_alerts"],
        as_of=as_of,
        data={"total": total, "alerts": rows},
    )


async def _answer_approvals(database: Any, question: str, venue_id: str) -> dict[str, Any] | None:
    if "审批" not in question:
        return None
    if "已批准" in question or "批准的" in question:
        where, label = "status = 'APPROVED'", "已批准"
    elif "已拒绝" in question or "拒绝的" in question:
        where, label = "status = 'REJECTED'", "已拒绝"
    elif "全部" in question or "所有" in question:
        where, label = "1 = 1", "全部"
    else:
        where, label = "status = 'PENDING'", "待处理"
    count_row = await database.fetch_one(
        f"SELECT COUNT(*) AS total FROM approval_requests WHERE venue_id = ? AND {where}",
        (venue_id,),
    )
    rows = await database.fetch_all(
        f"SELECT tool_name, status, COUNT(*) AS total, MAX(requested_at) AS requested_at "
        f"FROM approval_requests WHERE venue_id = ? AND {where} "
        f"GROUP BY tool_name, status ORDER BY MAX(requested_at) DESC LIMIT 10",
        (venue_id,),
    )
    rows = [dict(row) for row in rows or []]
    total = int(count_row["total"]) if count_row else sum(int(row.get("total") or 0) for row in rows)
    lines = [f"当前场地共有 {total} 条{label}审批："] if total else [f"当前场地没有{label}审批。"]
    for index, row in enumerate(rows, start=1):
        lines.append(
            f"{index}. {tool_label(row.get('tool_name'))} · {approval_status_label(row.get('status'))} · "
            f"{int(row.get('total') or 0)} 条"
        )
    grouped_total = sum(int(row.get("total") or 0) for row in rows)
    if total and total > grouped_total:
        lines.append(f"（以上为最近 {len(rows)} 类，共 {total} 条）")
    as_of = max((float(row.get("requested_at") or 0) for row in rows), default=time.time())
    return _result(
        "approval_list",
        "\n".join(lines),
        concepts=["Approval"],
        tables=["approval_requests"],
        as_of=as_of,
        data={"total": total, "approvals": rows},
    )


async def _answer_tasks(database: Any, question: str, venue_id: str) -> dict[str, Any] | None:
    if "任务" not in question:
        return None
    if "已完成" in question or "完成的任务" in question:
        where, label = "status = 'DONE'", "已完成"
    elif "全部" in question or "所有" in question:
        where, label = "1 = 1", "全部"
    else:
        where, label = "status != 'DONE'", "未完成"
    count_row = await database.fetch_one(
        f"SELECT COUNT(*) AS total FROM tasks WHERE venue_id = ? AND {where}",
        (venue_id,),
    )
    rows = await database.fetch_all(
        f"SELECT description, status, COUNT(*) AS total, MAX(updated_at) AS updated_at "
        f"FROM tasks WHERE venue_id = ? AND {where} "
        f"GROUP BY description, status ORDER BY MAX(updated_at) DESC LIMIT 10",
        (venue_id,),
    )
    rows = [dict(row) for row in rows or []]
    total = int(count_row["total"]) if count_row else sum(int(row.get("total") or 0) for row in rows)
    lines = [f"当前场地共有 {total} 条{label}任务："] if total else [f"当前场地没有{label}任务。"]
    for index, row in enumerate(rows, start=1):
        lines.append(
            f"{index}. {row.get('description')} · {task_status_label(row.get('status'))} · "
            f"{int(row.get('total') or 0)} 条"
        )
    grouped_total = sum(int(row.get("total") or 0) for row in rows)
    if total and total > grouped_total:
        lines.append(f"（以上为最近 {len(rows)} 类，共 {total} 条）")
    as_of = max((float(row.get("updated_at") or 0) for row in rows), default=time.time())
    return _result(
        "task_list",
        "\n".join(lines),
        concepts=["Task"],
        tables=["tasks"],
        as_of=as_of,
        data={"total": total, "tasks": rows},
    )


async def _answer_knowledge_gaps(database: Any, question: str, venue_id: str) -> dict[str, Any] | None:
    if "缺口" not in question:
        return None
    where = "status IN ('OPEN', 'ACKNOWLEDGED', 'REOPENED')"
    label = "未解决"
    if "已解决" in question or "已关闭" in question:
        where, label = "status = 'RESOLVED'", "已解决"
    count_row = await database.fetch_one(
        f"SELECT COUNT(*) AS total FROM scenic_knowledge_gap_annotations WHERE venue_id = ? AND {where}",
        (venue_id,),
    )
    rows = await database.fetch_all(
        f"SELECT gap_id, normalized_query, status, updated_at FROM scenic_knowledge_gap_annotations "
        f"WHERE venue_id = ? AND {where} ORDER BY updated_at DESC LIMIT 10",
        (venue_id,),
    )
    rows = [dict(row) for row in rows or []]
    total = int(count_row["total"]) if count_row else len(rows)
    lines = [f"当前场地共有 {total} 条{label}知识缺口："] if total else [f"当前场地没有{label}知识缺口。"]
    for index, row in enumerate(rows, start=1):
        lines.append(
            f"{index}. {row.get('normalized_query')} · {gap_status_label(row.get('status'))}"
        )
    as_of = max((float(row.get("updated_at") or 0) for row in rows), default=time.time())
    return _result(
        "knowledge_gap_list",
        "\n".join(lines),
        concepts=["KnowledgeGap"],
        tables=["scenic_knowledge_gap_annotations"],
        as_of=as_of,
        data={"total": total, "gaps": rows},
    )


async def _answer_sops(database: Any, question: str, venue_id: str) -> dict[str, Any] | None:
    if "sop" not in question.lower() and "标准作业程序" not in question:
        return None
    count_row = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM sop_documents WHERE venue_id = ? AND status = 'PUBLISHED'",
        (venue_id,),
    )
    rows = await database.fetch_all(
        "SELECT id, title, category, version, updated_at FROM sop_documents "
        "WHERE venue_id = ? AND status = 'PUBLISHED' ORDER BY updated_at DESC LIMIT 10",
        (venue_id,),
    )
    rows = [dict(row) for row in rows or []]
    total = int(count_row["total"]) if count_row else len(rows)
    lines = [f"当前场地已发布 {total} 份 SOP："] if total else ["当前场地没有已发布 SOP。"]
    for index, row in enumerate(rows, start=1):
        lines.append(
            f"{index}. {row.get('title')} · {row.get('category') or '未分类'} · 版本 {row.get('version')}"
        )
    if total > len(rows) and total:
        lines.append(f"（仅列出最近 {len(rows)} 条）")
    as_of = max((float(row.get("updated_at") or 0) for row in rows), default=time.time())
    return _result(
        "sop_list",
        "\n".join(lines),
        concepts=["SOP"],
        tables=["sop_documents"],
        as_of=as_of,
        data={"total": total, "sops": rows},
    )


# ---------------------------------------------------------------- 入口


async def answer_ontology_question(
    database: Any,
    question: str,
    *,
    venue_id: str,
    llm_client: Any = None,
    trace_id: str = "ontology-qa",
) -> dict[str, Any] | None:
    """Answer one question grounded in the ontology + current business facts."""
    text = (question or "").strip()
    if not text or not _has_question_hint(text):
        return None
    # 求助 / 流程类问题（怎么处理、有没有案例…）交给原有 Router 与知识检索，
    # 本体问答只处理“概念、口径、当前状态”类问题。
    if any(
        hint in text
        for hint in ("怎么处理", "怎么办", "如何处理", "如何应对", "怎么做", "操作流程", "处置步骤", "经验", "案例", "上次", "为什么")
    ):
        return None

    priority_answer = await answer_priority_status(database, text, venue_id)
    if priority_answer is not None:
        return priority_answer

    for answerer in (answer_action, answer_definition, answer_concept):
        result = answerer(text)
        if result is not None:
            return result

    for handler in (
        answer_incident_progress,
        answer_zone_status,
    ):
        result = await handler(database, text, venue_id)
        if result is not None:
            return result

    if not _has_unhandled_filter(text):
        for handler in (
            _answer_incidents,
            _answer_alerts,
            _answer_approvals,
            _answer_tasks,
            _answer_knowledge_gaps,
            _answer_sops,
        ):
            result = await handler(database, text, venue_id)
            if result is not None:
                return result

    if llm_client is not None:
        from .nl_query import answer_nl_query

        result = await answer_nl_query(
            database,
            text,
            venue_id=venue_id,
            llm_client=llm_client,
            trace_id=trace_id,
        )
        if result is not None:
            return result
    return None


__all__ = [
    "answer_action",
    "answer_concept",
    "answer_definition",
    "answer_incident_progress",
    "answer_ontology_question",
    "answer_priority_status",
    "answer_zone_status",
]
