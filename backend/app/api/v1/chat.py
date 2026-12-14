"""Chat API endpoints for RAG-powered regulations inquiry, memory, and session history."""
import asyncio
from datetime import date, datetime, timedelta, timezone
import html
import json
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple
from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query, Request, Response, status as http_status
from fastapi.responses import StreamingResponse
from app.core.logging import get_logger, request_id_ctx
from app.core.security import (
    get_current_student,
    is_admin_request,
    require_admin,
    resolve_student_or_admin,
    safe_error_detail,
    sanitize_content_disposition_filename,
)
from app.core.telemetry import start_span
from app.db.repositories.chat_repo import chat_repo
from app.models.chat_model import (
    AdminStatsResponse,
    ChatHistoryResponse,
    ChatRequest,
    ChatResponse,
    GpaConfigModel,
    NotificationAckRequest,
    NotificationAckResponse,
    ProactiveAlertItem,
    ProactiveNotificationsResponse,
    SessionListResponse,
    SessionMetadata,
    SessionUpdateRequest,
    StudentMemoryClearResponse,
    StudentMemoryResponse,
)
from app.services.agent.memory import (
    extract_and_update_student_memory,
    has_meaningful_memory,
    serialize_memory_profile,
)
from app.services.agent.orchestrator import agent_orchestrator
from app.services.rag.rag_pipeline import rag_pipeline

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


def _verify_authenticated_student_idor(
    student_payload: Dict[str, Any],
    requested_student_id: Optional[str],
    endpoint_name: str,
) -> str:
    """Extract authenticated student_id from HMAC token and reject cross-student MSSV spoofing (403)."""
    auth_student_id = str(student_payload.get("sub") or "").strip()
    clean_requested = requested_student_id.strip() if isinstance(requested_student_id, str) and requested_student_id.strip() else None
    if clean_requested and clean_requested != auth_student_id:
        logger.warning(
            "Cross-student access blocked on %s (token=%s, requested=%s)",
            endpoint_name,
            auth_student_id,
            clean_requested,
            extra={
                "stage": "authz",
                "event": "authz_student_idor_denied",
                "status": "error",
                "meta": {
                    "endpoint": endpoint_name,
                    "token_student_id": auth_student_id,
                    "requested_student_id": clean_requested,
                },
            },
        )
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="Không được phép truy cập hoặc chỉnh sửa dữ liệu của sinh viên khác.",
        )
    return auth_student_id


def _today_vn() -> date:
    """Return current calendar date in Vietnam timezone (UTC+7)."""
    return datetime.now(timezone(timedelta(hours=7))).date()


async def _verify_session_access(
    request: Request,
    session_id: str,
    student_id: Optional[str],
    require_exists: bool = True,
) -> Optional[SessionMetadata]:
    """Enforce signed-token authentication, session existence, and ownership checks."""
    verified_sid, is_admin = resolve_student_or_admin(
        request,
        requested_student_id=student_id,
        require_auth=True,
    )

    sess = await chat_repo.get_session(session_id)
    if not sess:
        if require_exists:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy phiên trò chuyện {session_id}.",
            )
        return None

    if is_admin:
        return sess

    if sess.student_id != verified_sid:
        logger.warning(
            "Cross-student session access denied for session %s",
            session_id,
            extra={
                "stage": "authz",
                "event": "authz_session_access_denied",
                "status": "error",
                "meta": {
                    "session_id": session_id,
                    "verified_student_id": verified_sid,
                },
            },
        )
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền truy cập phiên trò chuyện của sinh viên khác.",
        )
    return sess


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


@router.get(
    "/sessions/export-json",
    summary="Xuất toàn bộ lịch sử phiên và tin nhắn của sinh viên thành file JSON Backup",
    description="Nhận MSSV (student_id) và xuất toàn bộ lịch sử phiên kèm tin nhắn ra file tải về NTU_Backup_{student_id}.json.",
)
async def export_sessions_json(
    request: Request,
    student_id: str = Query("all", description="Mã số sinh viên (MSSV) cần trích xuất backup, hoặc 'all' (chỉ Admin)"),
) -> Response:
    """Export complete sessions and messages into a downloadable JSON file."""
    try:
        clean_sid = student_id.strip() if student_id and student_id.strip() else "all"
        if clean_sid.lower() == "all":
            _, is_admin = resolve_student_or_admin(request, requested_student_id=None, require_auth=True)
            if not is_admin:
                raise HTTPException(
                    status_code=http_status.HTTP_403_FORBIDDEN,
                    detail="Chỉ Giáo vụ mới có quyền xuất dữ liệu sao lưu toàn hệ thống.",
                )
            export_sid: Optional[str] = None
        else:
            verified_sid, is_admin = resolve_student_or_admin(
                request,
                requested_student_id=clean_sid,
                require_auth=True,
            )
            export_sid = clean_sid if is_admin else verified_sid

        backup_data = await chat_repo.export_student_data(student_id=export_sid)
        json_bytes = json.dumps(backup_data, ensure_ascii=False, indent=2).encode("utf-8")
        safe_stem = sanitize_content_disposition_filename(clean_sid, fallback="backup")
        filename = f"NTU_Backup_{safe_stem}.json"

        return Response(
            content=json_bytes,
            media_type="application/json; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Content-Type": "application/json; charset=utf-8",
            },
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error exporting sessions JSON")
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi xuất dữ liệu JSON Backup.", exc),
        ) from exc


