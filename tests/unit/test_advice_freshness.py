"""Unit tests for advice confirm-time freshness and approval snapshot checks."""

import json

import pytest

from src.memory_palace.core.approval_freshness import check_approval_freshness
from src.memory_palace.scenic.advice_freshness import stale_reasons


def _request():
    return {
        "incident": {"priority": "P1"},
        "field_evidence": [{"evidence_id": "ev-1"}],
        "knowledge": {
            "sop_hits": [{"vector_doc_id": "vec-1"}],
            "experience_hits": [],
            "historical_cases": [],
        },
    }


def test_advice_fresh_when_facts_unchanged() -> None:
    assert (
        stale_reasons(
            _request(), evidence_ids=["ev-1"], hit_ids=["vec-1"], priority="P1"
        )
        == []
    )


def test_advice_stale_when_evidence_priority_or_knowledge_changed() -> None:
    assert stale_reasons(
        _request(), evidence_ids=["ev-1", "ev-2"], hit_ids=["vec-1"], priority="P1"
    ) == ["evidence changed"]
    assert stale_reasons(
        _request(), evidence_ids=["ev-1"], hit_ids=["vec-1"], priority="P2"
    ) == ["priority changed"]
    assert stale_reasons(
        _request(), evidence_ids=["ev-1"], hit_ids=["vec-1", "vec-2"], priority="P1"
    ) == ["knowledge hits changed"]


def test_advice_freshness_without_snapshot_is_skipped() -> None:
    assert stale_reasons(None, evidence_ids=["ev-1"], hit_ids=["vec-1"], priority="P1") == []


class _FakeDB:
    def __init__(self, row):
        self.row = row

    async def fetch_one(self, sql, parameters=()):
        return self.row


def _approval(status="PENDING"):
    return {
        "venue_id": "venue-hq",
        "event_id": "evt-1",
        "evidence_snapshot_json": json.dumps(
            {"task": {"id": "task-1", "event_id": "evt-1", "status": status}}
        ),
    }


@pytest.mark.asyncio
async def test_approval_freshness_ok_when_task_matches() -> None:
    db = _FakeDB(
        {"id": "task-1", "venue_id": "venue-hq", "event_id": "evt-1", "status": "PENDING"}
    )
    result = await check_approval_freshness(db, approval=_approval())
    assert result["ok"] is True
    assert result["reasons"] == []


@pytest.mark.asyncio
async def test_approval_freshness_detects_changed_or_missing_task() -> None:
    db = _FakeDB(
        {"id": "task-1", "venue_id": "venue-hq", "event_id": "evt-1", "status": "DONE"}
    )
    result = await check_approval_freshness(db, approval=_approval())
    assert result["ok"] is False
    assert any(reason.startswith("task_status_changed") for reason in result["reasons"])

    result = await check_approval_freshness(_FakeDB(None), approval=_approval())
    assert result["ok"] is False
    assert "task_missing" in result["reasons"]
