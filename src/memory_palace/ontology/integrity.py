"""Invariant audit queries over the derived RDF graph."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from .schema import REPO_ROOT, ontology_version

QUERY_DIR = REPO_ROOT / "ontology" / "queries" / "invariants"

INVARIANTS: list[dict[str, str]] = [
    {
        "id": "closed_without_resolution",
        "file": "closed_without_resolution.rq",
        "title": "关闭事件缺少风险解除时间",
        "severity": "critical",
        "description": "CLOSED 的事件必须存在 resolved_at，不能跳过风险解除直接关闭。",
    },
    {
        "id": "resolved_with_unfinished_task",
        "file": "resolved_with_unfinished_task.rq",
        "title": "风险解除事件仍有未完成任务",
        "severity": "critical",
        "description": "RESOLVED / CLOSED 的事件不允许存在非 DONE 的关联任务。",
    },
    {
        "id": "adopt_without_grounded",
        "file": "adopt_without_grounded.rq",
        "title": "采纳了非 GROUNDED 的建议",
        "severity": "critical",
        "description": "ADOPT 决定必须绑定 evidence_status = GROUNDED 的建议运行。",
    },
    {
        "id": "grounded_without_citation",
        "file": "grounded_without_citation.rq",
        "title": "GROUNDED 建议没有引用",
        "severity": "high",
        "description": "证据状态为 GROUNDED 的建议运行至少应有一条引用。",
    },
    {
        "id": "triaged_without_evidence",
        "file": "triaged_without_evidence.rq",
        "title": "越过发现态却没有现场证据",
        "severity": "high",
        "description": "DETECTED 之后的事件必须已有现场证据（研判门禁）。",
    },
    {
        "id": "triaged_without_knowledge",
        "file": "triaged_without_knowledge.rq",
        "title": "越过发现态却没有知识命中",
        "severity": "high",
        "description": "DETECTED 之后的事件必须已有已核验知识命中（研判门禁）。",
    },
    {
        "id": "resolved_with_unexecuted_approval",
        "file": "resolved_with_unexecuted_approval.rq",
        "title": "解除风险时审批未执行成功",
        "severity": "critical",
        "description": "RESOLVED / CLOSED 事件的已批准审批必须 execution_status = SUCCEEDED。",
    },
]


def load_query(filename: str) -> str:
    return (QUERY_DIR / filename).read_text(encoding="utf-8")


async def run_audit(store: Any) -> dict[str, Any]:
    """Run every invariant query and return a structured violation report.

    Facts in the store are also validated against the ontology's SHACL shapes
    using an equivalent SPARQL engine (``validate_store``); the result is
    reported under the ``shacl`` key.
    """
    checks: list[dict[str, Any]] = []
    total = 0
    for invariant in INVARIANTS:
        sparql = load_query(invariant["file"])
        rows = await store.query(sparql)
        violations = [
            {key: value for key, value in row.items() if value is not None} for row in rows
        ]
        total += len(violations)
        checks.append(
            {
                "id": invariant["id"],
                "title": invariant["title"],
                "severity": invariant["severity"],
                "description": invariant["description"],
                "ok": len(violations) == 0,
                "count": len(violations),
                "violations": violations,
            }
        )
    from .shacl import validate_store

    shacl_report = await validate_store(store)
    ok = total == 0 and bool(shacl_report.get("ok"))
    return {
        "generated_at": time.time(),
        "ok": ok,
        "ontology_version": ontology_version(),
        "check_count": len(checks),
        "violation_count": total,
        "checks": checks,
        "shacl": shacl_report,
    }


async def audit_turtle(ttl: str) -> dict[str, Any]:
    """Convenience helper: load Turtle into an in-process store and audit it."""
    from .store import InMemorySparqlStore

    store = InMemorySparqlStore()
    await store.replace(ttl)
    return await run_audit(store)


def summarize_audit(report: dict[str, Any]) -> str:
    version = report.get("ontology_version")
    header = f"Ontology audit{' v' + str(version) if version else ''}"
    lines = [
        f"{header}: {'OK' if report.get('ok') else 'VIOLATIONS'} "
        f"({report.get('violation_count', 0)} across {report.get('check_count', 0)} checks)"
    ]
    for check in report.get("checks", []):
        status = "OK" if check.get("ok") else f"{check.get('count')} violation(s)"
        lines.append(f"  - [{check.get('severity')}] {check.get('id')}: {status}")
    shacl = report.get("shacl")
    if isinstance(shacl, dict):
        if shacl.get("available"):
            status = (
                "OK"
                if shacl.get("ok")
                else f"{shacl.get('violation_count', 0)} violation(s)"
            )
            lines.append(
                f"  - [shacl] {status} ({shacl.get('shape_count', 0)} shapes, "
                f"{shacl.get('property_shape_count', 0)} properties)"
            )
        else:
            lines.append(f"  - [shacl] unavailable: {shacl.get('error', 'unknown error')}")
    return "\n".join(lines)


__all__ = ["INVARIANTS", "audit_turtle", "load_query", "run_audit", "summarize_audit"]
