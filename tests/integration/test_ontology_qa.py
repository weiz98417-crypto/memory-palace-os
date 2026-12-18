"""Integration tests for ontology-grounded Q&A (concept / definition / state)."""

from __future__ import annotations

import json
import time

import pytest

from src.memory_palace.core.orchestrator import Orchestrator
from src.memory_palace.ontology.qa import answer_ontology_question
from tests.integration.test_ontology_export import (
    _init_db,
    _seed_incident,
    _seed_sop,
)

NOW = time.time()


async def _seed_qa_facts(database) -> None:
    await _seed_sop(database)
    await _seed_incident(database, incident_id="inc-qa", event_id="EVT-QA")
    await database.execute(
        "UPDATE scenic_incidents SET lifecycle = 'MITIGATING', updated_at = ? WHERE incident_id = ?",
        (NOW, "inc-qa"),
    )

    # Active alert
    await database.execute(
        """
        INSERT INTO scenic_situation_alerts (id, business_id, run_id, venue_id, rule_code, severity,
                                             status, zone_id, source_key, title, details_json,
                                             first_signal_id, latest_signal_id, incident_id,
                                             created_at, updated_at)
        VALUES ('alert-qa', 'ALERT-QA', 'run-1', 'venue-hq', 'EAST_GATE_CAPACITY', 'P1',
                'ACTIVE', 'east-gate', 'east-gate-counter', '东门客流超过容量阈值', '{}',
                'sig-qa', 'sig-qa', 'inc-qa', ?, ?)
        """,
        (NOW, NOW),
    )
    # Crowd signal with people above the published 1200 threshold.
    await database.execute(
        """
        INSERT INTO scenic_monitoring_signals (id, run_id, venue_id, source_type, source_adapter,
                                               source_key, zone_id, signal_type, payload_json,
                                               simulated_at, recorded_at, source_sequence, idempotency_key)
        VALUES ('sig-qa', 'run-1', 'venue-hq', 'CROWD', 'simulator', 'east-gate-counter',
                'east-gate', 'ZONE_OCCUPANCY', ?, ?, ?, 2, 'sig-qa')
        """,
        (json.dumps({"people": 1360, "capacity_threshold": 1200}), NOW, NOW),
    )
    # Pending task and approval
    await database.execute(
        """
        INSERT INTO tasks (id, business_id, venue_id, session_id, event_id, description, status,
                           dependencies, result_schema_json, evidence_refs_json, created_at, updated_at)
        VALUES ('task-qa', 'TASK-QA', 'venue-hq', 'sess-1', 'EVT-QA', '复查东门分流', 'PENDING',
                '[]', '{}', '[]', ?, ?)
        """,
        (NOW, NOW),
    )
    await database.execute(
        """
        INSERT INTO approval_requests (approval_id, business_id, venue_id, tool_name, args,
                                       session_id, event_id, task_id, user_id, requested_at,
                                       requested_by, evidence_snapshot_json, status, execution_status)
        VALUES ('appr-qa', 'APPR-QA', 'venue-hq', 'record_manager_decision', '{}', 'sess-1',
                'EVT-QA', 'task-qa', 'u-manager', ?, 'u-manager', '{}', 'PENDING', 'NOT_STARTED')
        """,
        (NOW,),
    )
    # Open knowledge gap
    await database.execute(
        """
        INSERT INTO scenic_knowledge_gap_annotations (id, venue_id, gap_id, normalized_query, status,
                                                     updated_by, created_at, updated_at)
        VALUES ('gap-note-qa', 'venue-hq', 'gap-qa', '缆车恐高如何安抚', 'OPEN', 'u-manager', ?, ?)
        """,
        (NOW, NOW),
    )


