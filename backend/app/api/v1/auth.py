"""Admin and Student authentication endpoints using PIN verification and HMAC tokens."""
from collections import deque
import threading
import time
from typing import Any, Deque, Dict, Optional, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from app.core.config import settings
from app.core.logging import get_logger
from app.core.security import (
    ADMIN_COOKIE_NAME,
    STUDENT_COOKIE_NAME,
    create_admin_token,
    create_student_token,
    extract_admin_token,
    extract_student_token,
    get_client_ip,
    get_current_student,
    require_admin,
    validate_student_id,
    verify_admin_pin,
    verify_admin_token,
    verify_student_token,
)
from app.db.repositories.chat_repo import chat_repo
from app.models.chat_model import AdminLoginRequest, StudentAuthLoginRequest

logger = get_logger(__name__)
router = APIRouter()

LOGIN_RATE_LIMIT_MAX_FAILURES: int = 10
LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = 300


class SlidingWindowLoginRateLimiter:
    """In-memory sliding-window rate limiter keyed by (client_ip, endpoint)."""

    def __init__(
        self,
        max_failures: int = LOGIN_RATE_LIMIT_MAX_FAILURES,
        window_seconds: int = LOGIN_RATE_LIMIT_WINDOW_SECONDS,
    ) -> None:
        self.max_failures: int = max(1, int(max_failures))
        self.window_seconds: int = max(1, int(window_seconds))
        self._lock: threading.Lock = threading.Lock()
        self._attempts: Dict[Tuple[str, str], Deque[float]] = {}

    def reset(self) -> None:
        """Clear all recorded failure windows cleanly."""
        with self._lock:
            self._attempts.clear()

    def _prune_unlocked(self, key: Tuple[str, str], now: float) -> Deque[float]:
        """Evict timestamps outside the active sliding window (caller holds _lock)."""
        bucket = self._attempts.setdefault(key, deque())
        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        return bucket

    def check(self, client_ip: str, endpoint: str) -> Optional[int]:
        """Return remaining retry_after seconds if blocked, else None."""
        key = (client_ip or "unknown", endpoint)
        now = time.monotonic()
        with self._lock:
            bucket = self._prune_unlocked(key, now)
            if len(bucket) >= self.max_failures:
                retry_after = max(1, int(bucket[0] + self.window_seconds - now) + 1)
                return retry_after
        return None

    def record_failure(self, client_ip: str, endpoint: str) -> int:
        """Record a failed PIN attempt and return failure count within window."""
        key = (client_ip or "unknown", endpoint)
        now = time.monotonic()
        with self._lock:
            bucket = self._prune_unlocked(key, now)
            bucket.append(now)
            return len(bucket)

    def record_success(self, client_ip: str, endpoint: str) -> None:
        """Clear failed-attempt history after a successful authentication."""
        key = (client_ip or "unknown", endpoint)
        with self._lock:
            self._attempts.pop(key, None)


login_rate_limiter: SlidingWindowLoginRateLimiter = SlidingWindowLoginRateLimiter()


def reset_login_rate_limiter() -> None:
    """Reset in-memory login failure counters cleanly."""
    login_rate_limiter.reset()


@router.post(
    "/admin-login",
    summary="Đăng nhập Cổng Giáo vụ bằng mã PIN",
    description="Xác thực mã PIN Giáo vụ cấu hình trong .env và cấp phiên đăng nhập (Bearer token & HttpOnly cookie).",
)
async def admin_login(
    payload: AdminLoginRequest,
    request: Request,
    response: Response,
) -> Dict[str, Any]:
    """Authenticate an Academic Office administrator via PIN with sliding-window rate limiting."""
    client_ip = get_client_ip(request)
    retry_after = login_rate_limiter.check(client_ip, "admin_login")
    if retry_after is not None:
        logger.warning(
            "Admin PIN login rate limited for client_ip=%s",
            client_ip,
            extra={
                "stage": "authz",
                "event": "authz_login_rate_limited",
                "status": "error",
                "meta": {"endpoint": "admin_login", "client_ip": client_ip, "retry_after": retry_after},
            },
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Quá nhiều lần nhập sai mã PIN Giáo vụ. Vui lòng thử lại sau {retry_after} giây.",
            headers={"Retry-After": str(retry_after)},
        )

    try:
        verify_admin_pin(payload.pin)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            login_rate_limiter.record_failure(client_ip, "admin_login")
        raise

    login_rate_limiter.record_success(client_ip, "admin_login")
    token, ttl_seconds = create_admin_token()
    response.set_cookie(
        key=ADMIN_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=ttl_seconds,
        path="/",
    )
    return {
        "authenticated": True,
        "role": "admin",
        "access_token": token,
        "token_type": "bearer",
        "expires_in": ttl_seconds,
    }


