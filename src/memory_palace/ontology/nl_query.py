"""Open-domain natural-language Q&A grounded in ontology-constrained queries.

Flow: question -> LLM parses into query IR JSON -> IR validated against
``scenic.yaml`` + ``mapping.yaml`` -> deterministic parameterized SQL execution.
The model never emits SQL; invalid/unsupported IR simply falls back (returns
``None``) so the caller can show the capability hint or route elsewhere.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from .presentation import field_label, format_field_value
from .query_compiler import compile_query, execute_compiled
from .query_ir import (
    QueryValidationError,
    build_query_catalog,
    catalog_prompt_lines,
    validate_query_ir,
)
from .schema import ontology_version

logger = logging.getLogger(__name__)
_MAX_TEXT_ROWS = 5
_FILTER_OPS_FRIENDLY = {
    "eq": "为",
    "ne": "不是",
    "gt": "大于",
    "gte": "不少于",
    "lt": "小于",
    "lte": "不超过",
    "in": "是",
    "not_in": "不是",
    "contains": "包含",
}

_SYSTEM_PROMPT = """你是 Memory Palace OS 的受本体约束查询解析器。
只做一件事：把用户问题翻译为符合业务本体的 JSON 查询 IR。禁止输出 SQL、解释或 Markdown。

可用实体（类）及其可查询字段：
{catalog}

规则：
1. 只能使用上面列出的 class 和 field；禁止发明字段、类或表名。
2. 只输出一个 JSON 对象，不要输出任何多余文本。
3. aggregate 只能是 "list"（默认）或 "count"。
4. filters 之间是 AND 关系；op 只能是 eq、ne、in、not_in、gt、gte、lt、lte、contains。
5. 枚举字段值必须使用括号中给出的枚举值之一；数值字段可用 gt/gte/lt/lte。
6. 时间戳字段是 Unix 秒；需要“最近 N 小时”时用 time_window: {{"field":"created_at","last_hours":24}}。
7. 不确定或无法用单实体查询表达（跨实体关系、写操作、主观建议等）时，
   必须只输出 {{"unsupported": true, "reason": "简短原因"}}。
