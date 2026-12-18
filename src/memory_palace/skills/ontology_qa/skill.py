"""Ontology-grounded Q&A skill for the unified assistant.

Answers questions about business concepts, operational definitions (口径) and
current business state using the business ontology + PostgreSQL facts, with
grounding metadata (concepts, definition versions, data as-of).
"""

from __future__ import annotations

from typing import Any, Dict

from ...core.skill_base import BaseAgentSkill, SkillOutput, SkillValidationError
from ...ontology.qa import answer_ontology_question
from .. import register_skill


@register_skill("ontology_qa")
class OntologyQaSkill(BaseAgentSkill):
    """Answer concept / definition / current-state questions from the business ontology."""

    def __init__(self):
        super().__init__(skill_name="OntologyQA_Agent", model_name="deepseek-flash")

    def _validate_context(self, context: Dict[str, Any]) -> None:
        if not str(context.get("raw_text") or "").strip():
            raise SkillValidationError("OntologyQA 缺少用户输入 raw_text。")
        if context.get("_database") is None:
            raise SkillValidationError("OntologyQA 缺少数据库连接。")

    async def _execute_impl(self, context: Dict[str, Any], trace_id: str) -> SkillOutput:
        llm_client = context.get("_llm_client")
        if llm_client is None:
            try:
                from ...tools.llm_wrapper import get_llm_client

                llm_client = get_llm_client()
            except Exception:
                llm_client = None
        result = await answer_ontology_question(
            context["_database"],
            str(context["raw_text"]),
            venue_id=str(context.get("venue_id") or ""),
            llm_client=llm_client,
            trace_id=trace_id,
        )
        if result is None:
            return SkillOutput(
                success=True,
                reply_text=(
                    "我可以通过业务本体回答概念、口径和当前状态问题，例如："
                    "“什么是态势告警？”“东门容量阈值是多少？”“现在有哪些未关闭的事件？”"
                ),
                structured_data={"matched": False},
                action_taken="ontology_qa_no_match",
            )
        return SkillOutput(
            success=True,
            reply_text=result["answer"],
            structured_data=result,
            action_taken="ontology_qa_answer",
        )
