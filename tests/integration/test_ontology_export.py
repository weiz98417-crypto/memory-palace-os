"""Integration tests: export runtime facts to RDF and audit domain invariants."""

from __future__ import annotations

import json
import time

import pytest

from src.memory_palace.knowledge.db_client import AsyncDBClient
from src.memory_palace.knowledge.db_init import init_database
from src.memory_palace.ontology import audit_database, export_turtle
from src.memory_palace.ontology.exporter import build_graph
from src.memory_palace.ontology.graph import incident_subgraph
from src.memory_palace.scenic.schema import init_scenic_schema

NOW = time.time()


async def _init_db(tmp_path, name: str) -> AsyncDBClient:
    database = AsyncDBClient(tmp_path / name)
    await init_database(database)
    await init_scenic_schema(database)
    await database.execute(
        "INSERT INTO venues (id, name, status, created_at, updated_at) VALUES (?, ?, 'ACTIVE', ?, ?)",
        ("venue-hq", "示范景区", NOW, NOW),
    )
    await database.execute(
        """
        INSERT INTO users (id, username, password_hash, display_name, role, venue_id,
                           status, created_at, updated_at)
        VALUES (?, ?, 'hash', ?, ?, 'venue-hq', 'ACTIVE', ?, ?)
        """,
        ("u-manager", "manager1", "值班经理", "manager", NOW, NOW),
    )
    return database


async def _seed_sop(database: AsyncDBClient) -> None:
    await database.execute(
        """
        INSERT INTO sop_documents (id, venue_id, category, title, content, version, status,
                                   published_at, created_at, updated_at)
        VALUES (1, 'venue-hq', '通用', '雨后复运 SOP', '处置内容', '1.0', 'PUBLISHED', ?, ?, ?)
        """,
        (NOW - 200, NOW - 200, NOW - 200),
    )
    await database.execute(
        """
        INSERT INTO sop_versions (id, sop_id, venue_id, version, title, content, status,
                                   changed_by, change_note, created_at)
        VALUES ('sv-1', 1, 'venue-hq', '1.0', '雨后复运 SOP', '处置内容', 'PUBLISHED', 'u-manager', '初始发布', ?)
        """,
        (NOW - 200,),
    )


async def _seed_incident(database: AsyncDBClient, *, incident_id: str, event_id: str) -> None:
    await database.execute(
        """
        INSERT INTO scenic_incidents (incident_id, event_id, run_id, venue_id, lifecycle, priority,
                                      title, conversion_reason, converted_by, resolved_at, closed_at,
                                      created_at, updated_at)
        VALUES (?, ?, 'run-1', 'venue-hq', 'CLOSED', 'P1', '雨后观光车异常与东门分流',
                '达到升级条件', 'system', ?, ?, ?, ?)
        """,
        (incident_id, event_id, NOW - 100, NOW - 50, NOW - 500, NOW - 50),
    )
    await database.execute(
        """
        INSERT INTO scenic_monitoring_signals (id, run_id, venue_id, source_type, source_adapter,
                                               source_key, zone_id, signal_type, payload_json,
                                               simulated_at, recorded_at, source_sequence, idempotency_key)
        VALUES (?, 'run-1', 'venue-hq', 'DEVICE', 'simulator', 'vehicle-12', 'east-gate',
                'device', '{}', ?, ?, 1, ?)
        """,
        (f"sig-{incident_id}", NOW - 600, NOW - 600, f"sig-{incident_id}"),
    )
    await database.execute(
        """
        INSERT INTO scenic_situation_alerts (id, business_id, run_id, venue_id, rule_code, severity,
                                             status, zone_id, source_key, title, details_json,
                                             first_signal_id, latest_signal_id, incident_id,
                                             created_at, updated_at, recovered_at)
        VALUES (?, ?, 'run-1', 'venue-hq', 'VEHICLE-ANOMALY', 'P1', 'RECOVERED', 'east-gate',
                'vehicle-12', '车辆异常告警', '{}', ?, ?, ?, ?, ?, ?)
        """,
        (
            f"alert-{incident_id}",
            f"ALERT-{incident_id}",
            f"sig-{incident_id}",
            f"sig-{incident_id}",
            incident_id,
            NOW - 600,
            NOW - 100,
            NOW - 100,
        ),
    )
    await database.execute(
        """
        INSERT INTO scenic_event_evidence (id, venue_id, incident_id, evidence_type, text_content,
                                           submitted_by, simulated_at, recorded_at, idempotency_key)
        VALUES (?, 'venue-hq', ?, 'TEXT', '右后轮有摩擦声', 'u-manager', ?, ?, ?)
        """,
        (f"ev-{incident_id}", incident_id, NOW - 550, NOW - 550, f"ev-{incident_id}"),
    )
    await database.execute(
        """
        INSERT INTO scenic_knowledge_hits (id, venue_id, incident_id, query_text, vector_doc_id,
                                           source_type, source_id, source_version, score, backend,
                                           model_name, dimension, recorded_at, idempotency_key)
        VALUES (?, 'venue-hq', ?, '雨后车辆异常', 'vec-1', 'SOP', '1', '1.0', 0.92, 'test',
                'test-model', 1024, ?, ?)
        """,
        (f"hit-{incident_id}", incident_id, NOW - 500, f"hit-{incident_id}"),
    )


