"""Confirm-time revalidation of approval evidence snapshots.

An approval is requested against a snapshot of the task/event facts captured at
request time. Before a human approves and the high-risk action executes, the
snapshot must still describe the same task and event. This is the analogue of
"re-check the reason at confirm time": facts changed -> require a new request.
"""

from __future__ import annotations

import json
import time
from typing import Any


def _decode_snapshot(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


async def check_approval_freshness(db: Any, *, approval: dict[str, Any]) -> dict[str, Any]:
    """Compare the approval snapshot's task facts with the current row."""
    snapshot = _decode_snapshot(approval.get("evidence_snapshot_json"))
    task_snapshot = snapshot.get("task") if isinstance(snapshot, dict) else None
    reasons: list[str] = []
    if isinstance(task_snapshot, dict) and task_snapshot.get("id"):
        task_id = str(task_snapshot["id"])
        venue_id = str(approval.get("venue_id") or "")
        row = await db.fetch_one(
            "SELECT id, venue_id, event_id, status FROM tasks WHERE venue_id = ? AND id = ?",
            (venue_id, task_id),
        )
        if row is None:
            reasons.append("task_missing")
        else:
            if str(row.get("venue_id") or "") != venue_id:
                reasons.append("task_venue_changed")
            snapshot_event = str(task_snapshot.get("event_id") or approval.get("event_id") or "")
            if snapshot_event and str(row.get("event_id") or "") != snapshot_event:
                reasons.append("task_event_changed")
            snapshot_status = str(task_snapshot.get("status") or "").upper()
            current_status = str(row.get("status") or "").upper()
            if snapshot_status and current_status and snapshot_status != current_status:
                reasons.append(f"task_status_changed:{snapshot_status}->{current_status}")
    return {"ok": not reasons, "reasons": reasons, "checked_at": time.time()}


__all__ = ["check_approval_freshness"]
