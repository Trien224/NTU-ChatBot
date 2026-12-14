"""Security module: CORS configuration and validation utilities for files and HTTP requests.

Provides middleware setup and sanitization/validation functions for filenames, upload sizes,
session identifiers, student credentials, and user request payloads.
"""
import base64
from collections import deque
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Set, Tuple
from fastapi import FastAPI, HTTPException, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

ADMIN_COOKIE_NAME = "ntu_admin_token"
STUDENT_COOKIE_NAME = "ntu_student_token"
STUDENT_PIN_PBKDF2_ITERATIONS = 100_000
_FALLBACK_ADMIN_SECRET = secrets.token_hex(32)
DEFAULT_CORS_ALLOWED_ORIGINS: List[str] = ["http://localhost:8000", "http://127.0.0.1:8000"]

# Default allowed extensions matching multimodal file support
ALLOWED_FILE_EXTENSIONS: Set[str] = {
    ".pdf", ".docx", ".doc", ".xlsx", ".csv", ".txt", ".md", ".json",
    ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".webm", ".mp3", ".wav"
}

# Maximum allowed file size for uploads (50 MB)
MAX_FILE_SIZE_BYTES: int = 50 * 1024 * 1024


def get_cors_allowed_origins(origins: Optional[List[str]] = None) -> List[str]:
    """Resolve explicit CORS allowed origins without wildcard '*' when credentials are enabled."""
    raw = (
        origins
        if origins is not None
        else getattr(settings, "CORS_ALLOWED_ORIGINS", DEFAULT_CORS_ALLOWED_ORIGINS)
    )
    candidates: List[str] = []
    if isinstance(raw, str):
        candidates = [item.strip().rstrip("/") for item in raw.split(",")]
    elif isinstance(raw, (list, tuple, set)):
        candidates = [str(item).strip().rstrip("/") for item in raw]
    filtered = [origin for origin in candidates if origin and origin != "*"]
    return filtered or list(DEFAULT_CORS_ALLOWED_ORIGINS)


def setup_cors(app: FastAPI, allowed_origins: Optional[List[str]] = None) -> None:
    """Configure explicit-origin CORS middleware compatible with allow_credentials=True.

    Args:
        app: The FastAPI application instance to configure.
        allowed_origins: Optional override list of explicit allowed origins.
    """
    resolved_origins = get_cors_allowed_origins(allowed_origins)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "Content-Disposition"],
    )
    logger.info(
        "CORS middleware initialized with explicit allowed origins (%d configured).",
        len(resolved_origins),
    )


# ==============================================================================
# FILE VALIDATION UTILITIES
# ==============================================================================


def is_allowed_file_extension(filename: str, allowed: Optional[Set[str]] = None) -> bool:
    """Check if the provided filename has an approved extension.

    Args:
        filename: Name or path of the target file.
        allowed: Optional set of allowed extensions (defaults to ALLOWED_FILE_EXTENSIONS).

    Returns:
        bool: True if extension is permitted, False otherwise.
    """
    if not filename:
        return False
    suffix = Path(filename).suffix.lower()
    allowed_set = allowed if allowed is not None else ALLOWED_FILE_EXTENSIONS
    return suffix in allowed_set


def sanitize_filename(filename: str) -> str:
    """Sanitize the uploaded filename to prevent directory traversal and injection attacks.

    Removes relative path indicators ('..', '/', '\\') and restricts characters
    to safe alphanumerics, underscores, hyphens, and dots.

    Args:
        filename: Raw incoming filename.

    Returns:
        str: Cleaned, safe filename.
    """
    if not filename:
        return "unnamed_document"

    clean_name = os.path.basename(filename.strip())
    # Strip null bytes and non-printable characters
    clean_name = re.sub(r"[\x00-\x1f\x7f]", "", clean_name)
    # Remove directory traversal sequences
    clean_name = clean_name.replace("..", "").replace("/", "").replace("\\", "")
    # Keep safe characters: alphanumerics, vietnamese unicode, dots, underscores, hyphens, spaces
    clean_name = re.sub(r"[^\w\s\.\-]", "_", clean_name).strip()
    return clean_name or "uploaded_document"