async def _seed_advice(database: AsyncDBClient, *, incident_id: str, run_id: str,
                       evidence_status: str = "GROUNDED", citation_count: int = 1) -> None:
    citations = [{"source_id": "1", "source_version": "1.0"} for _ in range(citation_count)]
    response = {
        "outcome": "READY",
        "advice": {
            "evidence_status": evidence_status,
            "advice_text": "继续停运 12 号车并启用备用车",
            "citations": citations,
        },
    }
    await database.execute(
        """
        INSERT INTO scenic_commands (id, venue_id, command_type, idempotency_key, request_hash,
                                     status, response_json, request_json, created_at, updated_at)
        VALUES (?, 'venue-hq', 'GENERATE_ADVICE', ?, 'hash', 'READY', ?, '{}', ?, ?)
        """,
        (
            run_id,
            f"advice:{incident_id}:ADVICE:1",
            json.dumps(response, ensure_ascii=False),
            NOW - 400,
            NOW - 400,
        ),
    )


async def _seed_decision(database: AsyncDBClient, *, event_id: str, run_id: str,
                         activity_id: str, decision: str = "ADOPT") -> None:
    await database.execute(
        """
        INSERT INTO event_activities (id, venue_id, event_id, activity_type, payload_json,
                                      created_by, created_at)
        VALUES (?, 'venue-hq', ?, 'ADVICE_DECIDED', ?, 'u-manager', ?)
        """,
        (
            activity_id,
            event_id,
            json.dumps(
                {
                    "advice_run_id": run_id,
                    "decision": decision,
                    "decided_by": "u-manager",
                    "decided_at": NOW - 300,
                },
                ensure_ascii=False,
            ),
            NOW - 300,
        ),
    )


async def _seed_task_and_approval(database: AsyncDBClient, *, event_id: str, task_id: str,
                                  approval_id: str, task_status: str = "DONE",
                                  approval_status: str = "APPROVED",
                                  execution_status: str = "SUCCEEDED") -> None:
    await database.execute(
        """
        INSERT INTO tasks (id, business_id, venue_id, session_id, event_id, description, status,
                           dependencies, result_schema_json, evidence_refs_json, created_at, updated_at)
        VALUES (?, ?, 'venue-hq', 'sess-1', ?, '检查 12 号车', ?, '[]', '{}', '[]', ?, ?)
        """,
        (task_id, f"TASK-{task_id}", event_id, task_status, NOW - 450, NOW - 400),
    )
    await database.execute(
        """
        INSERT INTO approval_requests (approval_id, business_id, venue_id, tool_name, args,
                                       session_id, event_id, task_id, user_id, requested_at,
                                       requested_by, evidence_snapshot_json, status, reviewed_at,
                                       reviewed_by, execution_status)
        VALUES (?, ?, 'venue-hq', 'record_manager_decision', '{}', 'sess-1', ?, ?, 'u-manager',
                ?, 'u-manager', '{}', ?, ?, 'u-manager', ?)
        """,
        (
            approval_id,
            f"APPR-{approval_id}",
            event_id,
            task_id,
            NOW - 440,
            approval_status,
            NOW - 430,
            execution_status,
        ),
    )


