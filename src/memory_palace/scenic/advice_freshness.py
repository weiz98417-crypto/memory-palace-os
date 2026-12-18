"""Confirm-time freshness check for advice decisions.

The advice run stores the exact `IncidentCommandRequest` it was generated from
(evidence ids, knowledge hits, priority). Before a human ADOPTs an advice, the
current facts are compared with that snapshot; if anything changed, the advice
is stale and must be regenerated instead of silently adopted.
"""

from __future__ import annotations

from typing import Any


def stale_reasons(
    request: dict[str, Any] | None,
    *,
    evidence_ids: list[str],
    hit_ids: list[str],
    priority: str,
) -> list[str]:
    """Return the list of changed-fact reasons (empty list when fresh)."""
    if not isinstance(request, dict) or not request:
        return []
    reasons: list[str] = []
    snapshot_priority = str(((request.get("incident") or {}).get("priority")) or "")
    if snapshot_priority and snapshot_priority != str(priority or ""):
        reasons.append("priority changed")
    snapshot_evidence = sorted(
        str(item.get("evidence_id"))
        for item in (request.get("field_evidence") or [])
        if isinstance(item, dict) and item.get("evidence_id")
    )
    if snapshot_evidence != sorted(evidence_ids):
        reasons.append("evidence changed")
    snapshot_hits: set[str] = set()
    knowledge = request.get("knowledge") or {}
    for key in ("sop_hits", "experience_hits", "historical_cases"):
        for item in knowledge.get(key) or []:
            if isinstance(item, dict) and item.get("vector_doc_id"):
                snapshot_hits.add(str(item["vector_doc_id"]))
    if sorted(snapshot_hits) != sorted(hit_ids):
        reasons.append("knowledge hits changed")
    return reasons


__all__ = ["stale_reasons"]
