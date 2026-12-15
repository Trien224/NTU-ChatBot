"""Chat API endpoints for RAG-powered regulations inquiry, streaming, admin metrics, and GPA config."""
from typing import Any, AsyncGenerator, Dict, Optional, Tuple
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status as http_status
from fastapi.responses import StreamingResponse
from app.api.v1.chat_sessions import (
    ALLOWED_IMPORT_ROLES,
    MAX_IMPORT_JSON_BYTES,
    MAX_IMPORT_MESSAGE_CONTENT_LEN,
    MAX_IMPORT_MESSAGES,
    _IMPORT_MESSAGE_KEYS,
    _IMPORT_SESSION_KEYS,
    _validate_and_sanitize_import_payload,
    _verify_session_access,
    clear_all_chat_sessions,
    clear_chat_history,
    empty_trash_sessions,
    export_session_word,
    export_sessions_json,
    get_chat_history,
    import_sessions_json,
    list_chat_sessions,
    permanent_delete_chat_session,
    restore_chat_session,
    router as sessions_router,
    update_chat_session,
)
from app.api.v1.chat_student import (
    _HITL_ACTION_LABELS,
    _today_vn,
    _verify_authenticated_student_idor,
    ack_proactive_notifications_endpoint,
    clear_student_memory_endpoint,
    get_proactive_notifications_endpoint,
    get_student_memory_endpoint,
    router as student_router,
)
from app.core.logging import get_logger, request_id_ctx
from app.core.security import require_admin, resolve_student_or_admin, safe_error_detail
from app.core.telemetry import start_span
from app.db.repositories.chat_repo import chat_repo
from app.models.chat_model import (
    AdminStatsResponse,
    ChatRequest,
    ChatResponse,
    GpaConfigModel,
)
from app.services.agent.memory import extract_and_update_student_memory
from app.services.agent.orchestrator import agent_orchestrator

logger = get_logger(__name__)

router = APIRouter()


def _resolve_current_user(
    http_request: Request,
    requested_student_id: Optional[str],
    *,
    require_auth: bool = False,
) -> Tuple[Optional[str], bool]:
    """Resolve authenticated student_id and admin status from server-verified tokens."""
    return resolve_student_or_admin(
        http_request,
        requested_student_id=requested_student_id,
        require_auth=require_auth,
    )


def _build_turn_span_attrs(
    payload: ChatRequest,
    resolved_student_id: Optional[str],
    *,
    stream: bool,
) -> Dict[str, Any]:
    """Build non-sensitive root OpenTelemetry attributes for a single chat turn."""
    return {
        "request_id": request_id_ctx.get(),
        "session_id": payload.session_id,
        "student_id": resolved_student_id or "anonymous",
        "search_mode": payload.search_mode,
        "question_length": len(payload.question or ""),
        "stream": stream,
    }


async def _enforce_chat_session_ownership(
    session_id: str,
    resolved_student_id: Optional[str],
    is_admin: bool,
    *,
    channel: str,
) -> None:
    """Block anonymous or cross-student writes to an existing student-owned session."""
    existing = await chat_repo.get_session(session_id)
    if (
        existing
        and existing.student_id
        and not is_admin
        and (resolved_student_id is None or existing.student_id != resolved_student_id)
    ):
        logger.warning(
            "Cross-student or anonymous chat %s access denied for session %s",
            channel,
            session_id,
            extra={
                "stage": "authz",
                "event": "authz_session_hijack_denied",
                "status": "error",
                "meta": {
                    "session_id": session_id,
                    "is_admin": False,
                    "is_anonymous": resolved_student_id is None,
                },
            },
        )
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền gửi tin nhắn vào phiên của sinh viên khác.",
        )


@router.get(
    "/admin-stats",
    response_model=AdminStatsResponse,
    summary="Thống kê hệ thống cho Admin Dashboard",
    description="Truy xuất tổng số văn bản quy chế, tổng vector chunks, tổng sinh viên trong hệ thống và tổng số phiên hội thoại.",
)
async def get_admin_stats_endpoint(_: Dict[str, Any] = Depends(require_admin)) -> AdminStatsResponse:
    """Retrieve administrative metrics across all collections."""
    try:
        return await chat_repo.get_admin_stats()
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error fetching admin stats")
        raise HTTPException(
            status_code=http_status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=safe_error_detail("Lỗi khi lấy thống kê hệ thống từ cơ sở dữ liệu.", exc),
        ) from exc


