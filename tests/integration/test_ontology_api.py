"""API tests for the read-only ontology endpoints."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.memory_palace.api.auth import get_request_db, require_auth
from src.memory_palace.api.errors import install_error_handlers
from src.memory_palace.api.v1.endpoints import ontology as ontology_endpoint
from tests.integration.test_ontology_export import (
    _init_db,
    _seed_advice,
    _seed_decision,
    _seed_incident,
    _seed_sop,
    _seed_task_and_approval,
)


def _build_test_app(database):
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(ontology_endpoint.router, prefix="/api/v1")

    async def _principal():
        return {"user_id": "u-manager", "role": "manager", "venue_id": "venue-hq"}

    async def _db():
        return database

    app.dependency_overrides[require_auth] = _principal
    app.dependency_overrides[get_request_db] = _db
    return app


@pytest.mark.asyncio
async def test_ontology_api_concepts_graph_and_audit(tmp_path) -> None:
    database = await _init_db(tmp_path, "ontology-api.db")
    try:
        await _seed_sop(database)
        await _seed_incident(database, incident_id="inc-api-1", event_id="EVT-API-1")
        await _seed_advice(database, incident_id="inc-api-1", run_id="adv-api-1")
        await _seed_decision(
            database, event_id="EVT-API-1", run_id="adv-api-1", activity_id="act-api-1"
        )
        await _seed_task_and_approval(
            database, event_id="EVT-API-1", task_id="task-api-1", approval_id="appr-api-1"
        )

        client = TestClient(_build_test_app(database))

        response = client.get("/api/v1/ontology/meta")
        assert response.status_code == 200
        meta = response.json()
        assert meta["version"] == "1.0.0"
        assert meta["class_count"] >= 26
        assert meta["definition_count"] >= 6

        response = client.get("/api/v1/ontology/concepts", params={"q": "Incident"})
        assert response.status_code == 200
        payload = response.json()
        names = {item["name"] for item in payload["concepts"]}
        assert "Incident" in names
        assert payload["ontology_version"] == "1.0.0"

        response = client.get("/api/v1/ontology/concepts/Incident")
        assert response.status_code == 200
        detail = response.json()
        assert detail["kind"] == "class"
        assert any(rel["name"] == "hasTask" for rel in detail["relations"])

        response = client.get("/api/v1/ontology/concepts/NotAConcept")
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "ONTOLOGY_CONCEPT_NOT_FOUND"

        response = client.get("/api/v1/ontology/incidents/inc-api-1/graph")
        assert response.status_code == 200
        graph = response.json()
        assert graph["found"] is True
        assert any(node["is_root"] and node["type"] == "Incident" for node in graph["nodes"])

        response = client.get("/api/v1/ontology/incidents/inc-missing/graph")
        assert response.status_code == 404

        response = client.get("/api/v1/ontology/audit")
        assert response.status_code == 200
        report = response.json()
        assert report["ok"] is True
        assert report["violation_count"] == 0
        assert report["ontology_version"] == "1.0.0"
        assert report["shacl"]["available"] is True
        assert report["shacl"]["ok"] is True

        response = client.get("/api/v1/ontology/definitions")
        assert response.status_code == 200
        definitions = response.json()["definitions"]
        assert any(item["id"] == "DEF-ZONE-CAPACITY-EAST-GATE" for item in definitions)

        response = client.get("/api/v1/ontology/definitions/DEF-ZONE-CAPACITY-EAST-GATE")
        assert response.status_code == 200
        assert response.json()["value"] == 1200

        response = client.get("/api/v1/ontology/definitions/NO-SUCH-DEF")
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "ONTOLOGY_DEFINITION_NOT_FOUND"

        response = client.get("/api/v1/ontology/actions")
        assert response.status_code == 200
        actions = response.json()["actions"]
        assert any(item["id"] == "CLOSE_INCIDENT" for item in actions)

        response = client.get("/api/v1/ontology/actions/CLOSE_INCIDENT")
        assert response.status_code == 200
        action = response.json()
        assert action["target_class"] == "Incident"
        assert action["actor_roles"] == ["manager", "admin"]
        assert any(item["id"] == "incident_resolved" for item in action["preconditions"])

        response = client.get("/api/v1/ontology/actions/NO_SUCH_ACTION")
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "ONTOLOGY_ACTION_NOT_FOUND"

        # Open-domain NL query: with a configured LLM fake the constrained query executes safely.
        import json
        from types import SimpleNamespace

        class _FakeLLM:
            async def ask(self, **kwargs):
                return SimpleNamespace(
                    content=json.dumps(
                        {
                            "class": "Incident",
                            "filters": [{"field": "priority", "op": "eq", "value": "P1"}],
                            "aggregate": "count",
                        }
                    ),
                    tokens_used=0,
                )

            async def parse_json(self, content, trace_id="UNKNOWN"):
                return json.loads(content)

        client.app.state.llm_client = _FakeLLM()
        response = client.post(
            "/api/v1/ontology/ask", json={"question": "P1 事件有几条？"}
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["kind"] == "query"
        assert payload["data"]["total"] == 1
        assert payload["grounding"]["query_ir"]["class"] == "Incident"

        response = client.post(
            "/api/v1/ontology/ask", json={"question": "东门容量阈值是多少？"}
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["matched"] is True
        assert payload["kind"] == "definition"
        assert "1200" in payload["answer"]

        response = client.post(
            "/api/v1/ontology/ask", json={"question": "关闭事件需要什么条件？"}
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["matched"] is True
        assert payload["kind"] == "action"
        assert payload["data"]["action"]["id"] == "CLOSE_INCIDENT"
        assert "风险解除" in payload["answer"]
        assert "值班经理" in payload["answer"]
        assert "CLOSE_INCIDENT" not in payload["answer"]
    finally:
        await database.close()