8. 示例（计数）：{{"class":"Incident","filters":[{{"field":"lifecycle","op":"ne","value":"CLOSED"}},{{"field":"priority","op":"in","value":["P0","P1"]}}],"aggregate":"count"}}
9. 示例（列表）：{{"class":"Task","filters":[{{"field":"status","op":"eq","value":"BLOCKED"}}],"aggregate":"list","fields":["description","status","created_at"],"order_by":{{"field":"created_at","direction":"desc"}},"limit":10}}
"""


def build_nl_query_prompt(
    question: str, catalog: dict[str, dict[str, Any]] | None = None
) -> tuple[str, str]:
    catalog = catalog if catalog is not None else build_query_catalog()
    catalog_text = "\n".join(catalog_prompt_lines(catalog))
    return _SYSTEM_PROMPT.format(catalog=catalog_text), question


def _extract_json(content: str) -> Any:
    text = str(content or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if fenced:
        try:
            return json.loads(fenced.group(1).strip())
        except json.JSONDecodeError:
            pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass
    return None


async def parse_question_to_ir(
    question: str,
    llm_client: Any,
    catalog: dict[str, dict[str, Any]],
    *,
    trace_id: str,
    venue_id: str,
) -> dict[str, Any] | None:
    """Ask the configured LLM client for a query IR dict; never raises on bad output."""
    system_prompt, user_prompt = build_nl_query_prompt(question, catalog)
    try:
        response = await llm_client.ask(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=0.0,
            json_mode=True,
            trace_id=trace_id,
            venue_id=venue_id,
            agent_id="OntologyQA",
            agent_name="OntologyQA_Agent",
        )
    except Exception as exc:  # model/network failure must not break the QA path
        logger.warning("ontology NL query LLM call failed: %s", type(exc).__name__)
        return None
    content = getattr(response, "content", response)
    parse_json = getattr(llm_client, "parse_json", None)
    parsed: Any = None
    if callable(parse_json):
        try:
            parsed = await parse_json(content, trace_id=trace_id)
        except Exception:
            parsed = None
    if parsed is None:
        parsed = _extract_json(str(content or ""))
    if not isinstance(parsed, dict):
        return None
    if parsed.get("unsupported"):
        return None
    if isinstance(parsed.get("query"), dict) and "class" not in parsed:
        parsed = parsed["query"]
    return parsed


def _friendly_conditions(
    normalized: dict[str, Any], info: dict[str, Any]
) -> str:
    parts: list[str] = []
    for item in normalized.get("filters") or []:
        field = item["field"]
        op = item["op"]
        range_name = info["ranges"].get(field)
        value = item["value"]
        if isinstance(value, list):
            shown = "、".join(
                format_field_value(field, element, range_name) for element in value
            )
        else:
            shown = format_field_value(field, value, range_name)
        if op == "contains":
            parts.append(f"{field_label(field)}包含“{shown}”")
        else:
            parts.append(
                f"{field_label(field)}{_FILTER_OPS_FRIENDLY.get(op, op)}“{shown}”"
            )
    time_window = normalized.get("time_window")
    if isinstance(time_window, dict):
        hours = time_window.get("last_hours")
        hours_text = int(hours) if float(hours).is_integer() else hours
        parts.append(
            f"{field_label(time_window.get('field'))}在最近 {hours_text} 小时内"
        )
    return "、".join(parts)


def _format_answer(
    normalized: dict[str, Any],
    info: dict[str, Any],
    result: dict[str, Any],
) -> str:
    condition = _friendly_conditions(normalized, info)
    condition_text = f"（{condition}）" if condition else ""
    label = info.get("label") or normalized["class"]
    if normalized["aggregate"] == "count":
        return f"符合条件的{label}{condition_text}共有 {result['total']} 条。"
    rows = result.get("rows") or []
    if not rows:
        return f"没有找到符合条件的{label}。"
    lines = [f"符合条件的{label}{condition_text}共 {len(rows)} 条："]
    for index, row in enumerate(rows[:_MAX_TEXT_ROWS], start=1):
        cells: list[str] = []
        for key, value in row.items():
            if value in (None, ""):
                continue
            if key.endswith("_id") or key in {"business_id"}:
                continue
            shown = format_field_value(key, value, info["ranges"].get(key))
            if not shown:
                continue
            cells.append(f"{field_label(key)}：{shown}")
        if not cells:
            for key, value in row.items():
                if value not in (None, ""):
                    cells.append(f"{field_label(key)}：{value}")
                    break
        if cells:
            lines.append(f"{index}. " + "；".join(cells)[:260])
    if len(rows) > _MAX_TEXT_ROWS:
        lines.append(f"（仅显示前 {_MAX_TEXT_ROWS} 条，共 {len(rows)} 条）")
    return "\n".join(lines)


async def answer_nl_query(
    database: Any,
    question: str,
    *,
    venue_id: str,
    llm_client: Any = None,
    trace_id: str = "ontology-qa",
    now: float | None = None,
) -> dict[str, Any] | None:
    """Answer one open-domain question via constrained IR + deterministic SQL.

    Returns ``None`` when no LLM client is configured, the model abstains, or
    the produced IR fails ontology/mapping validation.
    """
    if llm_client is None:
        return None
    catalog = build_query_catalog()
    if not catalog:
        return None
    raw_ir = await parse_question_to_ir(
        question, llm_client, catalog, trace_id=trace_id, venue_id=venue_id
    )
    if raw_ir is None:
        return None
    try:
        normalized = validate_query_ir(raw_ir, catalog)
    except QueryValidationError as exc:
        logger.info("ontology NL query rejected: %s", exc.problems)
        return None
    try:
        compiled = compile_query(
            normalized, venue_id=venue_id, now=now, catalog=catalog
        )
        result = await execute_compiled(database, compiled)
    except Exception as exc:
        logger.warning("ontology NL query execution failed: %s", type(exc).__name__)
        return None

    info = catalog[normalized["class"]]
    answer = _format_answer(normalized, info, result)
    as_of = now if now is not None else time.time()
    return {
        "matched": True,
        "kind": "query",
        "answer": answer,
        "grounding": {
            "concepts": [normalized["class"]],
            "definitions": [],
            "tables": [info["table"]],
            "as_of": as_of,
            "ontology_version": ontology_version(),
            "query_ir": normalized,
        },
        "data": {
            "query_ir": normalized,
            "table": info["table"],
            **result,
        },
    }


__all__ = [
    "answer_nl_query",
    "build_nl_query_prompt",
    "parse_question_to_ir",
]