def validate_file_size(file_size: int, max_bytes: int = MAX_FILE_SIZE_BYTES) -> bool:
    """Check if file size is within acceptable bounds.

    Args:
        file_size: Size of file in bytes.
        max_bytes: Maximum allowed size in bytes (defaults to 50MB).

    Returns:
        bool: True if valid, False if 0 or exceeding max_bytes.
    """
    return 0 < file_size <= max_bytes


async def validate_upload_file(
    file: UploadFile,
    max_size_bytes: int = MAX_FILE_SIZE_BYTES,
    allowed_extensions: Optional[Set[str]] = None,
) -> None:
    """Validate incoming UploadFile object for presence, extension, and size.

    Raises:
        HTTPException: HTTP 400 Bad Request if file or extension is invalid.
        HTTPException: HTTP 413 Payload Too Large if file exceeds size limit.
    """
    if not file or not file.filename or not file.filename.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tệp tải lên không được để trống.",
        )

    safe_name = sanitize_filename(file.filename)
    if not is_allowed_file_extension(safe_name, allowed_extensions):
        allowed_list = sorted(list(allowed_extensions or ALLOWED_FILE_EXTENSIONS))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Định dạng tệp '{Path(safe_name).suffix}' không được hỗ trợ. Các định dạng cho phép: {', '.join(allowed_list)}",
        )

    # Check size if available in file.size or content headers
    if hasattr(file, "size") and file.size is not None:
        if file.size > max_size_bytes:
            mb_limit = max_size_bytes // (1024 * 1024)
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Dung lượng tệp ({round(file.size / (1024 * 1024), 2)} MB) vượt quá giới hạn tối đa cho phép ({mb_limit} MB).",
            )


# ==============================================================================
# REQUEST VALIDATION & SANITIZATION UTILITIES
# ==============================================================================


def validate_session_id(session_id: str) -> str:
    """Validate and sanitize a session identifier.

    Args:
        session_id: Raw incoming session ID.

    Returns:
        str: Validated session ID.

    Raises:
        HTTPException: HTTP 400 if session_id is empty or contains illegal characters.
    """
    if not session_id or not isinstance(session_id, str):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã phiên trò chuyện (session_id) không được để trống.",
        )
    clean_id = session_id.strip()
    if len(clean_id) > 128:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã phiên trò chuyện (session_id) vượt quá độ dài tối đa 128 ký tự.",
        )
    # Permitted characters: alphanumeric, hyphen, underscore, dot
    if not re.match(r"^[a-zA-Z0-9_\-\.]+$", clean_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã phiên trò chuyện (session_id) chứa ký tự không hợp lệ.",
        )
    return clean_id


def validate_student_id(student_id: Optional[str]) -> Optional[str]:
    """Validate optional student ID (MSSV).

    Args:
        student_id: Optional student ID string.

    Returns:
        Optional[str]: Cleaned student ID or None.

    Raises:
        HTTPException: HTTP 400 if student_id contains illegal characters or exceeds length.
    """
    if not student_id:
        return None
    clean_sid = student_id.strip()
    if not clean_sid:
        return None
    if len(clean_sid) > 64:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã số sinh viên (student_id) vượt quá 64 ký tự.",
        )
    if not re.match(r"^[a-zA-Z0-9_\-]+$", clean_sid):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã số sinh viên (student_id) chỉ được chứa chữ cái, số, gạch dưới hoặc gạch ngang.",
        )
    return clean_sid


def validate_chat_query(question: str, min_len: int = 1, max_len: int = 4000) -> str:
    """Validate incoming natural language question or search query.

    Args:
        question: Input string.
        min_len: Minimum acceptable length.
        max_len: Maximum acceptable length.

    Returns:
        str: Cleaned question string.

    Raises:
        HTTPException: HTTP 400 if empty or too long.
    """
    if not question or not isinstance(question, str):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nội dung câu hỏi không được để trống.",
        )
    clean_q = question.strip()
    if len(clean_q) < min_len:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Nội dung câu hỏi quá ngắn (tối thiểu {min_len} ký tự).",
        )
    if len(clean_q) > max_len:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Nội dung câu hỏi vượt quá độ dài cho phép ({max_len} ký tự).",
        )
    return clean_q