MAX_IMPORT_JSON_BYTES: int = 2 * 1024 * 1024  # 2 MB
MAX_IMPORT_MESSAGES: int = 500
MAX_IMPORT_MESSAGE_CONTENT_LEN: int = 20_000
ALLOWED_IMPORT_ROLES: frozenset[str] = frozenset({"user", "assistant"})

_IMPORT_SESSION_KEYS = frozenset(
    {
        "session_id",
        "title",
        "is_pinned",
        "created_at",
        "updated_at",
        "is_deleted",
        "deleted_at",
        "message_count",
    }
)
_IMPORT_MESSAGE_KEYS = frozenset(
    {
        "session_id",
        "role",
        "content",
        "timestamp",
        "sources",
        "needs_human_review",
        "escalation_reason",
        "do_tin_cay",
    }
)


def _validate_and_sanitize_import_payload(data: Any) -> Dict[str, List[Dict[str, Any]]]:
    """Strictly validate imported JSON backup schema and strip untrusted identity fields."""
    if not data or not isinstance(data, dict):
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail="Cấu trúc tệp sao lưu JSON phải là một đối tượng JSON hợp lệ (dict).",
        )

    raw_sessions = data.get("sessions", [])
    raw_messages = data.get("messages", [])
    if not isinstance(raw_sessions, list) or not isinstance(raw_messages, list):
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail="Trường 'sessions' và 'messages' trong JSON sao lưu phải là danh sách hợp lệ.",
        )

    if len(raw_messages) > MAX_IMPORT_MESSAGES:
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail=f"Số lượng tin nhắn khôi phục ({len(raw_messages)}) vượt quá giới hạn tối đa {MAX_IMPORT_MESSAGES} tin nhắn.",
        )

    sanitized_sessions: List[Dict[str, Any]] = []
    for item in raw_sessions:
        if not isinstance(item, dict):
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail="Mỗi phần tử trong 'sessions' phải là một đối tượng JSON hợp lệ.",
            )
        raw_sid = item.get("session_id")
        if not isinstance(raw_sid, str) or not raw_sid.strip() or len(raw_sid.strip()) > 128:
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail="Mỗi session trong 'sessions' phải có 'session_id' dạng chuỗi hợp lệ (<= 128 ký tự).",
            )
        clean_sess = {k: item[k] for k in _IMPORT_SESSION_KEYS if k in item}
        clean_sess["session_id"] = raw_sid.strip()
        sanitized_sessions.append(clean_sess)

    sanitized_messages: List[Dict[str, Any]] = []
    for item in raw_messages:
        if not isinstance(item, dict):
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail="Mỗi phần tử trong 'messages' phải là một đối tượng JSON hợp lệ.",
            )
        raw_sid = item.get("session_id")
        if not isinstance(raw_sid, str) or not raw_sid.strip() or len(raw_sid.strip()) > 128:
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail="Mỗi tin nhắn trong 'messages' phải có 'session_id' hợp lệ (<= 128 ký tự).",
            )
        role_val = item.get("role")
        if not isinstance(role_val, str) or role_val not in ALLOWED_IMPORT_ROLES:
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail="Trường 'role' của mỗi tin nhắn chỉ được phép là 'user' hoặc 'assistant'.",
            )
        content_val = item.get("content")
        if not isinstance(content_val, str) or len(content_val) > MAX_IMPORT_MESSAGE_CONTENT_LEN:
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail=f"Nội dung tin nhắn phải là chuỗi và tối đa {MAX_IMPORT_MESSAGE_CONTENT_LEN} ký tự.",
            )
        clean_msg = {k: item[k] for k in _IMPORT_MESSAGE_KEYS if k in item}
        clean_msg["session_id"] = raw_sid.strip()
        sanitized_messages.append(clean_msg)

    return {
        "sessions": sanitized_sessions,
        "messages": sanitized_messages,
    }


