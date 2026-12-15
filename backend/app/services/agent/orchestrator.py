"""Pure-Python finite-state Multi-Agent Orchestrator coordinating NTU-EduBot chat turns."""
from __future__ import annotations

import json
from typing import Any, AsyncGenerator, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.logging import get_logger, log_latency, request_id_ctx
from app.core.telemetry import set_turn_attribute
from app.models.chat_model import ChatResponse
from app.services.agent.security.guardrails import (
    check_input,
    parse_and_validate_structured_output,
    sanitize_output,
)
from app.services.agent.router import RouteDecision, classify_route
from app.services.agent.sub_agents import get_sub_agent
from app.services.agent.tools.context import ToolContext
from app.services.rag.rag_pipeline import (
    RAGPipeline,
    _format_sse_done_event,
    get_out_of_scope_reply,
    iter_word_sse_messages,
    rag_pipeline as default_rag_pipeline,
)

logger = get_logger(__name__)


class AgentState(BaseModel):
    """Explicit state object tracked through the 4-node agent orchestrator state machine."""

    session_id: str
    question: str
    top_k: int = 5
    student_id: Optional[str] = None
    active_doc_ids: List[str] = Field(default_factory=list)
    search_mode: str = "rules"
    is_admin: bool = False
    stream: bool = False

    clean_student_id: Optional[str] = None
    is_temporary: bool = True
    is_comparison: bool = False
    request_id: str = Field(default_factory=lambda: request_id_ctx.get())

    trace_steps: List[str] = Field(default_factory=list)
    blocked: bool = False
    guardrail_rule: Optional[str] = None

    route: str = "regulation_rag"
    complexity: Literal["simple", "complex"] = "simple"
    target_agent: Literal["chitchat_agent", "regulation_agent", "student_audit_agent"] = "regulation_agent"
    selected_model: str = Field(default_factory=lambda: settings.LLM_FAST_MODEL)
    skip_rag: bool = False
    allowed_tools: Tuple[str, ...] = ()
    safe_reply: Optional[str] = None
    route_decision: Optional[RouteDecision] = None

    used_fast_path: bool = False
    out_of_scope_after_rag: bool = False
    sources: List[Dict[str, Any]] = Field(default_factory=list)
    raw_answer: str = ""
    final_answer: str = ""
    can_nguoi_xu_ly: bool = False
    ly_do_chuyen_giao_vu: str = ""
    do_tin_cay: float = 1.0
    streamed_tokens_emitted: bool = False

    def build_tool_context(self) -> ToolContext:
        """Build server-verified ToolContext with student_id isolated from LLM arguments."""
        return ToolContext(
            student_id=self.clean_student_id,
            session_id=self.session_id,
            is_admin=bool(self.is_admin),
            request_id=self.request_id,
        )