def sanitize_text(text: str) -> str:
    """Strip dangerous non-printable and null byte characters while preserving Vietnamese text.

    Args:
        text: Raw input text.

    Returns:
        str: Sanitized text.
    """
    if not text:
        return ""
    # Remove null bytes and dangerous control characters except newline and tab
    clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return clean


def safe_error_detail(public_msg: str, exc: Exception) -> str:
    """Return detailed exception message only when DEBUG is True; mask internal errors otherwise."""
    if bool(getattr(settings, "DEBUG", False)):
        return f"{public_msg}: {str(exc)}"
    return public_msg


def get_client_ip(request: Request) -> str:
    """Extract client IP address; trust proxy forwarding headers only when TRUST_PROXY_HEADERS is enabled."""
    if bool(getattr(settings, "TRUST_PROXY_HEADERS", False)):
        x_forwarded_for = request.headers.get("X-Forwarded-For")
        if x_forwarded_for:
            first_ip = x_forwarded_for.split(",")[0].strip()
            if first_ip:
                return first_ip
        x_real_ip = request.headers.get("X-Real-IP")
        if x_real_ip and x_real_ip.strip():
            return x_real_ip.strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by (client_ip, scope)."""

    def __init__(self, max_requests: int = 20, window_seconds: int = 60) -> None:
        self.max_requests: int = max(1, int(max_requests))
        self.window_seconds: int = max(1, int(window_seconds))
        self._lock: threading.Lock = threading.Lock()
        self._hits: Dict[Tuple[str, str], Deque[float]] = {}

    def _prune_unlocked(self, key: Tuple[str, str], now: float) -> Deque[float]:
        """Evict timestamps outside the active sliding window (caller holds _lock)."""
        bucket = self._hits.setdefault(key, deque())
        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        return bucket

    def check(self, client_ip: str, scope: str) -> Optional[int]:
        """Return remaining retry_after seconds if limited, else None."""
        key = (client_ip or "unknown", scope)
        now = time.monotonic()
        with self._lock:
            bucket = self._prune_unlocked(key, now)
            if len(bucket) >= self.max_requests:
                return max(1, int(bucket[0] + self.window_seconds - now) + 1)
        return None

    def record(self, client_ip: str, scope: str) -> int:
        """Record a request timestamp and return current active window count."""
        key = (client_ip or "unknown", scope)
        now = time.monotonic()
        with self._lock:
            bucket = self._prune_unlocked(key, now)
            bucket.append(now)
            return len(bucket)

    def consume(self, client_ip: str, scope: str) -> Optional[int]:
        """Atomically check quota and record hit if allowed; return retry_after seconds if limited."""
        key = (client_ip or "unknown", scope)
        now = time.monotonic()
        with self._lock:
            bucket = self._prune_unlocked(key, now)
            if len(bucket) >= self.max_requests:
                return max(1, int(bucket[0] + self.window_seconds - now) + 1)
            bucket.append(now)
        return None

    def clear_key(self, client_ip: str, scope: str) -> None:
        """Reset recorded timestamps for a specific (client_ip, scope)."""
        with self._lock:
            self._hits.pop((client_ip or "unknown", scope), None)

    def reset(self) -> None:
        """Clear all recorded rate-limit buckets."""
        with self._lock:
            self._hits.clear()


# ==============================================================================
# ADMIN PIN AUTHENTICATION & HEADER SANITIZATION
# ==============================================================================


def get_admin_token_secret() -> str:
    """Return configured HMAC secret or a process-local random secret."""
    configured = (getattr(settings, "ADMIN_TOKEN_SECRET", "") or "").strip()
    if configured:
        return configured
    return _FALLBACK_ADMIN_SECRET


def verify_admin_pin(input_pin: str) -> None:
    """Validate incoming Admin PIN against configured settings.ADMIN_PIN."""
    configured_pin = (getattr(settings, "ADMIN_PIN", "") or "").strip()
    if not configured_pin:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Hệ thống chưa cấu hình mã PIN Giáo vụ (ADMIN_PIN).",
        )
    candidate = (input_pin or "").strip()
    if not candidate or not hmac.compare_digest(candidate, configured_pin):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Mã PIN giáo vụ không chính xác.",
        )


def create_admin_token(expire_hours: Optional[int] = None) -> Tuple[str, int]:
    """Create an HMAC-SHA256 signed token for an authenticated Admin session."""
    hours = expire_hours or int(getattr(settings, "ADMIN_TOKEN_EXPIRE_HOURS", 12) or 12)
    ttl_seconds = max(60, hours * 3600)
    now = int(time.time())
    payload = {
        "sub": "ntu_admin",
        "role": "admin",
        "iat": now,
        "exp": now + ttl_seconds,
    }
    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload_bytes).decode("ascii").rstrip("=")

    secret = get_admin_token_secret().encode("utf-8")
    sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{payload_b64}.{sig_b64}", ttl_seconds


def verify_admin_token(token: str) -> Dict[str, Any]:
    """Verify an HMAC-SHA256 Admin token and return its decoded payload."""
    if not token or "." not in token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Phiên đăng nhập Giáo vụ không hợp lệ hoặc đã hết hạn.",
        )

    parts = token.split(".")
    if len(parts) != 2:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Định dạng token Giáo vụ không hợp lệ.",
        )
    payload_b64, sig_b64 = parts

    secret = get_admin_token_secret().encode("utf-8")
    expected_sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
    expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")

    if not hmac.compare_digest(sig_b64, expected_b64):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Chữ ký token Giáo vụ không hợp lệ.",
        )

    try:
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Không thể giải mã token Giáo vụ.",
        ) from exc

    if payload.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token không có quyền Giáo vụ.",
        )

    exp = payload.get("exp", 0)
    if not isinstance(exp, (int, float)) or exp <= int(time.time()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Phiên đăng nhập Giáo vụ đã hết hạn.",
        )

    return payload


def extract_admin_token(request: Request) -> Optional[str]:
    """Extract Admin token from Authorization Bearer header or HttpOnly cookie."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        bearer_token = auth_header[7:].strip()
        if bearer_token:
            return bearer_token
    cookie_token = request.cookies.get(ADMIN_COOKIE_NAME)
    if cookie_token and cookie_token.strip():
        return cookie_token.strip()
    return None