@router.post(
    "/sessions/import-json",
    summary="Nhập và khôi phục dữ liệu lịch sử từ file JSON Backup",
    description="Khôi phục toàn bộ phiên và tin nhắn từ tệp sao lưu JSON hoặc payload JSON vào MongoDB.",
)
async def import_sessions_json(request: Request) -> Dict[str, Any]:
    """Import sessions and messages from backup file or JSON payload with size & schema validation."""
    try:
        verified_sid, is_admin = resolve_student_or_admin(
            request,
            requested_student_id=None,
            require_auth=True,
        )

        # Always bind ownership to the authenticated session (ignore student_id inside payload)
        if not is_admin:
            effective_sid: Optional[str] = verified_sid
        else:
            q_sid = request.query_params.get("student_id")
            effective_sid = q_sid.strip() if isinstance(q_sid, str) and q_sid.strip() else None

        content_length_raw = request.headers.get("content-length", "").strip()
        if content_length_raw.isdigit() and int(content_length_raw) > MAX_IMPORT_JSON_BYTES:
            raise HTTPException(
                status_code=http_status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Dung lượng dữ liệu sao lưu vượt quá giới hạn tối đa 2 MB.",
            )

        data: Any = None
        content_type = request.headers.get("content-type", "").lower()

        if "multipart/form-data" in content_type:
            form = await request.form()
            file_obj = form.get("file")
            if file_obj and hasattr(file_obj, "read"):
                chunks: List[bytes] = []
                total_bytes = 0
                while True:
                    chunk = await file_obj.read(256 * 1024)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > MAX_IMPORT_JSON_BYTES:
                        raise HTTPException(
                            status_code=http_status.HTTP_413_CONTENT_TOO_LARGE,
                            detail="Tệp JSON sao lưu vượt quá giới hạn tối đa 2 MB.",
                        )
                    chunks.append(chunk)
                raw_bytes = b"".join(chunks)
                if raw_bytes:
                    data = json.loads(raw_bytes.decode("utf-8"))
        else:
            body_chunks: List[bytes] = []
            total_bytes = 0
            async for chunk in request.stream():
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > MAX_IMPORT_JSON_BYTES:
                    raise HTTPException(
                        status_code=http_status.HTTP_413_CONTENT_TOO_LARGE,
                        detail="Payload JSON sao lưu vượt quá giới hạn tối đa 2 MB.",
                    )
                body_chunks.append(chunk)
            body_bytes = b"".join(body_chunks)
            if body_bytes:
                parsed = json.loads(body_bytes.decode("utf-8"))
                if isinstance(parsed, dict) and "payload" in parsed:
                    data = parsed.get("payload")
                elif isinstance(parsed, dict) and "backup_data" in parsed:
                    data = parsed.get("backup_data")
                else:
                    data = parsed

        if not data:
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail="Vui lòng cung cấp tệp JSON sao lưu (.json) hoặc payload JSON.",
            )

        sanitized_backup = _validate_and_sanitize_import_payload(data)

        result = await chat_repo.import_student_data(
            backup_data=sanitized_backup,
            student_id=effective_sid,
            is_admin=is_admin,
        )
        return result
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail="Tệp sao lưu không đúng định dạng JSON UTF-8 hợp lệ.",
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error importing sessions JSON")
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi khôi phục dữ liệu từ file sao lưu.", exc),
        ) from exc


@router.get(
    "/sessions",
    response_model=SessionListResponse,
    summary="Lấy danh sách các cuộc trò chuyện",
    description="Truy xuất danh sách lịch sử hội thoại, hỗ trợ phân loại theo trạng thái (active, trash, all) và lọc theo student_id.",
)
async def list_chat_sessions(
    request: Request,
    limit: int = 50,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên để lọc lịch sử riêng"),
    status: str = Query("active", pattern="^(active|trash|all)$", description="Trạng thái phiên: active (mặc định), trash (Thùng rác), all (Tất cả)"),
) -> SessionListResponse:
    """Retrieve chat sessions scoped strictly to the authenticated student (or filtered by Admin)."""
    verified_sid, is_admin = resolve_student_or_admin(
        request,
        requested_student_id=student_id,
        require_auth=True,
    )
    effective_sid = (
        student_id.strip() if is_admin and student_id and student_id.strip() else verified_sid
    )
    try:
        sessions = await chat_repo.list_sessions(limit=limit, student_id=effective_sid, status=status)
        return SessionListResponse(total_sessions=len(sessions), sessions=sessions)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error listing chat sessions")
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi lấy danh sách cuộc trò chuyện.", exc),
        ) from exc


@router.patch(
    "/sessions/{session_id}",
    response_model=SessionMetadata,
    summary="Đổi tên hoặc ghim/bỏ ghim cuộc trò chuyện",
    description="Cập nhật tiêu đề hiển thị hoặc trạng thái Ghim của một phiên chat cụ thể.",
)
async def update_chat_session(
    session_id: str,
    body: SessionUpdateRequest,
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên sở hữu phiên"),
) -> SessionMetadata:
    """Update title or pinned status of a session."""
    try:
        await _verify_session_access(request, session_id=session_id, student_id=student_id, require_exists=True)
        updated = await chat_repo.update_session(
            session_id=session_id,
            title=body.title,
            is_pinned=body.is_pinned,
        )
        if not updated:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy phiên trò chuyện {session_id}.",
            )
        return updated
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error updating session %s", session_id)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi cập nhật phiên trò chuyện.", exc),
        ) from exc


