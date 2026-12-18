"""Integration tests for ontology-constrained open-domain Q&A."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from src.memory_palace.ontology.nl_query import answer_nl_query, build_nl_query_prompt
from src.memory_palace.ontology.qa import answer_ontology_question
from tests.integration.test_ontology_export import _init_db

NOW = time.time()


class FakeIRLLM:
    def __init__(self, payload) -> None:
        self.payload = payload
        self.calls: list[dict] = []

    async def ask(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            content=json.dumps(self.payload, ensure_ascii=False),
            tokens_used=0,
            is_mock=True,
        )

    async def parse_json(self, content: str, trace_id: str = "UNKNOWN"):
        return json.loads(content)


async def _seed_query_facts(database) -> None:
    rows = [
        ("inc-p1-open", "EVT-P1-OPEN", "venue-hq", "MITIGATING", "P1", "雨后观光车异常", {}, NOW - 100),
        ("inc-p2-open", "EVT-P2-OPEN", "venue-hq", "TRIAGED", "P2", "东门客流拥堵", {}, NOW - 200),
        ("inc-p1-closed", "EVT-P1-CLOSED", "venue-hq", "CLOSED", "P1", "已关闭事件", {}, NOW - 500),
        ("inc-other-venue", "EVT-OTHER", "venue-other", "MITIGATING", "P1", "其他场地事件", {},
         NOW - 50),
    ]
    for incident_id, event_id, venue_id, lifecycle, priority, title, _, updated_at in rows:
        await database.execute(
            """
            INSERT INTO scenic_incidents (incident_id, event_id, run_id, venue_id, lifecycle, priority,
                                          title, conversion_reason, converted_by, created_at, updated_at)
            VALUES (?, ?, 'run-1', ?, ?, ?, ?, '升级', 'system', ?, ?)
            """,
            (incident_id, event_id, venue_id, lifecycle, priority, title, updated_at, updated_at),
        )
    await database.execute(
        """
        INSERT INTO tasks (id, business_id, venue_id, session_id, event_id, description, status,
                           dependencies, result_schema_json, evidence_refs_json, created_at, updated_at)
        VALUES ('task-blocked', 'TASK-BLOCKED', 'venue-hq', 'sess-1', 'EVT-P1-OPEN',
                '等待备件到货', 'BLOCKED', '[]', '{}', '[]', ?, ?)
        """,
        (NOW - 300, NOW - 300),
    )
    await database.execute(
        """
        INSERT INTO tasks (id, business_id, venue_id, session_id, event_id, description, status,
                           dependencies, result_schema_json, evidence_refs_json, created_at, updated_at)
        VALUES ('task-done', 'TASK-DONE', 'venue-hq', 'sess-1', 'EVT-P1-OPEN',
                '完成现场检查', 'DONE', '[]', '{}', '[]', ?, ?)
        """,
        (NOW - 400, NOW - 400),
    )


def test_prompt_exposes_catalog_and_ir_rules() -> None:
    system, user = build_nl_query_prompt("P1 且未关闭的事件有几条？")
    assert "Incident" in system
    assert "lifecycle(enum:" in system
    assert "禁止输出 SQL" in system
    assert "unsupported" in system
    assert user == "P1 且未关闭的事件有几条？"


@pytest.mark.asyncio
async def test_nl_query_counts_filtered_incidents_through_safe_sql(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-nl.db")
    try:
        await _seed_query_facts(database)
        fake = FakeIRLLM(
            {
                "class": "Incident",
                "filters": [
                    {"field": "lifecycle", "op": "ne", "value": "CLOSED"},
                    {"field": "priority", "op": "in", "value": ["P0", "P1"]},
                ],
                "aggregate": "count",
            }
        )
        result = await answer_nl_query(
            database,
            "P1 且未关闭的事件有几条？",
            venue_id="venue-hq",
            llm_client=fake,
        )
        assert result is not None
        assert result["kind"] == "query"
        assert result["data"]["total"] == 1  # venue-other and CLOSED excluded
        assert "1 条" in result["answer"]
        assert result["grounding"]["concepts"] == ["Incident"]
        assert result["grounding"]["tables"] == ["scenic_incidents"]
        assert result["grounding"]["ontology_version"] == "1.0.0"
        assert result["grounding"]["query_ir"]["aggregate"] == "count"
        assert len(fake.calls) == 1
        assert "禁止输出 SQL" in fake.calls[0]["system_prompt"]
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_nl_query_lists_blocked_tasks_and_honors_time_window(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-nl-list.db")
    try:
        await _seed_query_facts(database)
        fake = FakeIRLLM(
            {
                "class": "Task",
                "filters": [{"field": "status", "op": "eq", "value": "BLOCKED"}],
                "aggregate": "list",
                "fields": ["task_id", "description", "status"],
                "order_by": {"field": "created_at", "direction": "desc"},
                "limit": 5,
            }
        )
        result = await answer_nl_query(
            database,
            "有哪些被阻塞的任务？",
            venue_id="venue-hq",
            llm_client=fake,
            now=NOW,
        )
        assert result is not None
        assert result["kind"] == "query"
        assert result["data"]["total"] == 1
        assert result["data"]["rows"][0]["description"] == "等待备件到货"
        assert "等待备件到货" in result["answer"]

        recent = await answer_nl_query(
            database,
            "最近 24 小时创建的任务有几条？",
            venue_id="venue-hq",
            llm_client=FakeIRLLM(
                {
                    "class": "Task",
                    "time_window": {"field": "created_at", "last_hours": 24},
                    "aggregate": "count",
                }
            ),
            now=NOW,
        )
        assert recent is not None
        assert recent["data"]["total"] == 2
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_nl_query_rejects_invalid_or_unsupported_ir(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-nl-invalid.db")
    try:
        await _seed_query_facts(database)
        invalid_payloads = [
            {"unsupported": True, "reason": "需要跨实体关联"},
            {"class": "Incident", "filters": [{"field": "secret", "op": "eq", "value": "x"}]},
            {"class": "Definition"},
        ]
        for payload in invalid_payloads:
            fake = FakeIRLLM(payload)
            assert (
                await answer_nl_query(
                    database, "任意问题", venue_id="venue-hq", llm_client=fake
                )
                is None
            )
            assert len(fake.calls) == 1

        # A hostile string is only ever bound as a SQL parameter, never spliced into SQL.
        safe = FakeIRLLM(
            {
                "class": "Incident",
                "filters": [
                    {
                        "field": "title",
                        "op": "eq",
                        "value": "x'; DROP TABLE scenic_incidents; --",
                    }
                ],
                "aggregate": "count",
            }
        )
        result = await answer_nl_query(
            database, "标题里包含注入串的事件", venue_id="venue-hq", llm_client=safe
        )
        assert result is not None
        assert result["data"]["total"] == 0
        count_row = await database.fetch_one(
            "SELECT COUNT(*) AS total FROM scenic_incidents"
        )
        assert int(count_row["total"]) == 4
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_answer_ontology_question_uses_templates_first_then_nl(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-nl-qa.db")
    try:
        await _seed_query_facts(database)
        fake = FakeIRLLM(
            {
                "class": "Incident",
                "filters": [
                    {"field": "lifecycle", "op": "ne", "value": "CLOSED"},
                    {"field": "priority", "op": "in", "value": ["P0", "P1"]},
                ],
                "aggregate": "count",
            }
        )
        query_answer = await answer_ontology_question(
            database,
            "P1 且未关闭的事件有几条？",
            venue_id="venue-hq",
            llm_client=fake,
        )
        assert query_answer is not None
        assert query_answer["kind"] == "query"
        assert query_answer["data"]["total"] == 1
        assert len(fake.calls) == 1

        # Deterministic template still wins and never calls the model.
        template_answer = await answer_ontology_question(
            database, "现在有哪些未关闭的事件？", venue_id="venue-hq", llm_client=fake
        )
        assert template_answer is not None
        assert template_answer["kind"] == "incident_list"
        assert len(fake.calls) == 1

        # Without an LLM client filtered questions return no-match instead of a loose template answer.
        assert (
            await answer_ontology_question(
                database, "P1 且未关闭的事件有几条？", venue_id="venue-hq"
            )
            is None
        )
    finally:
        await database.close()