def require_admin(request: Request) -> Dict[str, Any]:
    """FastAPI dependency requiring an authenticated Admin session."""
    token = extract_admin_token(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Yêu cầu đăng nhập bằng mã PIN Giáo vụ để thực hiện thao tác này.",
        )
    return verify_admin_token(token)


def is_admin_request(request: Request) -> bool:
    """Return True if the incoming HTTP request carries a valid Admin token."""
    try:
        require_admin(request)
        return True
    except HTTPException:
        return False


# ==============================================================================
# STUDENT SIGNED TOKEN (HMAC-SHA256) & PBKDF2 PIN HASHING (ANTI-IDOR)
# ==============================================================================


def get_student_token_secret() -> str:
    """Return dedicated STUDENT_TOKEN_SECRET, falling back to Admin secret when empty."""
    configured = (getattr(settings, "STUDENT_TOKEN_SECRET", "") or "").strip()
    if configured:
        return configured
    return get_admin_token_secret()


def hash_student_pin(pin: str) -> str:
    """Hash a student PIN using PBKDF2-HMAC-SHA256 with a random 16-byte salt."""
    clean_pin = (pin or "").strip()
    if not clean_pin:
        raise ValueError("Student PIN must not be empty.")
    salt_hex = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        clean_pin.encode("utf-8"),
        salt_hex.encode("ascii"),
        STUDENT_PIN_PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${STUDENT_PIN_PBKDF2_ITERATIONS}${salt_hex}${digest.hex()}"