@router.get(
    "/sessions/{session_id}/export-word",
    summary="Xuất toàn bộ nội dung cuộc trò chuyện thành file Word (.doc)",
    description="Tạo và tải về file Microsoft Word (.doc) chứa toàn bộ câu hỏi, câu trả lời và bảng trích dẫn căn cứ pháp lý.",
)
async def export_session_word(
    session_id: str,
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên sở hữu phiên"),
) -> Response:
    """Export complete session conversation into standard Microsoft Word (.doc) document."""
    try:
        session_info = await _verify_session_access(request, session_id=session_id, student_id=student_id, require_exists=True)
        messages = await chat_repo.get_history(session_id=session_id, limit=200)
        session_title = session_info.title if session_info else "Tư vấn Quy chế Học vụ NTU"
        created_time = session_info.created_at.strftime("%d/%m/%Y %H:%M") if session_info else "Hôm nay"

        # Build Q&A HTML content
        qa_html_parts = []
        turn_index = 1
        i = 0
        while i < len(messages):
            msg = messages[i]
            if msg.role == "user":
                q_text = html.escape(msg.content).replace("\n", "<br>")
                q_time = msg.timestamp.strftime("%H:%M - %d/%m/%Y")

                # Find matching assistant reply if available
                a_text = ""
                a_sources = []
                if i + 1 < len(messages) and messages[i + 1].role == "assistant":
                    a_msg = messages[i + 1]
                    a_text = html.escape(a_msg.content).replace("\n", "<br>")
                    a_sources = a_msg.sources or []
                    i += 1  # Skip paired assistant message
                else:
                    a_text = "<em>(Đang chờ phản hồi...)</em>"

                # Build citations table if sources exist
                sources_table_html = ""
                if a_sources:
                    rows_html = []
                    for s_idx, s in enumerate(a_sources, start=1):
                        doc_t = html.escape(str(s.get("title") or s.get("doc_title") or "Quy chế Đào tạo NTU"))
                        art = html.escape(str(s.get("article") or "-"))
                        clause = html.escape(str(s.get("clause") or "-"))
                        score_val = s.get("score")
                        score_pct = f"{round(float(score_val) * 100, 1)}%" if score_val else "Cao"
                        rows_html.append(
                            f"<tr>"
                            f"<td align='center'>{s_idx}</td>"
                            f"<td><strong>{art}</strong> ({clause})</td>"
                            f"<td>{doc_t}</td>"
                            f"<td align='center'>{score_pct}</td>"
                            f"</tr>"
                        )

                    sources_table_html = (
                        f"<div style='margin-top:10px; font-weight:bold; color:#1e3a8a;'>📚 Căn cứ pháp lý trích dẫn:</div>"
                        f"<table class='sources-table'>"
                        f"<thead><tr>"
                        f"<th width='6%'>STT</th>"
                        f"<th width='34%'>Điều / Khoản</th>"
                        f"<th width='45%'>Văn bản Quy chế</th>"
                        f"<th width='15%'>Độ tin cậy</th>"
                        f"</tr></thead>"
                        f"<tbody>{''.join(rows_html)}</tbody>"
                        f"</table>"
                    )

                qa_html_parts.append(
                    f"<div class='qa-turn'>"
                    f"<div class='question-title'>Câu hỏi #{turn_index} <span style='font-size:10pt; font-weight:normal; color:#64748b;'>({q_time})</span>:</div>"
                    f"<div class='question-content'>{q_text}</div>"
                    f"<div class='answer-title'>🤖 Trả lời từ NTU EduBot:</div>"
                    f"<div class='answer-content'>{a_text}</div>"
                    f"{sources_table_html}"
                    f"</div>"
                )
                turn_index += 1
            i += 1

        if not qa_html_parts:
            qa_html_parts.append("<p style='text-align:center; font-style:italic;'>Phiên hội thoại này chưa có tin nhắn nào được ghi nhận.</p>")

        word_document_content = f"""<html xmlns:o='urn:schemas-microsoft-com:office:office' xmlns:w='urn:schemas-microsoft-com:office:word' xmlns='http://www.w3.org/TR/REC-html40'>
<head>
<meta charset='utf-8'>
<title>NTU EduBot - Biên bản tư vấn học vụ</title>
<!--[if gte mso 9]>
<xml>
<w:WordDocument>
<w:View>Print</w:View>
<w:Zoom>100</w:Zoom>
<w:DoNotOptimizeForBrowser/>
</w:WordDocument>
</xml>
<![endif]-->
<style>
@page {{
    size: 21.0cm 29.7cm; /* A4 size */
    margin: 2.0cm 2.0cm 2.0cm 2.5cm;
    mso-page-orientation: portrait;
}}
body {{
    font-family: 'Times New Roman', Times, serif;
    font-size: 13pt;
    line-height: 1.45;
    color: #0f172a;
}}
.header-table {{ width: 100%; border: none; margin-bottom: 20px; }}
.header-table td {{ border: none; vertical-align: top; text-align: center; font-size: 11.5pt; }}
.motto {{ font-weight: bold; text-transform: uppercase; font-size: 11pt; }}
.sub-motto {{ font-style: italic; font-weight: bold; font-size: 11pt; }}
.hr-line {{ width: 140px; height: 1.5px; background-color: #000; margin: 4px auto; }}
.doc-title {{ font-size: 16pt; font-weight: bold; text-align: center; color: #1e3a8a; margin: 25px 0 6px 0; text-transform: uppercase; }}
.doc-subtitle {{ font-size: 12pt; font-style: italic; text-align: center; margin-bottom: 25px; color: #475569; }}
.meta-box {{ background-color: #f8fafc; border: 1.5px solid #cbd5e1; padding: 12px 18px; margin-bottom: 25px; font-size: 11.5pt; line-height: 1.6; }}
.qa-turn {{ margin-bottom: 30px; page-break-inside: avoid; border-bottom: 1px dashed #cbd5e1; padding-bottom: 20px; }}
.question-title {{ font-size: 12.5pt; font-weight: bold; color: #0f172a; margin-bottom: 6px; }}
.question-content {{ background-color: #f1f5f9; border-left: 4px solid #2563eb; padding: 10px 14px; font-size: 12.5pt; margin-bottom: 12px; font-style: italic; }}
.answer-title {{ font-size: 12.5pt; font-weight: bold; color: #1e3a8a; margin-bottom: 6px; }}
.answer-content {{ padding: 6px 14px; line-height: 1.55; font-size: 12.5pt; }}
.sources-table {{ width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 10.5pt; }}
.sources-table th, .sources-table td {{ border: 1px solid #94a3b8; padding: 6px 10px; text-align: left; }}
.sources-table th {{ background-color: #e2e8f0; font-weight: bold; text-align: center; }}
.footer-note {{ font-size: 10pt; font-style: italic; color: #64748b; border-top: 1px solid #cbd5e1; margin-top: 40px; padding-top: 12px; text-align: center; }}
</style>
</head>
<body>

<table class='header-table'>
<tr>
    <td width='50%'>
        <strong>TRƯỜNG ĐẠI HỌC NGUYỄN TRÃI</strong><br>
        <strong>TRỢ LÝ AI HỌC VỤ NTU EDUBOT</strong><br>
        <div class='hr-line'></div>
    </td>
    <td width='50%'>
        <span class='motto'>CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM</span><br>
        <span class='sub-motto'>Độc lập - Tự do - Hạnh phúc</span><br>
        <div class='hr-line'></div>
    </td>
</tr>
</table>

<div class='doc-title'>BIÊN BẢN TƯ VẤN & TRA CỨU QUY CHẾ HỌC VỤ</div>
<div class='doc-subtitle'>(Trích xuất tự động từ Hệ thống Trợ lý ảo AI NTU EduBot)</div>

<div class='meta-box'>
    <strong>• Chủ đề / Tiêu đề phiên:</strong> {html.escape(session_title)}<br>
    <strong>• Mã phiên hội thoại (Session ID):</strong> <code>{html.escape(session_id)}</code><br>
    <strong>• Thời điểm khởi tạo:</strong> {created_time}<br>
    <strong>• Tổng số lượt tương tác:</strong> {len(messages)} tin nhắn ({turn_index - 1} câu hỏi & trả lời)
</div>

<div style='margin-bottom: 20px; font-weight: bold; font-size: 13pt; color: #1e3a8a;'>
    NỘI DUNG CHI TIẾT CÁC LƯỢT TRA CỨU:
</div>

{''.join(qa_html_parts)}

<div class='footer-note'>
    Văn bản được trích xuất tự động từ Hệ thống AI Tra cứu Quy chế Học vụ NTU EduBot - Trường Đại học Nguyễn Trãi.<br>
    Thông tin tra cứu có giá trị tham khảo học vụ theo Quy chế Đào tạo hiện hành của Nhà trường.
</div>

</body>
</html>"""

        safe_stem = sanitize_content_disposition_filename(session_id[:12], fallback="session")
        clean_filename = f"NTU_EduBot_TuVanHocVu_{safe_stem}.doc"
        return Response(
            content=word_document_content.encode("utf-8"),
            media_type="application/msword; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{clean_filename}"',
                "Content-Type": "application/msword; charset=utf-8",
            },
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error exporting Word document for session %s", session_id)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi xuất file Word.", exc),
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
    "/history/{session_id}",
    response_model=ChatHistoryResponse,
    summary="Lấy lịch sử hội thoại của một phiên",
    description="Truy xuất toàn bộ danh sách câu hỏi và câu trả lời trong phiên chat theo thứ tự thời gian.",
)
async def get_chat_history(
    session_id: str,
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên sở hữu phiên"),
) -> ChatHistoryResponse:
    """Retrieve chronological chat history for the given session."""
    try:
        await _verify_session_access(request, session_id=session_id, student_id=student_id, require_exists=False)
        messages = await chat_repo.get_history(session_id=session_id, limit=50)
        return ChatHistoryResponse(
            session_id=session_id,
            total_messages=len(messages),
            messages=messages,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error fetching history for session %s", session_id)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi truy xuất lịch sử phiên chat.", exc),
        ) from exc


