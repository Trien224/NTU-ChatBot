"""Student long-term memory and proactive academic alert endpoints (anti-IDOR)."""
import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Body, Depends, HTTPException, Query, status as http_status
from app.core.logging import get_logger
from app.core.security import get_current_student
from app.db.repositories.chat_repo import chat_repo
from app.models.chat_model import (
    NotificationAckRequest,
    NotificationAckResponse,
    ProactiveAlertItem,
    ProactiveNotificationsResponse,
    StudentMemoryClearResponse,
    StudentMemoryResponse,
)
from app.services.agent.memory import has_meaningful_memory, serialize_memory_profile

logger = get_logger(__name__)

router = APIRouter()

_HITL_ACTION_LABELS: Dict[str, str] = {
    "phuc_khao": "Phúc khảo điểm",
    "bao_luu": "Bảo lưu kết quả",
    "cap_bang_diem": "Cấp bảng điểm",
    "hoan_thi": "Hoãn thi",
    "mien_hoc_phan": "Miễn học phần",
    "xin_chuyen_nganh": "Chuyển ngành",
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
