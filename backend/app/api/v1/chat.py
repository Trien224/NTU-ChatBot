"""Chat API endpoints for RAG-powered regulations inquiry and session history."""
import html
import json
from typing import Any, AsyncGenerator, Dict, Optional, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status as http_status
from fastapi.responses import StreamingResponse
from app.core.logging import get_logger, request_id_ctx
from app.core.security import (
    is_admin_request,
    require_admin,
    resolve_student_or_admin,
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
    SessionListResponse,
    SessionMetadata,
    SessionUpdateRequest,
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
    except Exception as exc:
        logger.error("Error fetching admin stats: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Lỗi khi lấy thống kê hệ thống từ cơ sở dữ liệu: {str(exc)}",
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
    except Exception as exc:
        logger.error("Error fetching admin overview details: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi lấy dữ liệu chi tiết quản trị: {str(exc)}",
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
        logger.error("Error exporting sessions JSON: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi xuất dữ liệu JSON Backup: {str(exc)}",
        ) from exc


@router.post(
    "/sessions/import-json",
    summary="Nhập và khôi phục dữ liệu lịch sử từ file JSON Backup",
    description="Khôi phục toàn bộ phiên và tin nhắn từ tệp sao lưu JSON hoặc payload JSON vào MongoDB.",
)
async def import_sessions_json(request: Request) -> Dict[str, Any]:
    """Import sessions and messages from backup file or JSON payload."""
    try:
        verified_base_sid, is_admin = resolve_student_or_admin(
            request,
            requested_student_id=None,
            require_auth=True,
        )

        data: Any = None
        target_sid: Optional[str] = None
        content_type = request.headers.get("content-type", "").lower()

        if "multipart/form-data" in content_type:
            form = await request.form()
            file_obj = form.get("file")
            sid_val = form.get("student_id")
            if sid_val and isinstance(sid_val, str) and sid_val.strip():
                target_sid = sid_val.strip()
            if file_obj and hasattr(file_obj, "read"):
                content = await file_obj.read()
                data = json.loads(content.decode("utf-8"))
        else:
            body_bytes = await request.body()
            if body_bytes:
                parsed = json.loads(body_bytes.decode("utf-8"))
                if isinstance(parsed, dict) and "payload" in parsed:
                    data = parsed.get("payload")
                    target_sid = parsed.get("student_id")
                elif isinstance(parsed, dict) and "backup_data" in parsed:
                    data = parsed.get("backup_data")
                    target_sid = parsed.get("student_id")
                else:
                    data = parsed

        if not target_sid and request.query_params.get("student_id"):
            target_sid = request.query_params.get("student_id").strip()

        verified_sid, is_admin = resolve_student_or_admin(
            request,
            requested_student_id=target_sid,
            require_auth=True,
        )
        effective_sid = target_sid if is_admin else (verified_sid or verified_base_sid)

        if not data:
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail="Vui lòng cung cấp tệp JSON sao lưu (.json) hoặc payload JSON.",
            )

        if not isinstance(data, dict):
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST,
                detail="Cấu trúc tệp sao lưu JSON phải là một đối tượng JSON hợp lệ (dict).",
            )

        result = await chat_repo.import_student_data(
            backup_data=data,
            student_id=effective_sid,
            is_admin=is_admin,
        )
        return result
    except json.JSONDecodeError as err:
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail=f"Tệp sao lưu không đúng định dạng JSON: {str(err)}",
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error importing sessions JSON: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi khôi phục dữ liệu từ file sao lưu: {str(exc)}",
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
    except Exception as exc:
        logger.error("Error listing chat sessions: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi lấy danh sách cuộc trò chuyện: {str(exc)}",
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
        logger.error("Error updating session %s: %s", session_id, exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi cập nhật phiên trò chuyện: {str(exc)}",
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
        logger.error("Error exporting Word document for session %s: %s", session_id, exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi xuất file Word: {str(exc)}",
        ) from exc


@router.post(
    "/stream",
    summary="Hỏi đáp quy chế dạng Server-Sent Events (SSE)",
    description="Stream trực tiếp câu trả lời từng token kèm sự kiện trích dẫn nguồn văn bản (sources).",
)
async def chat_stream_endpoint(payload: ChatRequest, http_request: Request) -> StreamingResponse:
    """Stream response tokens using Server-Sent Events (SSE)."""
    try:
        resolved_student_id, is_admin = _resolve_current_user(http_request, payload.student_id)
        await _enforce_chat_session_ownership(
            payload.session_id,
            resolved_student_id,
            is_admin,
            channel="stream",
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
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error in chat stream endpoint: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi xử lý hội thoại streaming: {str(exc)}",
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
async def chat_message_endpoint(payload: ChatRequest, http_request: Request) -> ChatResponse:
    """Non-streaming chat endpoint returning a complete synthesized answer."""
    try:
        resolved_student_id, is_admin = _resolve_current_user(http_request, payload.student_id)
        await _enforce_chat_session_ownership(
            payload.session_id,
            resolved_student_id,
            is_admin,
            channel="message",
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
        logger.error("Error in chat message endpoint: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi xử lý hội thoại: {str(exc)}",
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
        logger.error("Error fetching history for session %s: %s", session_id, exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi truy xuất lịch sử phiên chat: {str(exc)}",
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
        logger.error("Error clearing all sessions: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi xóa toàn bộ lịch sử: {str(exc)}",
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
        logger.error("Error emptying trash: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi làm trống thùng rác: {str(exc)}",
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
        logger.error("Error soft-deleting session %s: %s", session_id, exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi xóa mềm phiên trò chuyện: {str(exc)}",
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
        logger.error("Error restoring session %s: %s", session_id, exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi khôi phục phiên trò chuyện: {str(exc)}",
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
        logger.error("Error permanently deleting session %s: %s", session_id, exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi xóa vĩnh viễn phiên: {str(exc)}",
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
    except Exception as exc:
        logger.error("Error retrieving GPA config: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi lấy cấu hình công thức GPA: {str(exc)}",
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
        logger.error("Error updating GPA config: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi lưu cấu hình công thức GPA: {str(exc)}",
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
    except Exception as exc:
        logger.error("Error resetting GPA config: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi khôi phục công thức GPA mặc định: {str(exc)}",
        ) from exc