@router.delete(
    "/sessions/all",
    summary="Xóa toàn bộ lịch sử hội thoại cá nhân",
    description="Xóa toàn bộ các phiên trò chuyện và tin nhắn theo student_id đã xác thực (hoặc toàn cục với Admin).",
)
async def clear_all_chat_sessions(
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên (bắt buộc cho sinh viên)"),
) -> Dict[str, Any]:
    """Soft delete all active sessions for the verified student (or globally for Admin)."""
    try:
        verified_sid, is_admin = resolve_student_or_admin(
            request,
            requested_student_id=student_id,
            require_auth=True,
        )
        effective_sid = (
            (student_id.strip() if student_id and student_id.strip() else None)
            if is_admin
            else verified_sid
        )
        if not effective_sid and not is_admin:
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="Bắt buộc cung cấp student_id khi xóa lịch sử cá nhân.",
            )
        deleted = await chat_repo.clear_all_sessions(student_id=effective_sid)
        return {
            "status": "success",
            "message": f"Đã xóa thành công {deleted} cuộc trò chuyện.",
            "deleted_count": deleted,
            "student_id": effective_sid,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error clearing all sessions")
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi xóa toàn bộ lịch sử.", exc),
        ) from exc


@router.delete(
    "/sessions/trash/empty",
    summary="Làm trống Thùng rác (Xóa vĩnh viễn các phiên đã xóa mềm)",
    description="Xóa vĩnh viễn toàn bộ các phiên trò chuyện trong Thùng rác theo student_id đã xác thực.",
)
async def empty_trash_sessions(
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên (bắt buộc cho sinh viên)"),
) -> Dict[str, Any]:
    """Permanently delete all sessions currently in the Trash."""
    try:
        verified_sid, is_admin = resolve_student_or_admin(
            request,
            requested_student_id=student_id,
            require_auth=True,
        )
        effective_sid = (
            (student_id.strip() if student_id and student_id.strip() else None)
            if is_admin
            else verified_sid
        )
        if not effective_sid and not is_admin:
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="Bắt buộc cung cấp student_id khi làm trống thùng rác cá nhân.",
            )
        deleted = await chat_repo.empty_trash(student_id=effective_sid)
        return {
            "status": "success",
            "message": f"Đã làm trống thùng rác thành công ({deleted} cuộc trò chuyện đã xóa vĩnh viễn).",
            "deleted_count": deleted,
            "student_id": effective_sid,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error emptying trash")
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi làm trống thùng rác.", exc),
        ) from exc


