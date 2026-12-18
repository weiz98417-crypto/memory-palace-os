"""Export PostgreSQL/SQLite runtime facts into an RDF graph (Turtle).

The RDF graph is a derived read-only projection. PostgreSQL remains the single
source of truth for business facts: this module never writes business state and
can rebuild the graph from scratch at any time.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from .schema import (
    INST_PREFIX,
    ONTO_PREFIX,
    instance_iri,
    key_attribute,
    ontology_version,
)

PREFIX_HEADER = (
    f"@prefix mp: <{ONTO_PREFIX}> .\n"
    f"@prefix mpi: <{INST_PREFIX}> .\n"
    "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n\n"
)


def _escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )


def _literal(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return f'"{"true" if value else "false"}"^^xsd:boolean'
    if isinstance(value, int):
        return f'"{value}"^^xsd:integer'
    if isinstance(value, Decimal):
        return f'"{value}"^^xsd:decimal'
    if isinstance(value, float):
        if value != value:  # NaN
            return None
        return f'"{value}"^^xsd:decimal'
    if isinstance(value, datetime):
        # Ontology timestamps are modeled as epoch decimals (see scenic.yaml),
        # so PostgreSQL TIMESTAMP values are normalized to epoch seconds.
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return f'"{value.timestamp()}"^^xsd:decimal'
    if isinstance(value, date):
        return f'"{value.isoformat()}"^^xsd:date'
    return f'"{_escape(str(value))}"'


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


def _decode_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if not value:
        return []
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return []
    return decoded if isinstance(decoded, list) else []


def _unwrap_iri(term: str) -> str:
    if term.startswith("<") and term.endswith(">"):
        return term[1:-1]
    return term


class TurtleGraph:
    """Small Turtle builder that keeps text lines and structured triples."""

    def __init__(self) -> None:
        self._lines: list[str] = []
        self.stats: dict[str, int] = {}
        self._seen: set[tuple[str, str, str]] = set()
        self.records: list[dict[str, str]] = []
        self.labels: dict[str, str] = {}
        self.types: dict[str, str] = {}

    def _append(self, subject: str, predicate: str, obj: str) -> None:
        triple = (subject, predicate, obj)
        if triple in self._seen:
            return
        self._seen.add(triple)
        self._lines.append(f"{subject} {predicate} {obj} .")

    def add(self, subject: str, predicate: str, obj: str | None) -> None:
        if obj is None:
            return
        self._append(subject, predicate, obj)
        if predicate != "a":
            local = predicate[3:] if predicate.startswith("mp:") else predicate
            if obj.startswith("<") and obj.endswith(">"):
                self.records.append(
                    {
                        "s": _unwrap_iri(subject),
                        "p": local,
                        "o": _unwrap_iri(obj),
                        "o_kind": "iri",
                    }
                )

    def add_instance(self, class_name: str, kind: str, identifier: Any) -> str:
        subject = f"<{instance_iri(kind, identifier)}>"
        self.stats[class_name] = self.stats.get(class_name, 0) + 1
        self.types[_unwrap_iri(subject)] = class_name
        self.add(subject, "a", f"mp:{class_name}")
        key_attr = key_attribute(class_name)
        if key_attr and identifier not in (None, ""):
            key_literal = _literal(str(identifier))
            if key_literal is not None:
                self.add(subject, f"mp:{key_attr}", key_literal)
        return subject

    def link(self, subject: str, predicate: str, kind: str, identifier: Any) -> None:
        if identifier in (None, ""):
            return
        self.add(subject, f"mp:{predicate}", f"<{instance_iri(kind, identifier)}>")

    def prop(self, subject: str, predicate: str, value: Any) -> None:
        literal = _literal(value)
        if literal is None:
            return
        self._append(subject, f"mp:{predicate}", literal)
        self.records.append(
            {
                "s": _unwrap_iri(subject),
                "p": predicate,
                "o": str(value),
                "o_kind": "literal",
            }
        )

    def label(self, subject: str, text: Any) -> None:
        if text in (None, ""):
            return
        self.labels[_unwrap_iri(subject)] = str(text)
        self._append(subject, "rdfs:label", _literal(text))

    def to_turtle(self) -> str:
        body = "\n".join(sorted(self._lines))
        return PREFIX_HEADER + body + ("\n" if body else "")


def _parse_advice_key(idempotency_key: Any) -> tuple[str | None, str | None, int | None]:
    """Parse advice/dispatch/closure idempotency key -> (incident, step, attempt)."""
    text = str(idempotency_key or "")
    parts = text.split(":")
    if len(parts) >= 4 and parts[0] in {"advice", "dispatch", "closure"}:
        try:
            return parts[-3], parts[-2], int(parts[-1])
        except ValueError:
            return parts[-3], parts[-2], None
    return None, None, None


def _command_mode(command_type: Any) -> str | None:
    return {
        "GENERATE_ADVICE": "ADVICE",
        "DRAFT_DISPATCH": "DISPATCH_DRAFT",
        "SUMMARIZE_CLOSURE": "CLOSURE_SUMMARY",
    }.get(str(command_type or "").upper())


def _evidence_status_from_response(response: dict[str, Any]) -> tuple[str | None, int | None]:
    advice = response.get("advice")
    if not isinstance(advice, dict):
        return None, None
    evidence_status = advice.get("evidence_status")
    citations = advice.get("citations")
    count = len(citations) if isinstance(citations, list) else None
    return (str(evidence_status) if evidence_status else None), count


async def build_graph(database: Any, *, venue_id: str | None = None) -> TurtleGraph:
    """Read runtime facts and build the derived RDF graph for one venue (or all)."""
    graph = TurtleGraph()
    ontology_doc = f"<{ONTO_PREFIX}scenic>"
    graph.add(ontology_doc, "a", "mp:Ontology")
    graph.prop(ontology_doc, "name", "memory-palace-scenic")
    graph.prop(ontology_doc, "version", ontology_version())

    async def fetch(sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        try:
            rows = await database.fetch_all(sql, params)
        except Exception:
            return []
        return [dict(row) for row in (rows or [])]

    venue_clause = " WHERE venue_id = ?" if venue_id else ""
    venue_params: tuple = (venue_id,) if venue_id else ()

    # ---------------------------------------------------------------- 组织与场地
    venues = await fetch(
        "SELECT id, name, status FROM venues" + (" WHERE id = ?" if venue_id else ""),
        (venue_id,) if venue_id else (),
    )
    venue_iris: dict[str, str] = {}
    for row in venues:
        subject = graph.add_instance("Venue", "venue", row["id"])
        venue_iris[str(row["id"])] = subject
        graph.label(subject, row.get("name"))
        graph.prop(subject, "status", row.get("status"))

    # Zone: 当前来自静态配置（无独立表）
    try:
        from ..scenic.operations import _ZONES

        zone_list = list(_ZONES)
    except Exception:
        zone_list = []
    for zone in zone_list:
        subject = graph.add_instance("Zone", "zone", zone["id"])
        graph.label(subject, zone.get("name"))
        graph.prop(subject, "capacity", zone.get("capacity"))
        for venue_subject in venue_iris.values():
            graph.add(venue_subject, "mp:hasZone", subject)
            graph.add(subject, "mp:inVenue", venue_subject)

    users = await fetch(
        "SELECT id, venue_id, display_name, role, department, job_title, status FROM users"
        + venue_clause,
        venue_params,
    )
    for row in users:
        subject = graph.add_instance("User", "user", row["id"])
        graph.label(subject, row.get("display_name") or row["id"])
        graph.prop(subject, "display_name", row.get("display_name"))
        graph.prop(subject, "role", row.get("role"))
        graph.prop(subject, "department", row.get("department"))
        graph.prop(subject, "job_title", row.get("job_title"))
        graph.prop(subject, "status", row.get("status"))
        graph.link(subject, "inVenue", "venue", row.get("venue_id"))
        if row.get("venue_id") in venue_iris:
            graph.add(venue_iris[str(row["venue_id"])], "mp:hasUser", subject)

    # ---------------------------------------------------------------- 运营口径 / 定义
    from .definitions import list_definitions

    definitions_by_rule: dict[str, str] = {}
    for entry in list_definitions(status=None):
        definition_id = entry.get("id")
        if not definition_id:
            continue
        subject = graph.add_instance("Definition", "definition", definition_id)
        graph.label(subject, entry.get("name"))
        for field_name in (
            "name",
            "definition",
            "value",
            "unit",
            "rule_code",
            "owner",
            "status",
            "version",
            "effective_from",
            "change_note",
            "source",
        ):
            value = entry.get(field_name)
            # Definition.value is typed as string in the ontology; keep literals consistent.
            if field_name == "value" and value is not None:
                value = str(value)
            graph.prop(subject, field_name, value)
        if entry.get("rule_code"):
            definitions_by_rule[str(entry["rule_code"])] = str(definition_id)

    # ---------------------------------------------------------------- 事件响应环
    signals = await fetch(
        "SELECT id, venue_id, zone_id, signal_type, source_type, source_key, "
        "simulated_at, recorded_at FROM scenic_monitoring_signals" + venue_clause,
        venue_params,
    )
    signal_iris: dict[str, str] = {}
    for row in signals:
        subject = graph.add_instance("MonitoringSignal", "signal", row["id"])
        signal_iris[str(row["id"])] = subject
        graph.prop(subject, "signal_type", row.get("signal_type"))
        graph.prop(subject, "source_type", row.get("source_type"))
        graph.prop(subject, "source_key", row.get("source_key"))
        graph.prop(subject, "simulated_at", row.get("simulated_at"))
        graph.prop(subject, "recorded_at", row.get("recorded_at"))
        graph.link(subject, "inVenue", "venue", row.get("venue_id"))
        graph.link(subject, "observedInZone", "zone", row.get("zone_id"))

    alerts = await fetch(
        "SELECT id, business_id, venue_id, rule_code, severity, status, zone_id, title, "
        "incident_id, first_signal_id, latest_signal_id, created_at, updated_at, recovered_at "
        "FROM scenic_situation_alerts" + venue_clause,
        venue_params,
    )
    for row in alerts:
        subject = graph.add_instance("SituationAlert", "alert", row["id"])
        graph.label(subject, row.get("title"))
        graph.prop(subject, "business_id", row.get("business_id"))
        graph.prop(subject, "rule_code", row.get("rule_code"))
        graph.prop(subject, "severity", row.get("severity"))
        graph.prop(subject, "status", row.get("status"))
        graph.prop(subject, "created_at", row.get("created_at"))
        graph.prop(subject, "updated_at", row.get("updated_at"))
        graph.prop(subject, "recovered_at", row.get("recovered_at"))
        graph.link(subject, "inVenue", "venue", row.get("venue_id"))
        graph.link(subject, "observedInZone", "zone", row.get("zone_id"))
        graph.link(subject, "firstSignal", "signal", row.get("first_signal_id"))
        graph.link(subject, "latestSignal", "signal", row.get("latest_signal_id"))
        definition_id = definitions_by_rule.get(str(row.get("rule_code") or ""))
        if definition_id:
            graph.link(subject, "governedBy", "definition", definition_id)
        if row.get("incident_id"):
            graph.link(subject, "convertedToIncident", "incident", row["incident_id"])
            graph.add(
                f"<{instance_iri('incident', row['incident_id'])}>",
                "mp:convertedFromAlert",
                subject,
            )

    incidents = await fetch(
        "SELECT incident_id, event_id, venue_id, lifecycle, priority, title, conversion_reason, "
        "converted_by, repair_task_id, diversion_task_id, decision_approval_id, resolved_at, "
        "closed_at, created_at, updated_at FROM scenic_incidents" + venue_clause,
        venue_params,
    )
    event_to_incident: dict[str, str] = {}
    incident_iris: dict[str, str] = {}
    for row in incidents:
        incident_id = row["incident_id"]
        subject = graph.add_instance("Incident", "incident", incident_id)
        incident_iris[str(incident_id)] = subject
        if row.get("event_id"):
            event_to_incident[str(row["event_id"])] = str(incident_id)
        graph.label(subject, row.get("title"))
        graph.prop(subject, "event_id", row.get("event_id"))
        graph.prop(subject, "lifecycle", row.get("lifecycle"))
        graph.prop(subject, "priority", row.get("priority"))
        graph.prop(subject, "conversion_reason", row.get("conversion_reason"))
        graph.prop(subject, "converted_by", row.get("converted_by"))
        graph.prop(subject, "resolved_at", row.get("resolved_at"))
        graph.prop(subject, "closed_at", row.get("closed_at"))
        graph.prop(subject, "created_at", row.get("created_at"))
        graph.prop(subject, "updated_at", row.get("updated_at"))
        graph.link(subject, "inVenue", "venue", row.get("venue_id"))
        graph.link(subject, "repairTask", "task", row.get("repair_task_id"))
        graph.link(subject, "diversionTask", "task", row.get("diversion_task_id"))

    def _link_event(subject: str, predicate: str, event_id: Any) -> None:
        incident_id = event_to_incident.get(str(event_id or ""))
        if incident_id:
            graph.link(subject, predicate, "incident", incident_id)

    evidence_rows = await fetch(
        "SELECT id, venue_id, incident_id, evidence_type, submitted_by, simulated_at, recorded_at "
        "FROM scenic_event_evidence" + venue_clause,
        venue_params,
    )
    for row in evidence_rows:
        subject = graph.add_instance("EventEvidence", "evidence", row["id"])
        graph.prop(subject, "evidence_type", row.get("evidence_type"))
        graph.prop(subject, "submitted_by", row.get("submitted_by"))
        graph.prop(subject, "simulated_at", row.get("simulated_at"))
        graph.prop(subject, "recorded_at", row.get("recorded_at"))
        graph.link(subject, "evidenceOfIncident", "incident", row.get("incident_id"))
        graph.link(subject, "submittedBy", "user", row.get("submitted_by"))
        if row.get("incident_id") in incident_iris:
            graph.add(incident_iris[str(row["incident_id"])], "mp:hasEvidence", subject)

    # 建议运行：持久化在 scenic_commands
    commands = await fetch(
        "SELECT id, venue_id, command_type, idempotency_key, status, request_json, "
        "response_json, created_at, updated_at FROM scenic_commands "
        "WHERE command_type IN ('GENERATE_ADVICE', 'DRAFT_DISPATCH', 'SUMMARIZE_CLOSURE')"
        + (" AND venue_id = ?" if venue_id else ""),
        venue_params,
    )
    advice_run_iris: dict[str, str] = {}
    for row in commands:
        subject = graph.add_instance("AdviceRun", "advice-run", row["id"])
        advice_run_iris[str(row["id"])] = subject
        mode = _command_mode(row.get("command_type"))
        incident_id, step, attempt = _parse_advice_key(row.get("idempotency_key"))
        if incident_id is None:
            request = _decode_json(row.get("request_json"))
            incident_id = (request.get("incident") or {}).get("incident_id")
        response = _decode_json(row.get("response_json"))
        evidence_status, citation_count = _evidence_status_from_response(response)
        graph.prop(subject, "mode", mode)
        graph.prop(subject, "step", step)
        graph.prop(subject, "attempt", attempt)
        graph.prop(subject, "state", row.get("status"))
        graph.prop(subject, "evidence_status", evidence_status)
        graph.prop(subject, "citation_count", citation_count)
        graph.prop(subject, "created_at", row.get("created_at"))
        graph.prop(subject, "updated_at", row.get("updated_at"))
        graph.link(subject, "inVenue", "venue", row.get("venue_id"))
        if incident_id:
            graph.link(subject, "adviceRunForIncident", "incident", incident_id)
            if incident_id in incident_iris:
                graph.add(incident_iris[str(incident_id)], "mp:hasAdviceRun", subject)

    # 事件活动 + 建议决定
    activities = await fetch(
        "SELECT id, venue_id, event_id, activity_type, payload_json, created_by, created_at "
        "FROM event_activities" + venue_clause,
        venue_params,
    )
    for row in activities:
        subject = graph.add_instance("EventActivity", "activity", row["id"])
        graph.prop(subject, "activity_type", row.get("activity_type"))
        graph.prop(subject, "created_by", row.get("created_by"))
        graph.prop(subject, "created_at", row.get("created_at"))
        _link_event(subject, "activityOfIncident", row.get("event_id"))
        payload = _decode_json(row.get("payload_json"))
        activity_type = str(row.get("activity_type") or "")
        if activity_type in {"ADVICE_DECIDED", "ADVICE_SUPERSEDED", "ADVICE_DECISION_CORRECTED"}:
            decision_value = (
                payload.get("corrected_decision")
                if activity_type == "ADVICE_DECISION_CORRECTED"
                else payload.get("decision")
            )
            if activity_type == "ADVICE_SUPERSEDED" and not decision_value:
                decision_value = "PROCEED_WITHOUT_WAITING"
            if decision_value:
                decision_subject = graph.add_instance("AdviceDecision", "decision", row["id"])
                graph.prop(decision_subject, "decision", decision_value)
                graph.prop(decision_subject, "reason_code", payload.get("reason_code"))
                graph.prop(decision_subject, "reason_text", payload.get("reason_text"))
                graph.prop(
                    decision_subject,
                    "decided_by",
                    payload.get("decided_by") or payload.get("corrected_by") or row.get("created_by"),
                )
                decided_at = payload.get("decided_at") or payload.get("corrected_at") or row.get("created_at")
                graph.prop(decision_subject, "decided_at", decided_at)
                graph.link(
                    decision_subject,
                    "decisionOfAdviceRun",
                    "advice-run",
                    payload.get("advice_run_id"),
                )
                graph.link(
                    decision_subject,
                    "decisionByUser",
                    "user",
                    payload.get("decided_by") or payload.get("corrected_by"),
                )
                if payload.get("advice_run_id") in advice_run_iris:
                    graph.add(
                        advice_run_iris[str(payload["advice_run_id"])],
                        "mp:hasDecision",
                        decision_subject,
                    )

    tasks = await fetch(
        "SELECT id, business_id, venue_id, event_id, description, status, assigned_user_id, "
        "created_at, completed_at, dependencies FROM tasks" + venue_clause,
        venue_params,
    )
    for row in tasks:
        subject = graph.add_instance("Task", "task", row["id"])
        graph.label(subject, row.get("description") or row.get("business_id") or row["id"])
        graph.prop(subject, "business_id", row.get("business_id"))
        graph.prop(subject, "description", row.get("description"))
        graph.prop(subject, "status", row.get("status"))
        graph.prop(subject, "assigned_user_id", row.get("assigned_user_id"))
        graph.prop(subject, "created_at", row.get("created_at"))
        graph.prop(subject, "completed_at", row.get("completed_at"))
        graph.link(subject, "inVenue", "venue", row.get("venue_id"))
        graph.link(subject, "assignedTo", "user", row.get("assigned_user_id"))
        _link_event(subject, "taskForIncident", row.get("event_id"))
        for dep in _decode_list(row.get("dependencies")):
            if isinstance(dep, dict):
                dep = dep.get("id") or dep.get("task_id")
            if dep not in (None, ""):
                graph.link(subject, "dependsOn", "task", dep)
        if str(row.get("event_id") or "") in event_to_incident:
            incident_id = event_to_incident[str(row["event_id"])]
            if incident_id in incident_iris:
                graph.add(incident_iris[incident_id], "mp:hasTask", subject)
        # repairTask / diversionTask 指向的任务也补上反向链接
        for incident in incidents:
            if str(incident.get("repair_task_id") or "") == str(row["id"]):
                graph.link(subject, "taskForIncident", "incident", incident["incident_id"])
            if str(incident.get("diversion_task_id") or "") == str(row["id"]):
                graph.link(subject, "taskForIncident", "incident", incident["incident_id"])

    approvals = await fetch(
        "SELECT approval_id, business_id, venue_id, tool_name, event_id, task_id, status, "
        "execution_status, requested_by, requested_at, reviewed_by, reviewed_at "
        "FROM approval_requests" + venue_clause,
        venue_params,
    )
    for row in approvals:
        subject = graph.add_instance("Approval", "approval", row["approval_id"])
        graph.label(subject, row.get("tool_name") or row["approval_id"])
        graph.prop(subject, "business_id", row.get("business_id"))
        graph.prop(subject, "tool_name", row.get("tool_name"))
        graph.prop(subject, "status", row.get("status"))
        graph.prop(subject, "execution_status", row.get("execution_status"))
        graph.prop(subject, "requested_by", row.get("requested_by"))
        graph.prop(subject, "requested_at", row.get("requested_at"))
        graph.prop(subject, "reviewed_by", row.get("reviewed_by"))
        graph.prop(subject, "reviewed_at", row.get("reviewed_at"))
        graph.link(subject, "approvalForTask", "task", row.get("task_id"))
        _link_event(subject, "approvalForIncident", row.get("event_id"))
        if row.get("event_id") in event_to_incident:
            incident_id = event_to_incident[str(row["event_id"])]
            if incident_id in incident_iris:
                graph.add(incident_iris[incident_id], "mp:hasApproval", subject)
        if row.get("task_id") is not None:
            graph.add(f"<{instance_iri('task', row['task_id'])}>", "mp:hasApproval", subject)

    receipts = await fetch(
        "SELECT id, venue_id, incident_id, task_id, status, delivered_at, acknowledged_at, "
        "receipt_at FROM scenic_notification_receipts" + venue_clause,
        venue_params,
    )
    for row in receipts:
        subject = graph.add_instance("NotificationReceipt", "receipt", row["id"])
        graph.prop(subject, "status", row.get("status"))
        graph.prop(subject, "delivered_at", row.get("delivered_at"))
        graph.prop(subject, "acknowledged_at", row.get("acknowledged_at"))
        graph.prop(subject, "receipt_at", row.get("receipt_at"))
        graph.link(subject, "receiptForIncident", "incident", row.get("incident_id"))
        graph.link(subject, "receiptForTask", "task", row.get("task_id"))
        if row.get("incident_id") in incident_iris:
            graph.add(incident_iris[str(row["incident_id"])], "mp:hasReceipt", subject)

    findings = await fetch(
        "SELECT id, venue_id, event_id, finding_type, severity, title, status, created_at, closed_at "
        "FROM watcher_findings" + venue_clause,
        venue_params,
    )
    for row in findings:
        subject = graph.add_instance("Finding", "finding", row["id"])
        graph.label(subject, row.get("title"))
        graph.prop(subject, "finding_type", row.get("finding_type"))
        graph.prop(subject, "severity", row.get("severity"))
        graph.prop(subject, "status", row.get("status"))
        graph.prop(subject, "created_at", row.get("created_at"))
        graph.prop(subject, "closed_at", row.get("closed_at"))
        _link_event(subject, "findingForIncident", row.get("event_id"))
        if row.get("event_id") in event_to_incident:
            incident_id = event_to_incident[str(row["event_id"])]
            if incident_id in incident_iris:
                graph.add(incident_iris[incident_id], "mp:hasFinding", subject)

    model_calls = await fetch(
        "SELECT id, venue_id, agent_name, model_name, status, is_mock, latency_seconds, "
        "total_tokens, created_at FROM llm_call_logs" + venue_clause,
        venue_params,
    )
    for row in model_calls:
        subject = graph.add_instance("ModelCall", "model-call", row["id"])
        graph.prop(subject, "agent_name", row.get("agent_name"))
        graph.prop(subject, "model_name", row.get("model_name"))
        graph.prop(subject, "status", row.get("status"))
        graph.prop(subject, "is_mock", bool(row.get("is_mock")))
        graph.prop(subject, "latency_seconds", row.get("latency_seconds"))
        graph.prop(subject, "total_tokens", row.get("total_tokens"))
        graph.prop(subject, "created_at", row.get("created_at"))

    # ---------------------------------------------------------------- 经验传承环
    hits = await fetch(
        "SELECT id, venue_id, incident_id, query_text, source_type, source_id, source_version, "
        "score, recorded_at FROM scenic_knowledge_hits" + venue_clause,
        venue_params,
    )
    for row in hits:
        subject = graph.add_instance("KnowledgeHit", "knowledge-hit", row["id"])
        graph.prop(subject, "query_text", row.get("query_text"))
        graph.prop(subject, "source_type", row.get("source_type"))
        graph.prop(subject, "source_id", row.get("source_id"))
        graph.prop(subject, "source_version", row.get("source_version"))
        graph.prop(subject, "score", row.get("score"))
        graph.prop(subject, "recorded_at", row.get("recorded_at"))
        graph.link(subject, "hitForIncident", "incident", row.get("incident_id"))
        if str(row.get("source_type") or "SOP").upper() == "SOP":
            graph.link(subject, "hitReferencesSOP", "sop", row.get("source_id"))
        if row.get("incident_id") in incident_iris:
            graph.add(incident_iris[str(row["incident_id"])], "mp:hasKnowledgeHit", subject)

    sops = await fetch(
        "SELECT id, venue_id, category, title, status, version, published_at, created_at "
        "FROM sop_documents" + venue_clause,
        venue_params,
    )
    for row in sops:
        subject = graph.add_instance("SOP", "sop", row["id"])
        graph.label(subject, row.get("title"))
        graph.prop(subject, "category", row.get("category"))
        graph.prop(subject, "title", row.get("title"))
        graph.prop(subject, "version", row.get("version"))
        graph.prop(subject, "status", row.get("status"))
        graph.prop(subject, "published_at", row.get("published_at"))
        graph.prop(subject, "created_at", row.get("created_at"))
        graph.link(subject, "inVenue", "venue", row.get("venue_id"))

    sop_versions = await fetch(
        "SELECT id, sop_id, venue_id, version, status, change_note, created_at "
        "FROM sop_versions" + venue_clause,
        venue_params,
    )
    for row in sop_versions:
        subject = graph.add_instance("SOPVersion", "sop-version", row["id"])
        graph.prop(subject, "version", row.get("version"))
        graph.prop(subject, "status", row.get("status"))
        graph.prop(subject, "change_note", row.get("change_note"))
        graph.prop(subject, "created_at", row.get("created_at"))
        graph.link(subject, "sopVersionOf", "sop", row.get("sop_id"))
        if row.get("sop_id") is not None:
            graph.add(
                f"<{instance_iri('sop', row['sop_id'])}>", "mp:hasSOPVersion", subject
            )

    gaps = await fetch(
        "SELECT gap_id, venue_id, normalized_query, status, resolution_type, resolution_note "
        "FROM scenic_knowledge_gap_annotations" + venue_clause,
        venue_params,
    )
    for row in gaps:
        subject = graph.add_instance("KnowledgeGap", "knowledge-gap", row["gap_id"])
        graph.label(subject, row.get("normalized_query"))
        graph.prop(subject, "normalized_query", row.get("normalized_query"))
        graph.prop(subject, "status", row.get("status"))
        graph.prop(subject, "resolution_type", row.get("resolution_type"))
        graph.prop(subject, "resolution_note", row.get("resolution_note"))

    topics = await fetch(
        "SELECT id, venue_id, name, status FROM scenic_knowledge_gap_topics" + venue_clause,
        venue_params,
    )
    for row in topics:
        subject = graph.add_instance("KnowledgeTopic", "knowledge-topic", row["id"])
        graph.label(subject, row.get("name"))
        graph.prop(subject, "name", row.get("name"))
        graph.prop(subject, "status", row.get("status"))

    members = await fetch(
        "SELECT topic_id, gap_id FROM scenic_knowledge_gap_topic_members" + venue_clause,
        venue_params,
    )
    for row in members:
        if row.get("topic_id") and row.get("gap_id"):
            graph.add(
                f"<{instance_iri('knowledge-gap', row['gap_id'])}>",
                "mp:gapInTopic",
                f"<{instance_iri('knowledge-topic', row['topic_id'])}>",
            )
            graph.add(
                f"<{instance_iri('knowledge-topic', row['topic_id'])}>",
                "mp:topicHasGap",
                f"<{instance_iri('knowledge-gap', row['gap_id'])}>",
            )

    experts = await fetch(
        "SELECT id, venue_id, display_name, job_title, department, years_experience, "
        "authorization_status, status FROM expert_profiles" + venue_clause,
        venue_params,
    )
    for row in experts:
        subject = graph.add_instance("ExpertProfile", "expert", row["id"])
        graph.label(subject, row.get("display_name") or row["id"])
        graph.prop(subject, "display_name", row.get("display_name"))
        graph.prop(subject, "job_title", row.get("job_title"))
        graph.prop(subject, "department", row.get("department"))
        graph.prop(subject, "years_experience", row.get("years_experience"))
        graph.prop(subject, "authorization_status", row.get("authorization_status"))
        graph.prop(subject, "status", row.get("status"))
        graph.link(subject, "inVenue", "venue", row.get("venue_id"))

    interviews = await fetch(
        "SELECT id, venue_id, expert_id, title, status, completed_at, created_at "
        "FROM experience_interviews" + venue_clause,
        venue_params,
    )
    for row in interviews:
        subject = graph.add_instance("ExperienceInterview", "interview", row["id"])
        graph.label(subject, row.get("title"))
        graph.prop(subject, "title", row.get("title"))
        graph.prop(subject, "status", row.get("status"))
        graph.prop(subject, "completed_at", row.get("completed_at"))
        graph.prop(subject, "created_at", row.get("created_at"))
        graph.link(subject, "interviewWithExpert", "expert", row.get("expert_id"))

    cards = await fetch(
        "SELECT id, venue_id, expert_id, source_interview_id, source_event_id, title, status, "
        "current_version, published_version, index_status, created_at "
        "FROM experience_cards" + venue_clause,
        venue_params,
    )
    for row in cards:
        subject = graph.add_instance("ExperienceCard", "experience-card", row["id"])
        graph.label(subject, row.get("title"))
        graph.prop(subject, "title", row.get("title"))
        graph.prop(subject, "status", row.get("status"))
        graph.prop(subject, "current_version", row.get("current_version"))
        graph.prop(subject, "published_version", row.get("published_version"))
        graph.prop(subject, "index_status", row.get("index_status"))
        graph.prop(subject, "created_at", row.get("created_at"))
        graph.link(subject, "cardFromInterview", "interview", row.get("source_interview_id"))
        graph.link(subject, "cardByExpert", "expert", row.get("expert_id"))
        _link_event(subject, "cardFromIncident", row.get("source_event_id"))

    card_versions = await fetch(
        "SELECT id, venue_id, card_id, version_number, change_note, created_at "
        "FROM experience_card_versions" + venue_clause,
        venue_params,
    )
    for row in card_versions:
        subject = graph.add_instance("ExperienceVersion", "experience-version", row["id"])
        graph.prop(subject, "version_number", row.get("version_number"))
        graph.prop(subject, "change_note", row.get("change_note"))
        graph.prop(subject, "created_at", row.get("created_at"))
        graph.link(subject, "experienceVersionOf", "experience-card", row.get("card_id"))
        if row.get("card_id") is not None:
            graph.add(
                f"<{instance_iri('experience-card', row['card_id'])}>",
                "mp:hasExperienceVersion",
                subject,
            )

    usages = await fetch(
        "SELECT id, venue_id, card_id, usage_type, created_at FROM experience_usage_logs"
        + venue_clause,
        venue_params,
    )
    for row in usages:
        subject = graph.add_instance("ExperienceUsage", "experience-usage", row["id"])
        graph.prop(subject, "usage_type", row.get("usage_type"))
        graph.prop(subject, "created_at", row.get("created_at"))
        graph.link(subject, "usageOfCard", "experience-card", row.get("card_id"))
        if row.get("card_id") is not None:
            graph.add(
                f"<{instance_iri('experience-card', row['card_id'])}>", "mp:hasUsage", subject
            )

    return graph


async def export_turtle(
    database: Any, *, venue_id: str | None = None
) -> tuple[str, dict[str, int]]:
    """Export the derived RDF graph as Turtle plus a class-count summary."""
    graph = await build_graph(database, venue_id=venue_id)
    return graph.to_turtle(), graph.stats


async def build_report(
    database: Any, *, venue_id: str | None = None
) -> dict[str, Any]:
    turtle, counts = await export_turtle(database, venue_id=venue_id)
    return {
        "generated_at": time.time(),
        "venue_id": venue_id,
        "triples": turtle.count("\n") - PREFIX_HEADER.count("\n"),
        "counts": counts,
        "turtle": turtle,
    }


__all__ = [
    "TurtleGraph",
    "build_graph",
    "build_report",
    "export_turtle",
    "PREFIX_HEADER",
]
