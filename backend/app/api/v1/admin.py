"""Administrative observability and HITL approval endpoints."""
import asyncio
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.logging import get_logger
from app.core.security import require_admin
from app.core.telemetry import read_grouped_traces
from app.db.repositories.admin_repo import admin_repo
from app.models.chat_model import HitlDecisionRequest

logger = get_logger(__name__)
router = APIRouter()


@router.get(
    "/traces",
    summary="Tra cứu nhật ký OpenTelemetry Traces cục bộ",
    description="Đọc tệp OTEL_TRACE_FILE, gom các span theo trace_id và trả về thống kê chi tiết cho Admin.",
)
async def get_admin_traces(
    limit: int = Query(default=50, ge=1, le=200, description="Số lượng trace gần nhất cần trả về"),
    include_background: bool = Query(
        default=False,
        description="Hiển thị cả các request nền/polling (notifications, approvals, traces, health)",
    ),
    _: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Return grouped OpenTelemetry turn traces and aggregate token/latency/cost stats."""
    return await asyncio.to_thread(
        read_grouped_traces,
        limit=limit,
        include_background=include_background,
    )


@router.get(
    "/approvals",
    summary="Danh sách yêu cầu Human-in-the-Loop (HITL) chờ Giáo vụ phê duyệt",
    description="Truy xuất danh sách các yêu cầu học vụ không thể hoàn tác do sinh viên gửi qua Agent.",
)
async def list_admin_approvals(
    status_filter: Optional[Literal["pending_approval", "approved", "rejected"]] = Query(
        default=None,
        alias="status",
        description="Lọc theo trạng thái xử lý: pending_approval, approved, rejected",
    ),
    limit: int = Query(default=100, ge=1, le=200, description="Giới hạn số lượng bản ghi"),
    _: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """List HITL academic approval requests stored in system_configs."""
    return await admin_repo.list_hitl_requests(status_filter=status_filter, limit=limit)


@router.post(
    "/approvals/{request_id}/decision",
    summary="Phê duyệt hoặc Từ chối yêu cầu học vụ HITL",
    description="Chỉ Giáo vụ mới được phép ra quyết định 'approved' hoặc 'rejected' cho yêu cầu đang ở trạng thái pending_approval.",
)
async def decide_admin_approval(
    request_id: str,
    payload: HitlDecisionRequest,
    admin_payload: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Approve or reject a pending HITL approval request (finalized requests are immutable)."""
    reviewer = str(admin_payload.get("sub") or "ntu_admin")
    outcome, doc = await admin_repo.decide_hitl_request(
        request_id=request_id,
        decision=payload.decision,
        reviewed_by=reviewer,
        review_note=payload.review_note or "",
    )
    if outcome == "not_found":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy yêu cầu phê duyệt '{request_id}'.",
        )
    if outcome == "already_decided":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Yêu cầu '{request_id}' đã được xử lý trước đó và không thể thay đổi.",
        )

    logger.info(
        "Admin decided HITL approval request %s -> %s",
        request_id,
        payload.decision,
        extra={
            "stage": "authz",
            "event": "hitl_approval_decided",
            "status": "ok",
            "meta": {"request_id": request_id, "decision": payload.decision},
        },
    )
    return {
        "success": True,
        "approval": doc,
    }