def verify_student_pin(pin: str, stored_hash: str) -> bool:
    """Verify a plaintext student PIN against a stored PBKDF2-HMAC-SHA256 hash."""
    clean_pin = (pin or "").strip()
    if not clean_pin or not stored_hash or not isinstance(stored_hash, str):
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
    except ValueError:
        return False
    salt_hex, expected_hex = parts[2], parts[3]
    if iterations < 1 or not salt_hex or not expected_hex:
        return False
    candidate = hashlib.pbkdf2_hmac(
        "sha256",
        clean_pin.encode("utf-8"),
        salt_hex.encode("ascii"),
        iterations,
    ).hex()
    return hmac.compare_digest(candidate, expected_hex)


def create_student_token(student_id: str, expire_hours: Optional[int] = None) -> str:
    """Create an HMAC-SHA256 signed token bound exclusively to a verified student_id."""
    clean_sid = (student_id or "").strip()
    if not clean_sid:
        raise ValueError("student_id must not be empty when creating student token.")
    if expire_hours is None:
        hours = int(getattr(settings, "STUDENT_TOKEN_EXPIRE_HOURS", 24) or 24)
        ttl_seconds = max(60, hours * 3600)
    else:
        ttl_seconds = int(expire_hours * 3600)
    now = int(time.time())
    payload = {
        "sub": clean_sid,
        "role": "student",
        "iat": now,
        "exp": now + ttl_seconds,
    }
    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload_bytes).decode("ascii").rstrip("=")

    secret = get_student_token_secret().encode("utf-8")
    sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{payload_b64}.{sig_b64}"


def verify_student_token(token: str) -> Optional[Dict[str, Any]]:
    """Verify an HMAC-SHA256 Student token; returns payload dict or None if invalid/expired."""
    if not token or not isinstance(token, str) or "." not in token:
        return None

    parts = token.strip().split(".")
    if len(parts) != 2:
        return None
    payload_b64, sig_b64 = parts
    if not payload_b64 or not sig_b64:
        return None

    secret = get_student_token_secret().encode("utf-8")
    expected_sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
    expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
    if not hmac.compare_digest(sig_b64, expected_b64):
        return None

    try:
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        return None

    if not isinstance(payload, dict) or payload.get("role") != "student":
        return None

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        return None

    exp = payload.get("exp", 0)
    if not isinstance(exp, (int, float)) or exp <= int(time.time()):
        return None

    payload["sub"] = sub.strip()
    return payload


def extract_student_token(request: Request) -> Optional[str]:
    """Extract Student signed token from Authorization Bearer header or HttpOnly cookie."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        bearer_token = auth_header[7:].strip()
        if bearer_token:
            return bearer_token
    cookie_token = request.cookies.get(STUDENT_COOKIE_NAME)
    if cookie_token and cookie_token.strip():
        return cookie_token.strip()
    return None


def get_current_student(request: Request) -> Dict[str, Any]:
    """FastAPI dependency requiring an authenticated Student signed token."""
    raw_token = extract_student_token(request)
    payload = verify_student_token(raw_token) if raw_token else None
    if payload is None:
        logger.warning(
            "Unauthorized student access blocked (missing or invalid signed token)",
            extra={
                "stage": "authz",
                "event": "authz_student_token_invalid",
                "status": "error",
                "meta": {"has_auth": bool(raw_token)},
            },
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Yêu cầu đăng nhập sinh viên bằng token hợp lệ.",
        )
    return payload


def _extract_bearer_token(request: Request) -> Optional[str]:
    """Return raw Bearer token string from Authorization header if present."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        bearer_token = auth_header[7:].strip()
        if bearer_token:
            return bearer_token
    return None


def _try_verify_admin_token(token: str) -> Optional[Dict[str, Any]]:
    """Verify an Admin token without raising, returning payload dict or None."""
    try:
        return verify_admin_token(token)
    except HTTPException:
        return None