@router.delete(
    "/sessions/{session_id}",
    summary="Xóa mềm cuộc trò chuyện (Đưa vào Thùng rác)",
    description="Chuyển trạng thái phiên chat sang is_deleted=True và lưu deleted_at, giữ nguyên tin nhắn trong cơ sở dữ liệu.",
)
@router.delete(
    "/history/{session_id}",
    summary="Xóa mềm cuộc trò chuyện (Đưa vào Thùng rác)",
    description="Chuyển trạng thái phiên chat sang is_deleted=True và lưu deleted_at, giữ nguyên tin nhắn trong cơ sở dữ liệu.",
)
async def clear_chat_history(
    session_id: str,
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên sở hữu phiên"),
) -> Dict[str, Any]:
    """Soft delete a chat session by moving it to Trash while preserving messages."""
    try:
        await _verify_session_access(request, session_id=session_id, student_id=student_id, require_exists=True)
        success = await chat_repo.soft_delete_session(session_id=session_id)
        if not success:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy phiên trò chuyện {session_id} để xóa.",
            )
        return {
            "status": "success",
            "message": f"Đã chuyển phiên trò chuyện {session_id} vào Thùng rác (Xóa mềm).",
            "session_id": session_id,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error soft-deleting session %s", session_id)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi xóa mềm phiên trò chuyện.", exc),
        ) from exc


@router.post(
    "/sessions/{session_id}/restore",
    summary="Khôi phục phiên trò chuyện từ Thùng rác",
    description="Khôi phục phiên trò chuyện đã bị xóa mềm trở lại trạng thái hoạt động (is_deleted=False, deleted_at=None).",
)
async def restore_chat_session(
    session_id: str,
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên sở hữu phiên"),
) -> Dict[str, Any]:
    """Restore a soft-deleted chat session from the Trash."""
    try:
        await _verify_session_access(request, session_id=session_id, student_id=student_id, require_exists=True)
        restored = await chat_repo.restore_session(session_id=session_id)
        if not restored:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy phiên {session_id} trong Thùng rác để khôi phục.",
            )
        return {
            "status": "success",
            "message": f"Đã khôi phục thành công phiên {session_id}.",
            "session": restored,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error restoring session %s", session_id)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi khôi phục phiên trò chuyện.", exc),
        ) from exc


@router.delete(
    "/sessions/{session_id}/permanent",
    summary="Xóa vĩnh viễn phiên trò chuyện",
    description="Xóa vĩnh viễn phiên trò chuyện và toàn bộ tin nhắn liên quan khỏi cả 2 bảng chat_sessions và chat_histories.",
)
async def permanent_delete_chat_session(
    session_id: str,
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên sở hữu phiên"),
) -> Dict[str, Any]:
    """Permanently delete a chat session and its full message history."""
    try:
        await _verify_session_access(request, session_id=session_id, student_id=student_id, require_exists=True)
        success = await chat_repo.permanent_delete_session(session_id=session_id)
        if not success:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy phiên {session_id} để xóa vĩnh viễn.",
            )
        return {
            "status": "success",
            "message": f"Đã xóa vĩnh viễn phiên {session_id} và toàn bộ tin nhắn khỏi hệ thống.",
            "session_id": session_id,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error permanently deleting session %s", session_id)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi xóa vĩnh viễn phiên.", exc),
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


