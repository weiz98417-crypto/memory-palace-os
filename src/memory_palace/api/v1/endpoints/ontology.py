"""Read-only business ontology endpoints: concepts, incident graph, audit."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from ...auth import get_request_db, require_auth, require_roles
from ...errors import api_error
from ....ontology import (
    audit_database,
    get_action,
    get_concept,
    incident_graph_from_database,
    list_actions,
    list_concepts,
    list_enums,
    ontology_meta,
    ontology_version,
    search_concepts,
)
from ....ontology.definitions import get_definition, list_definitions
from ....ontology.qa import answer_ontology_question


router = APIRouter(dependencies=[Depends(require_auth)])


class OntologyAskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)


def _ontology_llm_client(request: Request):
    container = getattr(request.app.state, "container", None)
    if container is not None:
        configured = getattr(container, "llm_client", None)
        if configured is not None:
            return configured
    return getattr(request.app.state, "llm_client", None)


@router.post("/ontology/ask")
async def ask_ontology(
    body: OntologyAskRequest,
    request: Request,
    principal: dict = Depends(require_auth),
    db=Depends(get_request_db),
) -> dict:
    """Answer a concept / definition / current-state question from the ontology layer."""
    result = await answer_ontology_question(
        db,
        body.question,
        venue_id=str(principal["venue_id"]),
        llm_client=_ontology_llm_client(request),
    )
    if result is None:
        return {
            "matched": False,
            "answer": (
                "未能从业务本体、口径或当前状态中匹配到可回答的事实。"
                "可以问“现在有哪些未关闭的事件？”“东门容量阈值是多少？”"
                "或“什么是态势告警？”。"
            ),
            "grounding": {
                "concepts": [],
                "definitions": [],
                "tables": [],
                "as_of": None,
                "ontology_version": ontology_version(),
            },
            "data": {},
        }
    return result


@router.get("/ontology/meta")
async def get_ontology_meta(
    principal: dict = Depends(require_auth),
) -> dict:
    """Return ontology version, update date, model counts and definition counts."""
    meta = ontology_meta()
    meta["definition_count"] = len(list_definitions(status=None))
    meta["published_definition_count"] = len(list_definitions())
    return meta


@router.get("/ontology/concepts")
async def list_ontology_concepts(
    q: str = Query("", max_length=120),
    principal: dict = Depends(require_auth),
) -> dict:
    """List or search the business ontology concepts (classes and enums)."""
    term = q.strip()
    concepts = search_concepts(term) if term else list_concepts()
    return {
        "concepts": concepts,
        "enums": list_enums() if not term else [],
        "count": len(concepts),
        "ontology_version": ontology_version(),
    }


@router.get("/ontology/concepts/{name}")
async def get_ontology_concept(
    name: str,
    request: Request,
    principal: dict = Depends(require_auth),
) -> dict:
    """Return one concept with attributes, outgoing and incoming relations."""
    concept = get_concept(name)
    if concept is None:
        raise api_error(
            request,
            404,
            "ONTOLOGY_CONCEPT_NOT_FOUND",
            "未找到该业务概念。",
            "检查概念名称，或先查询概念列表。",
        )
    return concept


@router.get("/ontology/definitions")
async def list_ontology_definitions(
    rule_code: str = Query("", max_length=80),
    status: str = Query("PUBLISHED", max_length=20),
    principal: dict = Depends(require_auth),
) -> dict:
    """List versioned operational definitions (口径/定义)."""
    status_filter: str | None = status.strip().upper()
    if status_filter in ("", "ALL"):
        status_filter = None
    definitions = list_definitions(
        status=status_filter, rule_code=rule_code.strip() or None
    )
    return {"definitions": definitions, "count": len(definitions)}


@router.get("/ontology/definitions/{definition_id}")
async def get_ontology_definition(
    definition_id: str,
    request: Request,
    principal: dict = Depends(require_auth),
) -> dict:
    """Return one definition including owner, status, version and effective date."""
    entry = get_definition(definition_id)
    if entry is None:
        raise api_error(
            request,
            404,
            "ONTOLOGY_DEFINITION_NOT_FOUND",
            "未找到该业务定义。",
            "检查定义编号，或先查询定义列表。",
        )
    return entry


@router.get("/ontology/actions")
async def list_ontology_actions(
    principal: dict = Depends(require_auth),
) -> dict:
    """List ontology-declared business actions with roles, preconditions and effects."""
    actions = []
    for action in list_actions():
        actions.append(
            {
                "id": action.get("id"),
                "label": action.get("label"),
                "description": action.get("description"),
                "target_class": action.get("target_class"),
                "actor_roles": action.get("actor_roles") or [],
                "precondition_count": len(action.get("preconditions") or []),
                "effect_count": len(action.get("effects") or []),
            }
        )
    return {"actions": actions, "count": len(actions)}


@router.get("/ontology/actions/{action_id}")
async def get_ontology_action(
    action_id: str,
    request: Request,
    principal: dict = Depends(require_auth),
) -> dict:
    """Return one ontology action specification (roles, preconditions, effects)."""
    action = get_action(action_id)
    if action is None:
        raise api_error(
            request,
            404,
            "ONTOLOGY_ACTION_NOT_FOUND",
            "未找到该业务动作。",
            "检查动作编号，或先查询动作列表。",
        )
    return action


@router.get("/ontology/incidents/{incident_id}/graph")
async def get_incident_graph(
    incident_id: str,
    request: Request,
    principal: dict = Depends(require_auth),
    db=Depends(get_request_db),
) -> dict:
    """Return the relation subgraph (evidence chain) around one incident."""
    row = await db.fetch_one(
        "SELECT venue_id FROM scenic_incidents WHERE incident_id = ?",
        (incident_id,),
    )
    if not row or str(row.get("venue_id")) != str(principal["venue_id"]):
        raise api_error(
            request,
            404,
            "ONTOLOGY_INCIDENT_NOT_FOUND",
            "未找到该事件。",
            "确认事件编号和当前场地。",
        )
    graph = await incident_graph_from_database(
        db, incident_id, venue_id=principal["venue_id"]
    )
    if graph is None:
        raise api_error(
            request,
            404,
            "ONTOLOGY_INCIDENT_NOT_FOUND",
            "未找到该事件。",
            "确认事件编号和当前场地。",
        )
    return graph


@router.get("/ontology/audit")
async def get_ontology_audit(
    request: Request,
    principal: dict = Depends(require_roles("admin", "manager")),
    db=Depends(get_request_db),
) -> dict:
    """Run the ontology invariant audit over the current venue's facts."""
    return await audit_database(db, venue_id=principal["venue_id"])