def resolve_student_or_admin(
    request: Request,
    requested_student_id: Optional[str] = None,
    *,
    require_auth: bool = True,
) -> Tuple[Optional[str], bool]:
    """Resolve authenticated (student_id, is_admin) strictly from server-verified tokens.

    Rejects raw student_id spoofing without a valid signed token (401) and
    cross-student mismatches between signed `sub` and request parameters (403).
    """
    clean_req = (
        requested_student_id.strip()
        if isinstance(requested_student_id, str) and requested_student_id.strip()
        else None
    )

    def _enforce_student_payload(payload: Dict[str, Any]) -> Tuple[str, bool]:
        verified_sid = str(payload["sub"]).strip()
        if clean_req is not None and clean_req != verified_sid:
            logger.warning(
                "Cross-student MSSV spoofing blocked (%s attempted %s)",
                verified_sid,
                clean_req,
                extra={
                    "stage": "authz",
                    "event": "authz_student_id_mismatch",
                    "status": "error",
                    "meta": {
                        "verified_student_id": verified_sid,
                        "requested_student_id": clean_req,
                    },
                },
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Không được phép sử dụng MSSV khác với tài khoản sinh viên đã xác thực.",
            )
        return verified_sid, False

    # 1. Explicit Authorization Bearer header takes precedence — FAIL-CLOSED (no cookie fallback)
    auth_header = request.headers.get("Authorization", "")
    has_bearer_scheme = auth_header.lower().startswith("bearer ")
    bearer_token = _extract_bearer_token(request)
    if has_bearer_scheme:
        if bearer_token is not None:
            if _try_verify_admin_token(bearer_token) is not None:
                return clean_req, True
            student_payload = verify_student_token(bearer_token)
            if student_payload is not None:
                return _enforce_student_payload(student_payload)
        logger.warning(
            "Invalid, empty, or expired Bearer token rejected fail-closed",
            extra={
                "stage": "authz",
                "event": "authz_student_token_invalid",
                "status": "error",
                "meta": {"requested_student_id": clean_req, "source": "bearer"},
            },
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token xác thực không hợp lệ hoặc đã hết hạn.",
        )

    # 2. Student HttpOnly cookie — FAIL-CLOSED (never fall back to ntu_admin_token cookie)
    student_cookie = request.cookies.get(STUDENT_COOKIE_NAME)
    if student_cookie and student_cookie.strip():
        student_payload = verify_student_token(student_cookie.strip())
        if student_payload is not None:
            return _enforce_student_payload(student_payload)
        logger.warning(
            "Invalid or expired student cookie rejected fail-closed",
            extra={
                "stage": "authz",
                "event": "authz_student_token_invalid",
                "status": "error",
                "meta": {"requested_student_id": clean_req, "source": "student_cookie"},
            },
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token sinh viên không hợp lệ hoặc đã hết hạn.",
        )

    # 3. Admin HttpOnly cookie (checked only when neither Bearer nor student cookie is present)
    admin_cookie = request.cookies.get(ADMIN_COOKIE_NAME)
    if (
        admin_cookie
        and admin_cookie.strip()
        and _try_verify_admin_token(admin_cookie.strip()) is not None
    ):
        return clean_req, True

    if require_auth:
        logger.warning(
            "Unauthenticated request blocked on protected resource",
            extra={
                "stage": "authz",
                "event": "authz_student_unauthenticated",
                "status": "error",
                "meta": {"requested_student_id": clean_req},
            },
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Yêu cầu đăng nhập sinh viên để truy cập tài nguyên này.",
        )

    if clean_req is not None:
        logger.warning(
            "Raw student_id rejected without signed token",
            extra={
                "stage": "authz",
                "event": "authz_unauthenticated_student_id",
                "status": "error",
                "meta": {"requested_student_id": clean_req},
            },
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Không chấp nhận MSSV chưa xác thực. Vui lòng đăng nhập sinh viên.",
        )

    return None, False


def require_student_or_admin(request: Request) -> Tuple[Optional[str], bool]:
    """FastAPI Depends helper enforcing fail-closed student or admin authentication."""
    return resolve_student_or_admin(request, requested_student_id=None, require_auth=True)


def sanitize_content_disposition_filename(raw_value: str, fallback: str = "export") -> str:
    """Restrict Content-Disposition filename stem to safe ASCII characters."""
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (raw_value or "").strip()).strip("_")
    return (cleaned or fallback)[:64]