@router.get(
    "/admin-me",
    summary="Kiểm tra trạng thái phiên đăng nhập Giáo vụ",
)
async def admin_me(
    request: Request,
    optional: bool = Query(
        default=False,
        description="Nếu true, trả 200 authenticated=false thay vì 401 khi chưa đăng nhập",
    ),
) -> Dict[str, Any]:
    """Return current authenticated Admin session info."""
    token = extract_admin_token(request)
    if not token:
        if optional:
            return {"authenticated": False, "role": None, "sub": None}
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Yêu cầu đăng nhập bằng mã PIN Giáo vụ để thực hiện thao tác này.",
        )

    try:
        admin_payload = verify_admin_token(token)
    except HTTPException:
        if optional:
            return {"authenticated": False, "role": None, "sub": None}
        raise

    return {
        "authenticated": True,
        "role": admin_payload.get("role", "admin"),
        "sub": admin_payload.get("sub", "ntu_admin"),
    }


@router.post(
    "/admin-logout",
    summary="Đăng xuất phiên Giáo vụ",
)
async def admin_logout(response: Response) -> Dict[str, Any]:
    """Clear the Admin authentication cookie."""
    response.delete_cookie(key=ADMIN_COOKIE_NAME, path="/")
    return {
        "authenticated": False,
        "message": "Đã đăng xuất phiên Giáo vụ.",
    }


@router.post(
    "/student/login",
    summary="Đăng nhập Sinh viên và cấp Signed HMAC Token",
    description="Xác thực MSSV + mã PIN sinh viên (tự khởi tạo tài khoản demo với PIN mặc định nếu chưa tồn tại) và cấp HttpOnly cookie ntu_student_token.",
)
async def student_auth_login(
    payload: StudentAuthLoginRequest,
    request: Request,
    response: Response,
) -> Dict[str, Any]:
    """Authenticate student credentials, store PBKDF2 PIN hash, and issue signed HMAC token."""
    client_ip = get_client_ip(request)
    retry_after = login_rate_limiter.check(client_ip, "student_login")
    if retry_after is not None:
        logger.warning(
            "Student PIN login rate limited for client_ip=%s",
            client_ip,
            extra={
                "stage": "authz",
                "event": "authz_login_rate_limited",
                "status": "error",
                "meta": {"endpoint": "student_login", "client_ip": client_ip, "retry_after": retry_after},
            },
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Quá nhiều lần nhập sai mã PIN sinh viên. Vui lòng thử lại sau {retry_after} giây.",
            headers={"Retry-After": str(retry_after)},
        )

    clean_sid = validate_student_id(payload.student_id)
    if not clean_sid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã số sinh viên (student_id) không hợp lệ.",
        )

    student = await chat_repo.authenticate_or_provision_student(
        student_id=clean_sid,
        pin=payload.pin,
        full_name=payload.full_name,
        faculty=payload.faculty,
    )
    if student is None:
        login_rate_limiter.record_failure(client_ip, "student_login")
        logger.warning(
            "Failed student PIN authentication for student_id=%s",
            clean_sid,
            extra={
                "stage": "authz",
                "event": "student_login_failed",
                "status": "error",
                "meta": {"student_id": clean_sid},
            },
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Mã số sinh viên hoặc mã PIN không chính xác.",
        )

    login_rate_limiter.record_success(client_ip, "student_login")

    expire_hours = int(getattr(settings, "STUDENT_TOKEN_EXPIRE_HOURS", 24) or 24)
    ttl_seconds = max(60, expire_hours * 3600)
    token = create_student_token(student.student_id, expire_hours=expire_hours)
    response.set_cookie(
        key=STUDENT_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=ttl_seconds,
        path="/",
    )
    return {
        "authenticated": True,
        "access_token": token,
        "token_type": "bearer",
        "expires_in": ttl_seconds,
        "student_id": student.student_id,
        "role": "student",
        "student": student.model_dump(mode="json"),
    }


@router.get(
    "/student/me",
    summary="Kiểm tra phiên đăng nhập Sinh viên hiện tại",
)
async def student_auth_me(
    request: Request,
    optional: bool = Query(
        default=False,
        description="Nếu true, trả 200 authenticated=false thay vì 401 khi chưa đăng nhập",
    ),
) -> Dict[str, Any]:
    """Return verified student identity derived from HMAC signed token."""
    raw_token = extract_student_token(request)
    student_payload = verify_student_token(raw_token) if raw_token else None
    if student_payload is None:
        if optional:
            return {
                "authenticated": False,
                "student_id": None,
                "role": None,
                "exp": None,
                "student": None,
            }
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Yêu cầu đăng nhập sinh viên bằng token hợp lệ.",
        )

    sid = str(student_payload["sub"])
    profile = await chat_repo.get_student(sid)
    return {
        "authenticated": True,
        "student_id": sid,
        "role": student_payload.get("role", "student"),
        "exp": student_payload.get("exp"),
        "student": profile,
    }


@router.post(
    "/student/logout",
    summary="Đăng xuất tài khoản Sinh viên",
)
async def student_auth_logout(response: Response) -> Dict[str, Any]:
    """Clear the Student authentication HttpOnly cookie."""
    response.delete_cookie(key=STUDENT_COOKIE_NAME, path="/")
    return {
        "authenticated": False,
        "message": "Đã đăng xuất tài khoản sinh viên.",
    }
