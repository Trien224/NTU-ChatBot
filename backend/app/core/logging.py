"""Structured JSON logging, request-ID context tracking, and latency helpers.

Provides stdlib-only JSON log formatting, automatic PII/secret sanitization for
metadata and error strings, idempotent rotating file + stdout logger setup,
and a dual sync/async latency context manager.
"""
import json
import logging
import os
import re
import sys
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Type, Union

__all__ = [
    "request_id_ctx",
    "REDACTED_VALUE",
    "SENSITIVE_KEY_TOKENS",
    "JsonFormatter",
    "setup_logging",
    "get_logger",
    "log_latency",
    "_sanitize_meta",
]

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")
REDACTED_VALUE: str = "***REDACTED***"
SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "key",
    "token",
    "secret",
    "pin",
    "password",
    "authorization",
)
SAFE_TELEMETRY_KEYS: frozenset[str] = frozenset(
    {
        "cached_tokens",
        "cached_content_token_count",
        "prompt_tokens",
        "prompt_token_count",
        "input_tokens",
        "output_tokens",
        "candidates_token_count",
        "total_tokens",
        "total_token_count",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.total_tokens",
        "gen_ai.usage.cached_tokens",
    }
)

_PROJECT_ROOT: Path = Path(__file__).resolve().parents[3]
_DEFAULT_LOG_FILE: str = "backend/logs/ntu_edubot.log"
_MANAGED_ATTR: str = "_ntu_managed"

_BEARER_PREFIX_RE: re.Pattern[str] = re.compile(r"^\s*bearer\s+", re.IGNORECASE)
_BEARER_SUBSTRING_RE: re.Pattern[str] = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_AIZA_RE: re.Pattern[str] = re.compile(r"AIza[0-9A-Za-z_-]{15,}")
_AQ_KEY_RE: re.Pattern[str] = re.compile(r"AQ\.[0-9A-Za-z._-]{16,}")


def _is_sensitive_key(key: str) -> bool:
    """Return True if a metadata key contains any sensitive token."""
    lowered = key.lower()
    return any(token in lowered for token in SENSITIVE_KEY_TOKENS)


def _sanitize_string(value: str) -> str:
    """Redact Bearer tokens and Google API keys from a string value."""
    if _BEARER_PREFIX_RE.match(value) or _AIZA_RE.fullmatch(value) or _AQ_KEY_RE.fullmatch(value):
        return REDACTED_VALUE
    sanitized = _BEARER_SUBSTRING_RE.sub(REDACTED_VALUE, value)
    sanitized = _AIZA_RE.sub(REDACTED_VALUE, sanitized)
    return _AQ_KEY_RE.sub(REDACTED_VALUE, sanitized)


def _sanitize_value(value: Any) -> Any:
    """Recursively copy and convert values into JSON-safe sanitized primitives."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _sanitize_string(value)
    if isinstance(value, Mapping):
        return _sanitize_meta(value)
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item) for item in value]
    return _sanitize_string(str(value))


def _sanitize_meta(meta: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Recursively copy and redact sensitive fields from metadata mappings."""
    if meta is None:
        return {}
    if not isinstance(meta, Mapping):
        return {"value": _sanitize_value(meta)}

    sanitized: Dict[str, Any] = {}
    for raw_key, raw_val in meta.items():
        key = str(raw_key)
        is_safe_numeric_telemetry = key.lower() in SAFE_TELEMETRY_KEYS and (
            raw_val is None
            or (isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool))
        )
        if _is_sensitive_key(key) and not is_safe_numeric_telemetry:
            sanitized[key] = REDACTED_VALUE
        else:
            sanitized[key] = _sanitize_value(raw_val)
    return sanitized


def _has_exception_info(exc_info: Any) -> bool:
    """Return True only when LogRecord.exc_info represents an actual exception."""
    if not exc_info:
        return False
    if isinstance(exc_info, tuple):
        return len(exc_info) > 0 and exc_info[0] is not None
    return True


def _extract_error_text(record: logging.LogRecord) -> Optional[str]:
    """Extract a concise error string from record.error or record.exc_info."""
    raw_error = getattr(record, "error", None)
    if raw_error is not None:
        error_str = str(raw_error)
        if error_str.strip():
            return error_str

    if _has_exception_info(record.exc_info):
        if isinstance(record.exc_info, tuple) and len(record.exc_info) >= 2:
            exc_type = record.exc_info[0]
            exc_val = record.exc_info[1]
            if exc_type is not None:
                return f"{exc_type.__name__}: {exc_val}"
        return str(record.exc_info)

    return None