# =============================================================================
# STUDENT LONG-TERM MEMORY & PROACTIVE IN-APP NOTIFICATIONS (ANTI-IDOR)
# =============================================================================

_HITL_ACTION_LABELS: Dict[str, str] = {
    "phuc_khao": "Phúc khảo điểm",
    "bao_luu": "Bảo lưu kết quả",
    "cap_bang_diem": "Cấp bảng điểm",
    "hoan_thi": "Hoãn thi",
    "mien_hoc_phan": "Miễn học phần",
    "xin_chuyen_nganh": "Chuyển ngành",
}


@router.get(
    "/memory",
    response_model=StudentMemoryResponse,
    summary="Xem hồ sơ bộ nhớ dài hạn của sinh viên đang đăng nhập",
    description="Trả về các dữ kiện học vụ được EduBot tự động ghi nhớ xuyên phiên cho chính sinh viên sở hữu token.",
)
async def get_student_memory_endpoint(
    student_payload: Dict[str, Any] = Depends(get_current_student),
    student_id: Optional[str] = Query(None, description="MSSV tùy chọn (phải khớp token)"),
) -> StudentMemoryResponse:
    """Return cross-session long-term memory for the authenticated student."""
    auth_sid = _verify_authenticated_student_idor(student_payload, student_id, "GET /chat/memory")
    profile = await chat_repo.get_student_memory(auth_sid)
    return StudentMemoryResponse(
        student_id=auth_sid,
        memory_profile=profile,
        serialized_context=serialize_memory_profile(profile),
        has_memory=has_meaningful_memory(profile),
    )


@router.delete(
    "/memory",
    response_model=StudentMemoryClearResponse,
    summary="Xóa bộ nhớ dài hạn của sinh viên đang đăng nhập",
    description="Xóa sạch trường memory_profile trong hồ sơ sinh viên theo yêu cầu của chính chủ.",
)
async def clear_student_memory_endpoint(
    student_payload: Dict[str, Any] = Depends(get_current_student),
    student_id: Optional[str] = Query(None, description="MSSV tùy chọn (phải khớp token)"),
) -> StudentMemoryClearResponse:
    """Delete cross-session memory_profile for the authenticated student."""
    auth_sid = _verify_authenticated_student_idor(student_payload, student_id, "DELETE /chat/memory")
    cleared = await chat_repo.clear_student_memory(auth_sid)
    return StudentMemoryClearResponse(
        status="success",
        student_id=auth_sid,
        cleared=cleared,
        message="Đã xóa sạch dữ liệu ghi nhớ dài hạn của bạn.",
    )


