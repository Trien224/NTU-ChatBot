"""Specialized Least-Privilege sub-agents for NTU-EduBot's Multi-Agent Orchestrator."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, AsyncGenerator, Dict, List, Literal, Optional, Tuple

from google.genai import types

from app.core.config import settings
from app.core.logging import get_logger
from app.services.agent.security.guardrails import sanitize_output
from app.services.agent.router import RouteDecision
from app.services.agent.tools.registry import get_gemini_tools

if TYPE_CHECKING:
    from app.services.agent.orchestrator import AgentState
    from app.services.rag.rag_pipeline import RAGPipeline

logger = get_logger(__name__)


class BaseSubAgent:
    """Base contract for domain-specialized sub-agents with Least-Privilege tool scoping."""

    name: str = "base_agent"
    description: str = ""
    allowed_tools: Tuple[str, ...] = ()
    skip_rag: bool = False
    default_model_tier: Literal["fast", "dynamic", "strong"] = "dynamic"

    def get_tool_names(self) -> Tuple[str, ...]:
        """Return the immutable tuple of tool names permitted for this sub-agent."""
        return self.allowed_tools

    def get_gemini_tools(self) -> List[types.Tool]:
        """Build filtered Gemini Tool declarations restricted strictly to allowed_tools."""
        return get_gemini_tools(allowed_tools=self.allowed_tools)

    def select_model(self, decision: RouteDecision) -> str:
        """Resolve which Gemini model tier this sub-agent should execute with."""
        if self.default_model_tier == "fast":
            return settings.LLM_FAST_MODEL
        if self.default_model_tier == "strong":
            return settings.LLM_STRONG_MODEL
        return decision.selected_model or settings.LLM_FAST_MODEL

    async def execute(self, state: "AgentState", pipeline: "RAGPipeline") -> None:
        """Execute non-streaming logic for this sub-agent and populate state."""
        raise NotImplementedError

    async def execute_stream(
        self,
        state: "AgentState",
        pipeline: "RAGPipeline",
    ) -> AsyncGenerator[str, None]:
        """Execute streaming logic yielding SSE sources and message frames."""
        raise NotImplementedError
        if False:  # pragma: no cover - keeps mypy/type-checkers happy for AsyncGenerator
            yield ""


class ChitchatSubAgent(BaseSubAgent):
    """Handles greetings, thanks, bot identity, UI help, and out-of-scope queries with 0 tools."""

    name: str = "chitchat_agent"
    description: str = (
        "Xử lý chào hỏi, cảm ơn, giới thiệu bot, hướng dẫn thao tác giao diện và từ chối ngoài phạm vi."
    )
    allowed_tools: Tuple[str, ...] = ()
    skip_rag: bool = True
    default_model_tier: Literal["fast", "dynamic", "strong"] = "fast"

    async def execute(self, state: "AgentState", pipeline: "RAGPipeline") -> None:
        reply_text, sources = await pipeline._resolve_fast_path_reply(
            route=state.route,
            question=state.question,
            safe_reply=state.safe_reply,
            current_student_id=state.clean_student_id,
            session_id=state.session_id,
        )
        state.sources = sources
        state.raw_answer = reply_text
        state.used_fast_path = True

    async def execute_stream(
        self,
        state: "AgentState",
        pipeline: "RAGPipeline",
    ) -> AsyncGenerator[str, None]:
        from app.services.rag.rag_pipeline import iter_word_sse_messages

        reply_text, sources = await pipeline._resolve_fast_path_reply(
            route=state.route,
            question=state.question,
            safe_reply=state.safe_reply,
            current_student_id=state.clean_student_id,
            session_id=state.session_id,
        )
        clean_reply = sanitize_output(reply_text).text
        state.sources = sources
        state.raw_answer = clean_reply
        state.used_fast_path = True

        yield f"event: sources\ndata: {json.dumps(sources, ensure_ascii=False)}\n\n"
        async for frame in iter_word_sse_messages(clean_reply):
            state.streamed_tokens_emitted = True
            yield frame


class _BaseRagSubAgent(BaseSubAgent):
    """Shared RAG retrieval + Least-Privilege LLM execution flow for academic sub-agents."""

    async def _prepare_turn_context(
        self,
        state: "AgentState",
        pipeline: "RAGPipeline",
    ) -> Optional[Tuple[List[Any], str, List[Dict[str, Any]]]]:
        """Resolve intro shortcut, retrieval context, or post-retrieval out-of-scope verdict."""
        from app.services.rag.rag_pipeline import get_out_of_scope_reply

        if self.name == "regulation_agent" and pipeline.is_ntu_intro_query(
            state.question,
            is_comparison=state.is_comparison,
        ):
            reply_text, sources = await pipeline._resolve_ntu_intro_reply(state.question)
            state.sources = sources
            state.raw_answer = reply_text
            state.used_fast_path = True
            return None

        history, context_str, sources = await pipeline._prepare_rag_context(
            session_id=state.session_id,
            question=state.question,
            top_k=state.top_k,
            current_student_id=state.clean_student_id,
            clean_active_doc_ids=state.active_doc_ids,
            search_mode=state.search_mode,
            is_comparison=state.is_comparison,
            is_temporary=state.is_temporary,
        )

        is_three_pillar = "[PHẦN A" in context_str
        if not is_three_pillar and (not sources or not context_str.strip()):
            action, payload_text = await pipeline._resolve_empty_retrieval_action(
                question=state.question,
                current_student_id=state.clean_student_id,
                is_temporary=state.is_temporary,
            )
            if action == "passthrough":
                state.sources = []
                return history, payload_text, []
            state.sources = []
            state.raw_answer = payload_text
            state.out_of_scope_after_rag = True
            return None

        state.sources = sources
        return history, context_str, sources

    async def execute(self, state: "AgentState", pipeline: "RAGPipeline") -> None:
        prepared = await self._prepare_turn_context(state, pipeline)
        if prepared is None:
            return
        history, context_str, _sources = prepared
        state.raw_answer = await pipeline._call_llm_answer(
            prompt=state.question,
            context=context_str,
            history=history,
            tool_context=state.build_tool_context(),
            model_name=state.selected_model,
            allowed_tools=self.allowed_tools,
            structured_output=True,
        )

    async def execute_stream(
        self,
        state: "AgentState",
        pipeline: "RAGPipeline",
    ) -> AsyncGenerator[str, None]:
        from app.services.rag.rag_pipeline import iter_sanitized_sse_messages, iter_word_sse_messages

        prepared = await self._prepare_turn_context(state, pipeline)
        if prepared is None:
            yield f"event: sources\ndata: {json.dumps(state.sources, ensure_ascii=False)}\n\n"
            async for frame in iter_word_sse_messages(state.raw_answer):
                state.streamed_tokens_emitted = True
                yield frame
            return

        history, context_str, sources = prepared
        yield f"event: sources\ndata: {json.dumps(sources, ensure_ascii=False)}\n\n"

        accumulator: List[str] = []
        async for frame in iter_sanitized_sse_messages(
            pipeline._call_llm_stream(
                prompt=state.question,
                context=context_str,
                history=history,
                tool_context=state.build_tool_context(),
                model_name=state.selected_model,
                allowed_tools=self.allowed_tools,
            ),
            accumulator,
        ):
            state.streamed_tokens_emitted = True
            yield frame

        state.raw_answer = sanitize_output("".join(accumulator)).text.strip()


class RegulationSubAgent(_BaseRagSubAgent):
    """Handles academic regulation queries using fast or strong model without student file tools."""

    name: str = "regulation_agent"
    description: str = (
        "Tra cứu quy chế đào tạo, học bổng, cảnh báo học vụ, ĐATN, DLib, GPA "
        "và chuyển yêu cầu giáo vụ (không được phép truy cập tệp riêng sinh viên)."
    )
    allowed_tools: Tuple[str, ...] = (
        "tra_quy_che",
        "tra_cuu_cau_hinh_gpa",
        "gui_yeu_cau_giao_vu",
        "xuat_file_word",
    )
    skip_rag: bool = False
    default_model_tier: Literal["fast", "dynamic", "strong"] = "dynamic"


class StudentAuditSubAgent(_BaseRagSubAgent):
    """Handles 3-pillar student document audits, cross-checks, GPA validation, and Word export."""

    name: str = "student_audit_agent"
    description: str = (
        "Đối chiếu 3 trụ cột (tài liệu sinh viên OCR/Word, quy chế NTU, thang GPA) "
        "và xuất báo cáo học vụ bằng model mạnh."
    )
    allowed_tools: Tuple[str, ...] = (
        "doc_file_sinh_vien",
        "tra_quy_che",
        "tra_cuu_cau_hinh_gpa",
        "xuat_file_word",
        "gui_yeu_cau_giao_vu",
    )
    skip_rag: bool = False
    default_model_tier: Literal["fast", "dynamic", "strong"] = "strong"


chitchat_agent: ChitchatSubAgent = ChitchatSubAgent()
regulation_agent: RegulationSubAgent = RegulationSubAgent()
student_audit_agent: StudentAuditSubAgent = StudentAuditSubAgent()

SUB_AGENTS: Dict[str, BaseSubAgent] = {
    chitchat_agent.name: chitchat_agent,
    regulation_agent.name: regulation_agent,
    student_audit_agent.name: student_audit_agent,
}


def get_sub_agent(name: str) -> BaseSubAgent:
    """Resolve specialized sub-agent by identifier, defaulting safely to regulation_agent."""
    return SUB_AGENTS.get(name, regulation_agent)


__all__ = [
    "BaseSubAgent",
    "ChitchatSubAgent",
    "RegulationSubAgent",
    "StudentAuditSubAgent",
    "chitchat_agent",
    "regulation_agent",
    "student_audit_agent",
    "SUB_AGENTS",
    "get_sub_agent",
]