@pytest.mark.asyncio
async def test_ontology_qa_answers_concept_definition_and_state(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-qa.db")
    try:
        await _seed_qa_facts(database)

        concept = await answer_ontology_question(
            database, "什么是态势告警？", venue_id="venue-hq"
        )
        assert concept is not None
        assert concept["kind"] == "concept"
        assert "SituationAlert" in concept["grounding"]["concepts"]
        assert concept["grounding"]["ontology_version"] == "1.0.0"
        assert "告警" in concept["answer"]

        definition = await answer_ontology_question(
            database, "东门容量阈值是多少？", venue_id="venue-hq"
        )
        assert definition is not None
        assert definition["kind"] == "definition"
        assert "1200" in definition["answer"]
        assert definition["grounding"]["definitions"][0]["id"] == "DEF-ZONE-CAPACITY-EAST-GATE"

        action = await answer_ontology_question(
            database, "关闭事件需要什么条件？", venue_id="venue-hq"
        )
        assert action is not None
        assert action["kind"] == "action"
        assert action["data"]["action"]["id"] == "CLOSE_INCIDENT"
        assert "值班经理" in action["answer"]
        assert "风险解除" in action["answer"]
        assert "CLOSE_INCIDENT" not in action["answer"]
        assert "RESOLVED" not in action["answer"]
        assert action["grounding"]["ontology_version"] == "1.0.0"

        incidents = await answer_ontology_question(
            database, "现在有哪些未关闭的事件？", venue_id="venue-hq"
        )
        assert incidents is not None
        assert incidents["kind"] == "incident_list"
        assert incidents["data"]["total"] == 1
        assert "雨后观光车异常" in incidents["answer"]

        approvals = await answer_ontology_question(
            database, "有哪些待审批的？", venue_id="venue-hq"
        )
        assert approvals is not None
        assert approvals["kind"] == "approval_list"
        assert approvals["data"]["total"] == 1

        alerts = await answer_ontology_question(
            database, "当前有哪些活跃告警？", venue_id="venue-hq"
        )
        assert alerts is not None
        assert alerts["kind"] == "alert_list"
        assert alerts["data"]["total"] == 1

        tasks = await answer_ontology_question(
            database, "还有哪些任务没完成？", venue_id="venue-hq"
        )
        assert tasks is not None
        assert tasks["kind"] == "task_list"
        assert tasks["data"]["total"] == 1

        gaps = await answer_ontology_question(
            database, "有哪些知识缺口？", venue_id="venue-hq"
        )
        assert gaps is not None
        assert gaps["kind"] == "knowledge_gap_list"
        assert "缆车恐高如何安抚" in gaps["answer"]

        sops = await answer_ontology_question(
            database, "已发布的 SOP 有哪些？", venue_id="venue-hq"
        )
        assert sops is not None
        assert sops["kind"] == "sop_list"
        assert sops["data"]["total"] == 1

        zone = await answer_ontology_question(
            database, "东门现在多少人？", venue_id="venue-hq"
        )
        assert zone is not None
        assert zone["kind"] == "zone_status"
        assert zone["data"]["people"] == 1360
        assert zone["data"]["exceeded"] is True
        assert "1200" in zone["answer"]

        progress = await answer_ontology_question(
            database, "雨后观光车异常事件进展如何？", venue_id="venue-hq"
        )
        assert progress is not None
        assert progress["kind"] == "incident_progress"
        assert "MITIGATING" in progress["data"]["lifecycle"]
        assert "处置中" in progress["answer"]
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_ontology_qa_zone_status_grounds_non_east_gate_definition(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-qa-zone.db")
    try:
        await database.execute(
            """
            INSERT INTO scenic_monitoring_signals (id, run_id, venue_id, source_type, source_adapter,
                                                   source_key, zone_id, signal_type, payload_json,
                                                   simulated_at, recorded_at, source_sequence, idempotency_key)
            VALUES ('sig-lake', 'run-1', 'venue-hq', 'CROWD', 'simulator', 'lake-counter',
                    'lake-zone', 'ZONE_OCCUPANCY', ?, ?, ?, 1, 'sig-lake')
            """,
            (json.dumps({"people": 950}), NOW, NOW),
        )
        result = await answer_ontology_question(
            database, "镜湖现在多少人？", venue_id="venue-hq"
        )
        assert result is not None
        assert result["kind"] == "zone_status"
        assert result["data"]["exceeded"] is True
        assert "900" in result["answer"]
        assert result["grounding"]["definitions"][0]["id"] == "DEF-ZONE-CAPACITY-LAKE-ZONE"
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_ontology_qa_leaves_advice_and_incident_reports_to_router(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-qa-negative.db")
    try:
        await _seed_qa_facts(database)
        assert await answer_ontology_question(
            database, "东门客流太大怎么处理？", venue_id="venue-hq"
        ) is None
        assert await answer_ontology_question(
            database, "C区有人晕倒了，快派医护人员！", venue_id="venue-hq"
        ) is None
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_orchestrator_open_domain_query_uses_container_llm(tmp_path) -> None:
    from types import SimpleNamespace

    import json as _json

    class _FakeLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def ask(self, **kwargs):
            self.calls += 1
            return SimpleNamespace(
                content=_json.dumps(
                    {
                        "class": "Incident",
                        "filters": [{"field": "priority", "op": "eq", "value": "P1"}],
                        "aggregate": "count",
                    }
                ),
                tokens_used=0,
            )

        async def parse_json(self, content, trace_id="UNKNOWN"):
            return _json.loads(content)

    from src.memory_palace.core.orchestrator import Orchestrator

    database = await _init_db(tmp_path, "ontology-qa-nl-route.db")
    try:
        await _seed_qa_facts(database)
        fake = _FakeLLM()
        orchestrator = Orchestrator(
            container=SimpleNamespace(
                db_client=database, knowledge_retriever=None, llm_client=fake
            )
        )
        result = await orchestrator._route(
            {
                "msg_id": "msg-qa-nl-1",
                "trace_id": "trace-qa-nl-1",
                "content": "P1 且未关闭的事件有几条？",
                "venue_id": "venue-hq",
                "from_user": "user-manager",
            }
        )
        assert result is not None
        assert result["status"] == "responded"
        assert result["intent"] == "ontology_query"
        assert result["ontology_answer"]["kind"] == "query"
        assert fake.calls == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_incident_list_groups_duplicate_titles(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-qa-group.db")
    try:
        for index in range(2):
            await database.execute(
                """
                INSERT INTO scenic_incidents (incident_id, event_id, run_id, venue_id, lifecycle,
                                              priority, title, conversion_reason, converted_by,
                                              created_at, updated_at)
                VALUES (?, ?, 'run-1', 'venue-hq', 'DETECTED', 'P1', '雨后观光车异常',
                        '升级', 'system', ?, ?)
                """,
                (f"inc-group-{index}", f"EVT-GROUP-{index}", NOW, NOW),
            )
        result = await answer_ontology_question(
            database, "现在有哪些未关闭的事件？", venue_id="venue-hq"
        )
        assert result is not None
        assert result["kind"] == "incident_list"
        assert result["data"]["total"] == 2
        assert result["answer"].count("雨后观光车异常") == 1
        assert "2 个" in result["answer"]
        assert "DETECTED" not in result["answer"]
        assert "P1" not in result["answer"]
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_ontology_qa_priority_answer_is_concise_and_business_friendly(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-qa-priority.db")
    try:
        await _seed_qa_facts(database)
        result = await answer_ontology_question(
            database, "现在最紧急要处理什么？", venue_id="venue-hq"
        )
        assert result is not None
        assert result["kind"] == "priority"
        answer = result["answer"]
        assert "东门客流超过容量阈值" in answer
        assert "东门集散区" in answer
        assert "1 条告警仍未恢复" in answer
        assert "1 条审批待处理" in answer
        for raw_code in ("ACTIVE", "P1", "DETECTED", "MITIGATING", "DEF-"):
            assert raw_code not in answer
        assert result["data"]["active_alerts"] == 1
        assert result["data"]["pending_approvals"] == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_orchestrator_routes_ontology_questions_before_router(tmp_path) -> None:
    from types import SimpleNamespace

    database = await _init_db(tmp_path, "ontology-qa-route.db")
    try:
        await _seed_qa_facts(database)
        orchestrator = Orchestrator(
            container=SimpleNamespace(db_client=database, knowledge_retriever=None)
        )
        result = await orchestrator._route(
            {
                "msg_id": "msg-qa-1",
                "trace_id": "trace-qa-1",
                "content": "现在有哪些未关闭的事件？",
                "venue_id": "venue-hq",
                "from_user": "user-manager",
            }
        )
        assert result is not None
        assert result["status"] == "responded"
        assert result["intent"] == "ontology_query"
        assert "雨后观光车异常" in result["reply_text"]
        assert result["ontology_answer"]["kind"] == "incident_list"
    finally:
        await database.close()