class AgentOrchestrator:
    """Explicit 4-state orchestrator: input_guardrail -> route_and_select_model -> dispatch_sub_agent -> output_sanitize."""

    def __init__(self, pipeline: Optional[RAGPipeline] = None) -> None:
        self._pipeline: RAGPipeline = pipeline or default_rag_pipeline

    @staticmethod
    def _init_state(
        *,
        session_id: str,
        question: str,
        top_k: int,
        student_id: Optional[str],
        active_doc_ids: Optional[List[str]],
        search_mode: str,
        is_admin: bool,
        stream: bool,
    ) -> AgentState:
        clean_sid = student_id.strip() if student_id and student_id.strip() else None
        clean_docs = [doc_id for doc_id in (active_doc_ids or []) if doc_id and doc_id.strip()]
        is_temporary = not clean_sid or session_id.startswith("temp_")
        return AgentState(
            session_id=session_id,
            question=question,
            top_k=top_k,
            student_id=student_id,
            active_doc_ids=clean_docs,
            search_mode=search_mode,
            is_admin=bool(is_admin),
            stream=stream,
            clean_student_id=clean_sid,
            is_temporary=is_temporary,
        )

    def _step_input_guardrail(self, state: AgentState) -> bool:
        """Node 1: Validate user prompt against Regex + ML Defense-in-Depth guardrails."""
        state.trace_steps.append("input_guardrail")
        guard_res = check_input(state.question)
        if guard_res.allowed:
            return True

        state.blocked = True
        state.guardrail_rule = guard_res.matched_rule
        state.route = "guardrail_blocked"
        state.skip_rag = True
        state.raw_answer = guard_res.safe_reply or get_out_of_scope_reply(state.question)
        set_turn_attribute("route", "guardrail_blocked")
        set_turn_attribute("orchestrator.blocked", True)
        return False

    def _step_route_and_select_model(self, state: AgentState) -> RouteDecision:
        """Node 2: Classify query complexity, pick Gemini model tier, and bind Least-Privilege sub-agent."""
        state.trace_steps.append("route_and_select_model")
        decision = classify_route(state.question, has_uploaded_doc=bool(state.active_doc_ids))
        sub_agent = get_sub_agent(decision.target_agent)

        state.route_decision = decision
        state.route = decision.route
        state.complexity = decision.complexity
        state.target_agent = decision.target_agent
        state.is_comparison = decision.route == "student_doc" or bool(state.active_doc_ids)
        state.skip_rag = sub_agent.skip_rag and not state.is_comparison
        state.safe_reply = decision.safe_reply
        state.selected_model = sub_agent.select_model(decision)
        state.allowed_tools = sub_agent.get_tool_names()

        set_turn_attribute("route", state.route)
        set_turn_attribute("orchestrator.target_agent", state.target_agent)
        set_turn_attribute("orchestrator.selected_model", state.selected_model)
        set_turn_attribute("orchestrator.complexity", state.complexity)
        return decision

    async def _step_dispatch_sub_agent(self, state: AgentState) -> None:
        """Node 3 (non-streaming): Delegate execution to the bound sub-agent."""
        state.trace_steps.append("dispatch_sub_agent")
        sub_agent = get_sub_agent(state.target_agent)
        await sub_agent.execute(state, self._pipeline)

    async def _step_dispatch_sub_agent_stream(self, state: AgentState) -> AsyncGenerator[str, None]:
        """Node 3 (streaming): Delegate SSE generation to the bound sub-agent."""
        state.trace_steps.append("dispatch_sub_agent")
        sub_agent = get_sub_agent(state.target_agent)
        async for sse_frame in sub_agent.execute_stream(state, self._pipeline):
            yield sse_frame

    async def _persist_turn(self, state: AgentState, *, raise_on_error: bool) -> None:
        """Persist authenticated non-blocked conversation turn to MongoDB."""
        if state.blocked or state.is_temporary:
            return
        try:
            await self._pipeline.chat_repo.save_message(
                session_id=state.session_id,
                role="user",
                content=state.question,
                student_id=state.clean_student_id,
                active_doc_ids=state.active_doc_ids,
            )
            await self._pipeline.chat_repo.save_message(
                session_id=state.session_id,
                role="assistant",
                content=state.final_answer,
                sources=state.sources,
                student_id=state.clean_student_id,
                active_doc_ids=state.active_doc_ids,
                needs_human_review=state.can_nguoi_xu_ly,
                escalation_reason=state.ly_do_chuyen_giao_vu,
                do_tin_cay=state.do_tin_cay,
            )
        except Exception as save_err:
            logger.error("Failed to persist conversation for session %s: %s", state.session_id, save_err)
            if raise_on_error:
                raise

    async def _step_output_sanitize(
        self,
        state: AgentState,
        *,
        persist_strict: bool = True,
    ) -> None:
        """Node 4: Sanitize output, validate structured escalation fields, and persist history."""
        state.trace_steps.append("output_sanitize")
        is_non_structured_path = (
            state.blocked
            or state.used_fast_path
            or state.out_of_scope_after_rag
            or state.skip_rag
        )
        if is_non_structured_path:
            state.final_answer = sanitize_output(state.raw_answer).text
            state.can_nguoi_xu_ly = False
            state.ly_do_chuyen_giao_vu = ""
            state.do_tin_cay = 1.0
        else:
            structured = parse_and_validate_structured_output(state.raw_answer)
            state.final_answer = structured.tra_loi
            state.can_nguoi_xu_ly = structured.can_nguoi_xu_ly
            state.ly_do_chuyen_giao_vu = structured.ly_do_chuyen_giao_vu
            state.do_tin_cay = structured.do_tin_cay

        await self._persist_turn(state, raise_on_error=persist_strict)

    @staticmethod
    def _sync_log_meta(log_meta: Dict[str, Any], state: AgentState) -> None:
        log_meta["route"] = state.route
        log_meta["complexity"] = state.complexity
        log_meta["target_agent"] = state.target_agent
        log_meta["selected_model"] = state.selected_model
        log_meta["blocked"] = state.blocked
        log_meta["trace_steps"] = list(state.trace_steps)
        log_meta["allowed_tools"] = list(state.allowed_tools)

    async def run_with_state(
        self,
        *,
        session_id: str,
        question: str,
        top_k: int = 5,
        student_id: Optional[str] = None,
        active_doc_ids: Optional[List[str]] = None,
        search_mode: str = "rules",
        is_admin: bool = False,
    ) -> Tuple[ChatResponse, AgentState]:
        """Execute non-streaming state machine and return both ChatResponse and final AgentState."""
        state = self._init_state(
            session_id=session_id,
            question=question,
            top_k=top_k,
            student_id=student_id,
            active_doc_ids=active_doc_ids,
            search_mode=search_mode,
            is_admin=is_admin,
            stream=False,
        )
        async with log_latency(
            stage="orchestrator",
            event="orchestrator_run",
            meta={"stream": False, "session_id": session_id},
            logger=logger,
        ) as log_meta:
            try:
                allowed = self._step_input_guardrail(state)
                if allowed:
                    self._step_route_and_select_model(state)
                    await self._step_dispatch_sub_agent(state)
                await self._step_output_sanitize(state, persist_strict=True)
            finally:
                self._sync_log_meta(log_meta, state)

        response = ChatResponse(
            session_id=state.session_id,
            answer=state.final_answer,
            sources=state.sources,
            can_nguoi_xu_ly=state.can_nguoi_xu_ly,
            ly_do_chuyen_giao_vu=state.ly_do_chuyen_giao_vu,
            do_tin_cay=state.do_tin_cay,
        )
        return response, state

    async def run(
        self,
        *,
        session_id: str,
        question: str,
        top_k: int = 5,
        student_id: Optional[str] = None,
        active_doc_ids: Optional[List[str]] = None,
        search_mode: str = "rules",
        is_admin: bool = False,
    ) -> ChatResponse:
        """Execute non-streaming state machine and return standardized ChatResponse."""
        response, _state = await self.run_with_state(
            session_id=session_id,
            question=question,
            top_k=top_k,
            student_id=student_id,
            active_doc_ids=active_doc_ids,
            search_mode=search_mode,
            is_admin=is_admin,
        )
        return response

    async def run_stream(
        self,
        *,
        session_id: str,
        question: str,
        top_k: int = 5,
        student_id: Optional[str] = None,
        active_doc_ids: Optional[List[str]] = None,
        search_mode: str = "rules",
        is_admin: bool = False,
    ) -> AsyncGenerator[str, None]:
        """Execute streaming state machine yielding SSE events while preserving exact SSE contract."""
        state = self._init_state(
            session_id=session_id,
            question=question,
            top_k=top_k,
            student_id=student_id,
            active_doc_ids=active_doc_ids,
            search_mode=search_mode,
            is_admin=is_admin,
            stream=True,
        )
        async with log_latency(
            stage="orchestrator",
            event="orchestrator_stream",
            meta={"stream": True, "session_id": session_id},
            logger=logger,
        ) as log_meta:
            try:
                allowed = self._step_input_guardrail(state)
                if not allowed:
                    blocked_text = sanitize_output(state.raw_answer).text
                    state.raw_answer = blocked_text
                    yield "event: sources\ndata: []\n\n"
                    async for frame in iter_word_sse_messages(blocked_text):
                        state.streamed_tokens_emitted = True
                        yield frame
                    await self._step_output_sanitize(state, persist_strict=False)
                    yield _format_sse_done_event(state.session_id)
                    return

                self._step_route_and_select_model(state)
                async for frame in self._step_dispatch_sub_agent_stream(state):
                    yield frame

                await self._step_output_sanitize(state, persist_strict=False)
                if (
                    not state.streamed_tokens_emitted
                    and not state.used_fast_path
                    and not state.out_of_scope_after_rag
                    and state.final_answer
                ):
                    payload = json.dumps({"token": state.final_answer}, ensure_ascii=False)
                    yield f"event: message\ndata: {payload}\n\n"

                yield _format_sse_done_event(
                    state.session_id,
                    can_nguoi_xu_ly=state.can_nguoi_xu_ly,
                    ly_do_chuyen_giao_vu=state.ly_do_chuyen_giao_vu,
                    do_tin_cay=state.do_tin_cay,
                )
            except Exception as exc:
                logger.error(
                    "Orchestrator streaming error for session %s: %s",
                    session_id,
                    exc,
                    exc_info=True,
                )
                err_payload = json.dumps(
                    {"message": f"Đã xảy ra lỗi khi xử lý câu trả lời: {str(exc)}", "code": "STREAM_ERROR"},
                    ensure_ascii=False,
                )
                yield f"event: error\ndata: {err_payload}\n\n"
            finally:
                self._sync_log_meta(log_meta, state)


agent_orchestrator: AgentOrchestrator = AgentOrchestrator()

__all__ = [
    "AgentState",
    "AgentOrchestrator",
    "agent_orchestrator",
]