class JsonFormatter(logging.Formatter):
    """Logging formatter emitting single-line UTF-8 JSON records."""

    def format(self, record: logging.LogRecord) -> str:
        """Format a LogRecord into a single-line UTF-8 JSON string."""
        timestamp = (
            datetime.fromtimestamp(record.created, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )

        raw_request_id = getattr(record, "request_id", None)
        request_id = str(raw_request_id) if raw_request_id else request_id_ctx.get()

        raw_event = getattr(record, "event", None)
        event_text = str(raw_event) if raw_event else record.getMessage()

        stage: Optional[str] = getattr(record, "stage", None)
        latency_ms: Optional[float] = getattr(record, "latency_ms", None)

        raw_status = getattr(record, "status", None)
        has_exc = _has_exception_info(record.exc_info)
        if raw_status:
            status = str(raw_status)
        else:
            status = "error" if (record.levelno >= logging.ERROR or has_exc) else "ok"

        meta = _sanitize_meta(getattr(record, "meta", None))

        payload: Dict[str, Any] = {
            "timestamp": timestamp,
            "level": record.levelname,
            "logger": record.name,
            "request_id": request_id,
            "event": _sanitize_string(event_text),
            "stage": stage,
            "latency_ms": latency_ms,
            "status": status,
            "meta": meta,
        }

        error_text = _extract_error_text(record)
        if error_text:
            payload["error"] = _sanitize_string(error_text)

        return json.dumps(payload, ensure_ascii=False, default=str)


class _SafeRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler resilient to Windows WinError 32 file-lock contention."""

    def doRollover(self) -> None:
        """Rotate log files safely, continuing writes if Windows denies rename due to an active handle."""
        try:
            super().doRollover()
        except PermissionError:
            if self.stream is None or getattr(self.stream, "closed", False):
                self.stream = self._open()


def _resolve_log_path(log_file: Union[str, Path]) -> Path:
    """Resolve the default log path (honoring NTU_LOG_FILE override) and custom paths normally."""
    if isinstance(log_file, str) and log_file == _DEFAULT_LOG_FILE:
        env_override = os.environ.get("NTU_LOG_FILE", "").strip()
        if env_override:
            return Path(env_override).resolve()
        return (_PROJECT_ROOT / _DEFAULT_LOG_FILE).resolve()
    return Path(log_file).resolve()


def _parse_log_level(level: Union[str, int]) -> int:
    """Convert a level name or integer safely into a logging level constant."""
    if isinstance(level, int) and not isinstance(level, bool):
        return level
    candidate = getattr(logging, str(level).upper(), None)
    if isinstance(candidate, int):
        return candidate
    return logging.INFO


def _is_managed_handler(handler: logging.Handler) -> bool:
    """Return True if the handler was created and attached by setup_logging."""
    return bool(getattr(handler, _MANAGED_ATTR, False))


def _find_matching_managed_handlers(
    root_logger: logging.Logger,
    resolved_path: Path,
    max_bytes: int,
    backup_count: int,
) -> Optional[list[logging.Handler]]:
    """Return existing managed handlers if they match the requested configuration."""
    managed = [h for h in root_logger.handlers if _is_managed_handler(h)]
    if len(managed) != 2:
        return None

    file_handlers = [h for h in managed if isinstance(h, RotatingFileHandler)]
    stream_handlers = [
        h
        for h in managed
        if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
    ]
    if len(file_handlers) != 1 or len(stream_handlers) != 1:
        return None

    file_handler = file_handlers[0]
    if (
        Path(file_handler.baseFilename).resolve() == resolved_path
        and file_handler.maxBytes == max_bytes
        and file_handler.backupCount == backup_count
    ):
        return managed
    return None


def setup_logging(
    log_file: str = _DEFAULT_LOG_FILE,
    level: str = "INFO",
    max_bytes: int = 5 * 1024 * 1024,
    backup_count: int = 5,
) -> logging.Logger:
    """Configure root logger idempotently with rotating file and stdout JSON handlers.

    Preserves unrelated handlers (such as pytest's caplog LogCaptureHandler) and only
    updates or replaces handlers tagged as managed by NTU-EduBot.
    """
    resolved_path = _resolve_log_path(log_file)
    resolved_path.parent.mkdir(parents=True, exist_ok=True)
    numeric_level = _parse_log_level(level)

    root_logger = logging.getLogger()
    existing_managed = _find_matching_managed_handlers(
        root_logger=root_logger,
        resolved_path=resolved_path,
        max_bytes=max_bytes,
        backup_count=backup_count,
    )
    if existing_managed is not None:
        root_logger.setLevel(numeric_level)
        for handler in existing_managed:
            handler.setLevel(numeric_level)
        return root_logger

    # Close only prior managed handlers so non-managed handlers (e.g. pytest caplog) stay intact.
    for handler in list(root_logger.handlers):
        if _is_managed_handler(handler):
            root_logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass

    formatter = JsonFormatter()

    file_handler = _SafeRotatingFileHandler(
        filename=str(resolved_path),
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(formatter)
    setattr(file_handler, _MANAGED_ATTR, True)

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setLevel(numeric_level)
    stream_handler.setFormatter(formatter)
    setattr(stream_handler, _MANAGED_ATTR, True)

    root_logger.setLevel(numeric_level)
    root_logger.addHandler(file_handler)
    root_logger.addHandler(stream_handler)
    return root_logger


def get_logger(name: str) -> logging.Logger:
    """Return a named standard library logger instance."""
    return logging.getLogger(name)


class _LatencyContextManager:
    """Sync and async context manager that measures and logs stage execution latency."""

    def __init__(
        self,
        stage: str,
        event: Optional[str] = None,
        meta: Optional[Dict[str, Any]] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.stage: str = stage
        self.event: str = event or f"{stage}_completed"
        self.meta: Dict[str, Any] = meta if meta is not None else {}
        self.logger: logging.Logger = logger or get_logger(f"ntu_edubot.{stage}")
        self._start: Optional[float] = None
        self._span_cm: Optional[Any] = None
        self._span: Optional[Any] = None

    def __enter__(self) -> Dict[str, Any]:
        """Start timing, open a child OpenTelemetry span, and expose mutable metadata."""
        self._start = time.perf_counter()
        try:
            from app.core.telemetry import start_span

            self._span_cm = start_span(
                self.stage,
                attributes={"stage": self.stage, "event": self.event},
            )
            self._span = self._span_cm.__enter__()
        except Exception:
            self._span_cm = None
            self._span = None
        return self.meta

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_val: Optional[BaseException],
        exc_tb: Any,
    ) -> bool:
        """Compute elapsed latency, close OpenTelemetry span, and emit structured JSON log."""
        start = self._start if self._start is not None else time.perf_counter()
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)

        log_level = logging.INFO
        extra: Dict[str, Any] = {
            "event": self.event,
            "stage": self.stage,
            "latency_ms": latency_ms,
            "status": "ok",
            "meta": self.meta,
        }

        if exc_type is GeneratorExit:
            extra["meta"] = {**self.meta, "client_closed": True}
        elif exc_type is not None:
            log_level = logging.ERROR
            extra["status"] = "error"
            extra["error"] = f"{exc_type.__name__}: {exc_val}"

        if self._span is not None:
            try:
                from app.core.telemetry import set_span_attributes

                span_meta = extra["meta"] if exc_type is GeneratorExit else self.meta
                set_span_attributes(self._span, span_meta)
            except Exception:
                pass

        if self._span_cm is not None:
            try:
                # GeneratorExit represents normal SSE client disconnect, not a server error.
                span_exc_type = None if exc_type is GeneratorExit else exc_type
                span_exc_val = None if exc_type is GeneratorExit else exc_val
                span_exc_tb = None if exc_type is GeneratorExit else exc_tb
                self._span_cm.__exit__(span_exc_type, span_exc_val, span_exc_tb)
            except Exception:
                pass
            finally:
                self._span_cm = None
                self._span = None

        self.logger.log(log_level, self.event, extra=extra)
        return False

    async def __aenter__(self) -> Dict[str, Any]:
        """Async entry point delegating to __enter__."""
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_val: Optional[BaseException],
        exc_tb: Any,
    ) -> bool:
        """Async exit point delegating to __exit__."""
        return self.__exit__(exc_type, exc_val, exc_tb)


def log_latency(
    stage: str,
    event: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
    logger: Optional[logging.Logger] = None,
) -> _LatencyContextManager:
    """Create a sync/async context manager that logs execution duration in milliseconds."""
    return _LatencyContextManager(
        stage=stage,
        event=event,
        meta=meta,
        logger=logger,
    )