@router.get(
    "/admin-overview-details",
    summary="Chi tiết danh sách sinh viên và phiên tư vấn gần đây cho Admin Inspection Modal",
    description="Truy xuất danh sách sinh viên đã đăng ký và các phiên tư vấn gần đây trực tiếp từ MongoDB.",
)
async def get_admin_overview_details_endpoint(
    limit: int = Query(default=50, ge=1, le=200, description="Giới hạn số bản ghi"),
    _: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Retrieve list of registered students and recent chat sessions for admin inspection."""
    try:
        return await chat_repo.get_admin_overview_details(limit=limit)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error fetching admin overview details")
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi lấy dữ liệu chi tiết quản trị.", exc),
        ) from exc


@router.post(
    "/stream",
    summary="Hỏi đáp quy chế dạng Server-Sent Events (SSE)",
    description="Stream trực tiếp câu trả lời từng token kèm sự kiện trích dẫn nguồn văn bản (sources).",
)
async def chat_stream_endpoint(
    payload: ChatRequest,
    http_request: Request,
    background_tasks: BackgroundTasks,
) -> StreamingResponse:
    """Stream response tokens using Server-Sent Events (SSE)."""
    try:
        resolved_student_id, is_admin = _resolve_current_user(http_request, payload.student_id)
        await _enforce_chat_session_ownership(
            payload.session_id,
            resolved_student_id,
            is_admin,
            channel="stream",
        )

        if resolved_student_id and not payload.session_id.startswith("temp_"):
            background_tasks.add_task(
                extract_and_update_student_memory,
                chat_repo,
                resolved_student_id,
                payload.question,
            )

        event_generator = agent_orchestrator.run_stream(
            session_id=payload.session_id,
            question=payload.question,
            top_k=payload.top_k,
            student_id=resolved_student_id,
            active_doc_ids=payload.active_doc_ids,
            search_mode=payload.search_mode,
            is_admin=is_admin,
        )
        turn_attrs = _build_turn_span_attrs(payload, resolved_student_id, stream=True)

        async def _traced_event_stream() -> AsyncGenerator[str, None]:
            with start_span("chat.stream", attributes=turn_attrs, is_root_turn=True):
                async for chunk in event_generator:
                    yield chunk

        headers = {
            "Content-Type": "text/event-stream; charset=utf-8",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }

        return StreamingResponse(
            _traced_event_stream(),
            media_type="text/event-stream",
            headers=headers,
            background=background_tasks,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error in chat stream endpoint")
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi xử lý hội thoại streaming.", exc),
        ) from exc


@router.post(
    "",
    response_model=ChatResponse,
    summary="Hỏi đáp quy chế trả lời một lần (Alias)",
    description="Alias tương thích của /api/v1/chat/message trả về đầy đủ Structured Output.",
)
@router.post(
    "/message",
    response_model=ChatResponse,
    summary="Hỏi đáp quy chế trả lời một lần (Non-streaming)",
    description="Xử lý toàn bộ quy trình RAG và trả về câu trả lời hoàn chỉnh kèm danh mục trích dẫn.",
)
async def chat_message_endpoint(
    payload: ChatRequest,
    http_request: Request,
    background_tasks: BackgroundTasks,
) -> ChatResponse:
    """Non-streaming chat endpoint returning a complete synthesized answer."""
    try:
        resolved_student_id, is_admin = _resolve_current_user(http_request, payload.student_id)
        await _enforce_chat_session_ownership(
            payload.session_id,
            resolved_student_id,
            is_admin,
            channel="message",
        )

        if resolved_student_id and not payload.session_id.startswith("temp_"):
            background_tasks.add_task(
                extract_and_update_student_memory,
                chat_repo,
                resolved_student_id,
                payload.question,
            )

        turn_attrs = _build_turn_span_attrs(payload, resolved_student_id, stream=False)
        with start_span("chat.turn", attributes=turn_attrs, is_root_turn=True):
            response = await agent_orchestrator.run(
                session_id=payload.session_id,
                question=payload.question,
                top_k=payload.top_k,
                student_id=resolved_student_id,
                active_doc_ids=payload.active_doc_ids,
                search_mode=payload.search_mode,
                is_admin=is_admin,
            )
        return response
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error in chat message endpoint")
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi xử lý hội thoại.", exc),
        ) from exc


@router.get(
    "/gpa-config",
    response_model=GpaConfigModel,
    summary="Lấy cấu hình công thức tính điểm GPA & Học bổng hiện hành",
    description="Truy xuất trọng số học phần, bảng quy đổi thang điểm 10 sang thang điểm 4 và các ngưỡng xét học bổng, cảnh báo học vụ NTU.",
)
async def get_gpa_config_endpoint() -> GpaConfigModel:
    """Fetch active GPA calculation and scholarship rules."""
    try:
        return await chat_repo.get_gpa_config()
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error retrieving GPA config")
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi lấy cấu hình công thức GPA.", exc),
        ) from exc


@router.put(
    "/gpa-config",
    response_model=GpaConfigModel,
    summary="Cập nhật và lưu công thức GPA & Học bổng mới",
    description="Cho phép Giáo vụ cập nhật trọng số điểm quá trình/kết thúc học phần, bảng quy đổi thang điểm 10 sang 4 và các điều kiện học bổng.",
)
async def update_gpa_config_endpoint(
    config: GpaConfigModel,
    _: Dict[str, Any] = Depends(require_admin),
) -> GpaConfigModel:
    """Update and persist GPA calculation and scholarship rules."""
    try:
        if config.process_weight + config.final_weight != 100:
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail=f"Tổng trọng số điểm quá trình ({config.process_weight}%) và điểm thi kết thúc ({config.final_weight}%) phải bằng 100%.",
            )
        if not config.grade_scale:
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail="Bảng quy đổi thang điểm (grade_scale) không được để trống.",
            )
        return await chat_repo.update_gpa_config(config)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error updating GPA config")
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi lưu cấu hình công thức GPA.", exc),
        ) from exc


@router.post(
    "/gpa-config/reset",
    response_model=GpaConfigModel,
    summary="Khôi phục công thức GPA về chuẩn Quy chế Đào tạo NTU",
    description="Đặt lại toàn bộ trọng số, bảng quy đổi và các mốc học bổng về giá trị mặc định của Đại học Nguyễn Trãi.",
)
async def reset_gpa_config_endpoint(_: Dict[str, Any] = Depends(require_admin)) -> GpaConfigModel:
    """Reset GPA formula to standard official NTU academic regulation."""
    try:
        return await chat_repo.reset_gpa_config()
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error resetting GPA config")
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi khôi phục công thức GPA mặc định.", exc),
        ) from exc


router.include_router(sessions_router)
router.include_router(student_router)