@router.get(
    "/notifications",
    response_model=ProactiveNotificationsResponse,
    summary="Lấy thông báo & cảnh báo học vụ chủ động cho sinh viên",
    description="Tổng hợp thuần Python (0 LLM call) các đơn HITL Giáo vụ vừa duyệt/từ chối, cảnh báo GPA và nhắc hạn ĐATN.",
)
async def get_proactive_notifications_endpoint(
    student_payload: Dict[str, Any] = Depends(get_current_student),
    student_id: Optional[str] = Query(None, description="MSSV tùy chọn (phải khớp token)"),
) -> ProactiveNotificationsResponse:
    """Compute proactive in-app notifications purely deterministically (0 LLM calls)."""
    auth_sid = _verify_authenticated_student_idor(
        student_payload,
        student_id,
        "GET /chat/notifications",
    )

    resolved_hitl, memory_profile, proactive_cfg = await asyncio.gather(
        chat_repo.list_unnotified_resolved_hitl(auth_sid, limit=20),
        chat_repo.get_student_memory(auth_sid),
        chat_repo.get_proactive_config(),
    )

    alerts: List[ProactiveAlertItem] = []

    # 1. HITL decisions pending student acknowledgement
    for item in resolved_hitl:
        req_id = str(item.get("request_id") or "").strip()
        if not req_id:
            continue
        status_val = str(item.get("status") or "").strip().lower()
        action_type = str(item.get("action_type") or "").strip()
        action_label = _HITL_ACTION_LABELS.get(action_type, action_type or "Thủ tục học vụ")
        admin_note = str(item.get("admin_note") or item.get("review_note") or "").strip()
        summary_text = str(item.get("summary") or "").strip()

        is_approved = status_val == "approved"
        severity = "success" if is_approved else "error"
        status_phrase = "đã được Giáo vụ phê duyệt" if is_approved else "đã bị Giáo vụ từ chối"
        msg_parts: List[str] = []
        if summary_text:
            msg_parts.append(f"Nội dung: {summary_text}.")
        if admin_note:
            msg_parts.append(f"Phản hồi Giáo vụ: {admin_note}.")
        else:
            msg_parts.append("Vui lòng liên hệ Phòng Giáo vụ nếu cần hướng dẫn thêm.")

        alerts.append(
            ProactiveAlertItem(
                id=f"hitl:{req_id}",
                type="hitl_resolved",
                severity=severity,
                title=f"Đơn {action_label} ({req_id}) {status_phrase}",
                message=" ".join(msg_parts),
                ackable=True,
                request_id=req_id,
                metadata={
                    "status": status_val,
                    "action_type": action_type,
                    "admin_note": admin_note,
                    "resolved_at": item.get("resolved_at") or item.get("reviewed_at"),
                },
            )
        )

    unread_hitl_count = len(alerts)

    # 2. GPA warning check (pure Python threshold check on memory_profile.current_gpa)
    raw_gpa = memory_profile.get("current_gpa") if isinstance(memory_profile, dict) else None
    try:
        gpa_threshold = float(proactive_cfg.get("gpa_warning_threshold", 2.0))
    except (TypeError, ValueError):
        gpa_threshold = 2.0

    if raw_gpa is not None:
        try:
            gpa_val = float(raw_gpa)
            if gpa_val < gpa_threshold:
                alerts.append(
                    ProactiveAlertItem(
                        id="gpa:warning",
                        type="gpa_warning",
                        severity="warning",
                        title=f"Cảnh báo học vụ: GPA hiện tại ({gpa_val:.2f}) thấp hơn ngưỡng {gpa_threshold:.2f}",
                        message=(
                            f"Điểm trung bình tích lũy đã ghi nhận của bạn là {gpa_val:.2f}/4.0, "
                            f"dưới ngưỡng cảnh báo {gpa_threshold:.2f}. Hãy cân nhắc học cải thiện điểm hoặc liên hệ Cố vấn học tập nhé."
                        ),
                        ackable=False,
                        metadata={
                            "current_gpa": gpa_val,
                            "gpa_warning_threshold": gpa_threshold,
                        },
                    )
                )
        except (TypeError, ValueError):
            pass

    # 3. Upcoming DATN deadline reminder
    raw_deadline = proactive_cfg.get("datn_deadline")
    if isinstance(raw_deadline, str) and raw_deadline.strip():
        try:
            deadline_date = date.fromisoformat(raw_deadline.strip())
            try:
                warn_days = max(1, int(proactive_cfg.get("datn_warn_days", 30) or 30))
            except (TypeError, ValueError):
                warn_days = 30
            try:
                gpa_datn_min = float(proactive_cfg.get("gpa_datn_min", 2.0) or 2.0)
            except (TypeError, ValueError):
                gpa_datn_min = 2.0

            days_remaining = (deadline_date - _today_vn()).days
            if 0 <= days_remaining <= warn_days:
                time_hint = "hôm nay" if days_remaining == 0 else f"còn {days_remaining} ngày"
                alerts.append(
                    ProactiveAlertItem(
                        id=f"datn:{deadline_date.isoformat()}",
                        type="datn_deadline",
                        severity="warning" if days_remaining <= 7 else "info",
                        title=f"Nhắc hạn nộp Đồ án Tốt nghiệp ({deadline_date.strftime('%d/%m/%Y')})",
                        message=(
                            f"Chỉ {time_hint} tới mốc ĐATN ({deadline_date.strftime('%d/%m/%Y')}). "
                            f"Bạn nhớ kiểm tra điều kiện GPA ≥ {gpa_datn_min:.2f} và đủ tín chỉ tích lũy theo quy chế nhé!"
                        ),
                        ackable=False,
                        metadata={
                            "datn_deadline": deadline_date.isoformat(),
                            "days_remaining": days_remaining,
                            "datn_warn_days": warn_days,
                            "gpa_datn_min": gpa_datn_min,
                        },
                    )
                )
        except ValueError:
            logger.debug("Ignored invalid datn_deadline value: %r", raw_deadline)

    return ProactiveNotificationsResponse(
        student_id=auth_sid,
        total=len(alerts),
        unread_hitl_count=unread_hitl_count,
        alerts=alerts,
    )


@router.post(
    "/notifications/ack",
    response_model=NotificationAckResponse,
    summary="Xác nhận đã xem thông báo kết quả duyệt đơn HITL",
    description="Đánh dấu student_notified=true cho các đơn HITL thuộc quyền sở hữu của sinh viên đang đăng nhập.",
)
async def ack_proactive_notifications_endpoint(
    student_payload: Dict[str, Any] = Depends(get_current_student),
    payload: Optional[NotificationAckRequest] = Body(default=None),
    student_id: Optional[str] = Query(None, description="MSSV tùy chọn (phải khớp token)"),
) -> NotificationAckResponse:
    """Acknowledge resolved HITL notifications strictly scoped to the authenticated student."""
    auth_sid = _verify_authenticated_student_idor(
        student_payload,
        student_id,
        "POST /chat/notifications/ack",
    )
    if payload and payload.student_id:
        _verify_authenticated_student_idor(
            student_payload,
            payload.student_id,
            "POST /chat/notifications/ack",
        )

    request_ids = payload.request_ids if payload else None
    acked_count = await chat_repo.ack_student_hitl_notifications(
        auth_sid,
        request_ids=request_ids,
    )
    return NotificationAckResponse(
        status="success",
        student_id=auth_sid,
        acknowledged_count=acked_count,
    )