@pytest.mark.asyncio
async def test_export_and_audit_clean_incident_chain(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-clean.db")
    try:
        await _seed_sop(database)
        await _seed_incident(database, incident_id="inc-1", event_id="EVT-1")
        await _seed_advice(database, incident_id="inc-1", run_id="adv-1")
        await _seed_decision(database, event_id="EVT-1", run_id="adv-1", activity_id="act-1")
        await _seed_task_and_approval(
            database, event_id="EVT-1", task_id="task-1", approval_id="appr-1"
        )

        turtle, counts = await export_turtle(database, venue_id="venue-hq")
        assert "mp:Incident" in turtle
        assert "mp:AdviceDecision" in turtle
        assert counts["Incident"] == 1
        assert counts["Task"] == 1
        assert counts["Approval"] == 1

        report = await audit_database(database, venue_id="venue-hq")
        assert report["ok"] is True, report
        assert report["violation_count"] == 0
        assert report["check_count"] == len(report["checks"]) == 7
        assert report["ontology_version"] == "1.0.0"
        assert report["shacl"]["available"] is True
        assert report["shacl"]["ok"] is True, report["shacl"]
        assert report["shacl"]["violation_count"] == 0
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_audit_detects_triaged_incident_without_evidence_or_knowledge(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-missing-evidence.db")
    try:
        await database.execute(
            """
            INSERT INTO scenic_incidents (incident_id, event_id, run_id, venue_id, lifecycle,
                                          priority, title, conversion_reason, converted_by,
                                          created_at, updated_at)
            VALUES ('inc-2', 'EVT-2', 'run-1', 'venue-hq', 'TRIAGED', 'P1', '缺证据事件',
                    '升级', 'system', ?, ?)
            """,
            (NOW - 100, NOW - 100),
        )
        report = await audit_database(database, venue_id="venue-hq")
        by_id = {check["id"]: check for check in report["checks"]}
        assert report["ok"] is False
        assert by_id["triaged_without_evidence"]["count"] == 1
        assert by_id["triaged_without_knowledge"]["count"] == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_audit_detects_adopt_without_grounded_advice(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-bad-adopt.db")
    try:
        await _seed_incident(database, incident_id="inc-3", event_id="EVT-3")
        await _seed_advice(
            database, incident_id="inc-3", run_id="adv-3", evidence_status="NO_EVIDENCE",
            citation_count=0,
        )
        await _seed_decision(database, event_id="EVT-3", run_id="adv-3", activity_id="act-3")
        report = await audit_database(database, venue_id="venue-hq")
        by_id = {check["id"]: check for check in report["checks"]}
        assert by_id["adopt_without_grounded"]["count"] == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_incident_subgraph_contains_full_chain(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-graph.db")
    try:
        await _seed_sop(database)
        await _seed_incident(database, incident_id="inc-4", event_id="EVT-4")
        await _seed_advice(database, incident_id="inc-4", run_id="adv-4")
        await _seed_decision(database, event_id="EVT-4", run_id="adv-4", activity_id="act-4")
        await _seed_task_and_approval(
            database, event_id="EVT-4", task_id="task-4", approval_id="appr-4"
        )

        graph = await build_graph(database, venue_id="venue-hq")
        subgraph = incident_subgraph(graph, "inc-4")
        assert subgraph["found"] is True
        types = {node["type"] for node in subgraph["nodes"]}
        assert {
            "Incident",
            "EventEvidence",
            "AdviceRun",
            "AdviceDecision",
            "KnowledgeHit",
            "Task",
            "Approval",
            "SOP",
            "SituationAlert",
        } <= types
        predicates = {edge["predicate"] for edge in subgraph["edges"]}
        assert {"hasEvidence", "hasTask", "hasAdviceRun", "hasKnowledgeHit"} <= predicates
        root = next(node for node in subgraph["nodes"] if node["is_root"])
        assert root["type"] == "Incident"
        assert root["label"] == "雨后观光车异常与东门分流"
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_export_emits_instance_keys_and_links_sop_hits_only(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-keys.db")
    try:
        await _seed_sop(database)
        await _seed_incident(database, incident_id="inc-key", event_id="EVT-KEY")
        await database.execute(
            """
            INSERT INTO scenic_knowledge_hits (id, venue_id, incident_id, query_text, vector_doc_id,
                                               source_type, source_id, source_version, score, backend,
                                               model_name, dimension, recorded_at, idempotency_key)
            VALUES ('hit-case', 'venue-hq', 'inc-key', '历史案例', 'vec-case', 'CASE', 'case-1',
                    '1.0', 0.8, 'test', 'test-model', 1024, ?, 'hit-case')
            """,
            (NOW - 400,),
        )

        graph = await build_graph(database, venue_id="venue-hq")
        turtle = graph.to_turtle()
        assert 'mp:incident_id "inc-key"' in turtle
        assert 'mp:alert_id "alert-inc-key"' in turtle
        assert 'mp:version "1.0.0"' in turtle

        sop_links = [record for record in graph.records if record["p"] == "hitReferencesSOP"]
        assert len(sop_links) == 1
        assert sop_links[0]["s"].endswith("/knowledge-hit/hit-inc-key")
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_incident_subgraph_from_store_matches_turtle_graph(tmp_path) -> None:
    from src.memory_palace.ontology.graph import incident_subgraph_from_store
    from src.memory_palace.ontology.store import InMemorySparqlStore

    database = await _init_db(tmp_path, "ontology-store-graph.db")
    try:
        await _seed_sop(database)
        await _seed_incident(database, incident_id="inc-store", event_id="EVT-STORE")
        await _seed_advice(database, incident_id="inc-store", run_id="adv-store")
        await _seed_decision(
            database, event_id="EVT-STORE", run_id="adv-store", activity_id="act-store"
        )
        await _seed_task_and_approval(
            database, event_id="EVT-STORE", task_id="task-store", approval_id="appr-store"
        )

        turtle, _ = await export_turtle(database, venue_id="venue-hq")
        store = InMemorySparqlStore()
        await store.replace(turtle)
        subgraph = await incident_subgraph_from_store(store, "inc-store")
        assert subgraph["found"] is True
        types = {node["type"] for node in subgraph["nodes"]}
        assert {
            "Incident",
            "AdviceRun",
            "AdviceDecision",
            "Task",
            "Approval",
            "KnowledgeHit",
            "SOP",
            "SituationAlert",
        } <= types
    finally:
        await database.close()
