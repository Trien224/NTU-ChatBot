"""Unit and integration tests for structured JSON logging (`app.core.logging`)."""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import logging.handlers
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.logging import (  # noqa: E402
    REDACTED_VALUE,
    JsonFormatter,
    _sanitize_meta,
    get_logger,
    log_latency,
    request_id_ctx,
    setup_logging,
)

REQUIRED_LOG_KEYS = {
    "timestamp",
    "level",
    "logger",
    "request_id",
    "event",
    "stage",
    "latency_ms",
    "status",
    "meta",
}


class _MemoryJsonHandler(logging.Handler):
    """In-memory logging handler capturing formatted JSON strings and parsed dicts."""

    def __init__(self, formatter: Optional[logging.Formatter] = None) -> None:
        super().__init__()
        self.lines: List[str] = []
        self.records: List[Dict[str, Any]] = []
        self.setFormatter(formatter or JsonFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        formatted = self.format(record)
        self.lines.append(formatted)
        self.records.append(json.loads(formatted))


@contextmanager
def _isolated_json_logger(
    name: str,
) -> Generator[Tuple[logging.Logger, _MemoryJsonHandler], None, None]:
    """Provide an isolated non-propagating logger with an in-memory JSON handler."""
    logger = logging.getLogger(name)
    orig_level = logger.level
    orig_propagate = logger.propagate
    orig_handlers = list(logger.handlers)

    handler = _MemoryJsonHandler()
    logger.handlers = [handler]
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    try:
        yield logger, handler
    finally:
        logger.handlers.clear()
        for existing in orig_handlers:
            logger.addHandler(existing)
        logger.setLevel(orig_level)
        logger.propagate = orig_propagate
        handler.close()


@contextmanager
def _restore_root_logging() -> Generator[None, None, None]:
    """Snapshot and restore root logger handlers/level; close temp handlers for Windows."""
    root_logger = logging.getLogger()
    orig_level = root_logger.level
    orig_handlers = list(root_logger.handlers)

    orig_managed_rfh = next(
        (
            h
            for h in orig_handlers
            if getattr(h, "_ntu_managed", False)
            and isinstance(h, logging.handlers.RotatingFileHandler)
        ),
        None,
    )
    orig_rfh_spec: Optional[Tuple[str, int, int]] = None
    if orig_managed_rfh is not None:
        orig_rfh_spec = (
            orig_managed_rfh.baseFilename,
            orig_managed_rfh.maxBytes,
            orig_managed_rfh.backupCount,
        )

    try:
        yield
    finally:
        for handler in list(root_logger.handlers):
            if getattr(handler, "_ntu_managed", False):
                root_logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass

        for orig_handler in orig_handlers:
            if getattr(orig_handler, "_ntu_managed", False):
                continue
            if orig_handler not in root_logger.handlers:
                root_logger.addHandler(orig_handler)

        if orig_rfh_spec is not None:
            orig_file, orig_max_bytes, orig_backup_count = orig_rfh_spec
            level_name = (
                logging.getLevelName(orig_level)
                if orig_level != logging.NOTSET
                else "INFO"
            )
            setup_logging(
                log_file=orig_file,
                level=level_name,
                max_bytes=orig_max_bytes,
                backup_count=orig_backup_count,
            )

        root_logger.setLevel(orig_level)


def _assert_utc_iso8601(ts: str) -> None:
    """Assert timestamp is an ISO-8601 UTC string ending in Z or +00:00."""
    assert ts.endswith("Z") or ts.endswith("+00:00"), f"Timestamp not UTC: {ts}"
    parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == timedelta(0)


def _assert_redacted_string(value: Any, secret_fragment: str) -> None:
    """Assert a standalone secret string has been redacted to REDACTED_VALUE."""
    assert value == REDACTED_VALUE
    assert secret_fragment not in value


# ==============================================================================
# 1. JsonFormatter Tests
# ==============================================================================


def test_json_formatter_single_line_required_keys_and_vietnamese_utf8() -> None:
    """JsonFormatter outputs single-line UTF-8 JSON with all required keys and no error on ok."""
    vietnamese_text = "Quy chế Đào tạo Trường Đại học Nguyễn Trãi"
    formatter = JsonFormatter()
    token = request_id_ctx.set("req-utf8-001")
    try:
        record = logging.LogRecord(
            name="ntu_edubot.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg="Tra cứu: %s",
            args=(vietnamese_text,),
            exc_info=None,
        )
        record.event = vietnamese_text
        record.stage = "vector"
        record.latency_ms = 14.25
        record.meta = {"title": vietnamese_text, "chunks_found": 3}

        formatted = formatter.format(record)
    finally:
        request_id_ctx.reset(token)

    assert "\n" not in formatted
    assert len(formatted.splitlines()) == 1
    assert vietnamese_text in formatted

    payload = json.loads(formatted)
    assert REQUIRED_LOG_KEYS.issubset(payload.keys())
    _assert_utc_iso8601(payload["timestamp"])
    assert payload["level"] == "INFO"
    assert payload["logger"] == "ntu_edubot.test"
    assert payload["request_id"] == "req-utf8-001"
    assert payload["event"] == vietnamese_text
    assert payload["stage"] == "vector"
    assert payload["latency_ms"] == 14.25
    assert payload["status"] == "ok"
    assert payload["meta"] == {"title": vietnamese_text, "chunks_found": 3}
    assert "error" not in payload


def test_json_formatter_defaults_and_multiline_message_stays_single_line() -> None:
    """JsonFormatter handles default fields and escapes embedded newlines to stay 1-line."""
    formatter = JsonFormatter()
    multiline_msg = "Dòng 1: Thông báo\nDòng 2: Đại học Nguyễn Trãi"
    record = logging.LogRecord(
        name="ntu_edubot.defaults",
        level=logging.INFO,
        pathname=__file__,
        lineno=20,
        msg=multiline_msg,
        args=(),
        exc_info=None,
    )

    formatted = formatter.format(record)
    assert "\n" not in formatted
    assert len(formatted.splitlines()) == 1

    payload = json.loads(formatted)
    assert REQUIRED_LOG_KEYS.issubset(payload.keys())
    assert payload["request_id"] == "-"
    assert payload["event"] == multiline_msg
    assert payload["stage"] is None
    assert payload["latency_ms"] is None
    assert payload["status"] == "ok"
    assert payload["meta"] == {}
    assert "error" not in payload


def test_json_formatter_includes_error_on_exception_and_error_records() -> None:
    """JsonFormatter emits error field and status='error' when exc_info or error is present."""
    with _isolated_json_logger("test.ntu.formatter_error") as (logger, handler):
        try:
            raise ValueError("Lỗi tham số đầu vào")
        except ValueError:
            logger.exception(
                "Xử lý thất bại",
                extra={"event": "parse_failed", "stage": "ocr"},
            )

        logger.error(
            "Timeout upstream",
            extra={
                "event": "llm_timeout",
                "stage": "llm",
                "status": "error",
                "error": "TimeoutError: deadline exceeded",
            },
        )

    assert len(handler.lines) == 2
    for line in handler.lines:
        assert "\n" not in line
        assert len(line.splitlines()) == 1

    exc_payload, err_payload = handler.records
    assert exc_payload["level"] == "ERROR"
    assert exc_payload["status"] == "error"
    assert exc_payload["event"] == "parse_failed"
    assert "ValueError" in exc_payload["error"]
    assert "Lỗi tham số đầu vào" in exc_payload["error"]

    assert err_payload["level"] == "ERROR"
    assert err_payload["status"] == "error"
    assert err_payload["event"] == "llm_timeout"
    assert "TimeoutError" in err_payload["error"]


# ==============================================================================
# 2. request_id_ctx Async Isolation Tests
# ==============================================================================


async def test_request_id_ctx_async_isolation() -> None:
    """Concurrent asyncio tasks preserve isolated request_id values across awaits and reset."""
    assert request_id_ctx.get() == "-"

    async def _worker(
        logger: logging.Logger,
        req_id: str,
        delay: float,
    ) -> None:
        token = request_id_ctx.set(req_id)
        try:
            logger.info("start", extra={"event": "task_start", "meta": {"owner": req_id}})
            await asyncio.sleep(delay)
            assert request_id_ctx.get() == req_id
            logger.info("middle", extra={"event": "task_mid", "meta": {"owner": req_id}})
            await asyncio.sleep(delay)
            assert request_id_ctx.get() == req_id
            logger.info("end", extra={"event": "task_end", "meta": {"owner": req_id}})
        finally:
            request_id_ctx.reset(token)

    with _isolated_json_logger("test.ntu.async_isolation") as (logger, handler):
        specs = [
            ("req-task-alpha", 0.025),
            ("req-task-beta", 0.005),
            ("req-task-gamma", 0.015),
            ("req-task-delta", 0.010),
        ]
        await asyncio.gather(*(_worker(logger, req_id, delay) for req_id, delay in specs))

    assert len(handler.records) == 12
    counts: Dict[str, int] = {req_id: 0 for req_id, _ in specs}
    for rec in handler.records:
        owner = rec["meta"]["owner"]
        assert rec["request_id"] == owner
        counts[owner] += 1

    assert all(count == 3 for count in counts.values())
    assert request_id_ctx.get() == "-"


# ==============================================================================
# 3. log_latency Sync & Async Tests
# ==============================================================================


def test_log_latency_sync_ok_and_mutable_meta() -> None:
    """Sync log_latency captures latency_ms rounded to <=2 decimals, mutable meta, status='ok'."""
    with _isolated_json_logger("test.ntu.latency_sync_ok") as (logger, handler):
        with log_latency("ocr", event="test_ocr", meta={"tier": "tier2"}, logger=logger) as m:
            m["char_count"] = 120

    assert len(handler.records) == 1
    rec = handler.records[0]
    assert rec["status"] == "ok"
    assert rec["stage"] == "ocr"
    assert rec["event"] == "test_ocr"
    assert isinstance(rec["latency_ms"], float)
    assert rec["latency_ms"] >= 0.0
    assert round(rec["latency_ms"], 2) == rec["latency_ms"]
    assert rec["meta"] == {"tier": "tier2", "char_count": 120}
    assert "error" not in rec


def test_log_latency_sync_error_logs_and_reraises() -> None:
    """Sync log_latency logs status='error' with exception name and re-raises untouched."""
    with _isolated_json_logger("test.ntu.latency_sync_err") as (logger, handler):
        with pytest.raises(ValueError, match="corrupted pdf stream"):
            with log_latency("ocr", event="test_ocr_fail", meta={"tier": "tier1"}, logger=logger) as m:
                m["page"] = 2
                raise ValueError("corrupted pdf stream")

    assert len(handler.records) == 1
    rec = handler.records[0]
    assert rec["level"] == "ERROR"
    assert rec["status"] == "error"
    assert rec["stage"] == "ocr"
    assert rec["event"] == "test_ocr_fail"
    assert "ValueError" in rec["error"]
    assert "corrupted pdf stream" in rec["error"]
    assert rec["meta"] == {"tier": "tier1", "page": 2}
    assert isinstance(rec["latency_ms"], float)
    assert round(rec["latency_ms"], 2) == rec["latency_ms"]


async def test_log_latency_async_ok_and_error() -> None:
    """Async log_latency works for both ok and error paths and re-raises RuntimeError."""
    with _isolated_json_logger("test.ntu.latency_async") as (logger, handler):
        async with log_latency(
            "llm",
            event="test_llm",
            meta={"model": "gemini-2.5-flash"},
            logger=logger,
        ) as m:
            await asyncio.sleep(0.01)
            m["output_chars"] = 64

        with pytest.raises(RuntimeError, match="gemini upstream failed"):
            async with log_latency(
                "llm",
                event="test_llm_fail",
                meta={"model": "gemini-2.5-flash"},
                logger=logger,
            ) as m_err:
                await asyncio.sleep(0.005)
                m_err["attempt"] = 1
                raise RuntimeError("gemini upstream failed")

    assert len(handler.records) == 2
    ok_rec, err_rec = handler.records

    assert ok_rec["status"] == "ok"
    assert ok_rec["stage"] == "llm"
    assert ok_rec["event"] == "test_llm"
    assert ok_rec["meta"] == {"model": "gemini-2.5-flash", "output_chars": 64}
    assert isinstance(ok_rec["latency_ms"], float)
    assert round(ok_rec["latency_ms"], 2) == ok_rec["latency_ms"]
    assert "error" not in ok_rec

    assert err_rec["level"] == "ERROR"
    assert err_rec["status"] == "error"
    assert err_rec["stage"] == "llm"
    assert err_rec["event"] == "test_llm_fail"
    assert "RuntimeError" in err_rec["error"]
    assert "gemini upstream failed" in err_rec["error"]
    assert err_rec["meta"] == {"model": "gemini-2.5-flash", "attempt": 1}
    assert isinstance(err_rec["latency_ms"], float)


def test_log_latency_default_logger_and_caplog(caplog: pytest.LogCaptureFixture) -> None:
    """log_latency defaults to ntu_edubot.<stage> logger when logger=None and formats cleanly."""
    with caplog.at_level(logging.INFO, logger="ntu_edubot.vector"):
        with log_latency("vector") as m:
            m["chunks_found"] = 5

    matching = [rec for rec in caplog.records if rec.name == "ntu_edubot.vector"]
    assert len(matching) == 1
    payload = json.loads(JsonFormatter().format(matching[0]))
    assert payload["stage"] == "vector"
    assert payload["status"] == "ok"
    assert payload["event"]
    assert payload["meta"] == {"chunks_found": 5}


# ==============================================================================
# 4. _sanitize_meta Tests
# ==============================================================================


def test_sanitize_meta_none_and_safe_fields() -> None:
    """_sanitize_meta returns {} for None and preserves safe diagnostic fields."""
    assert _sanitize_meta(None) == {}
    assert _sanitize_meta({}) == {}

    safe_meta: Dict[str, Any] = {
        "model": "gemini-2.5-flash",
        "tier": "tier2",
        "chunks_found": 7,
        "cached": False,
        "score": 0.92,
    }
    assert _sanitize_meta(safe_meta) == safe_meta


def test_sanitize_meta_redacts_sensitive_keys_nested_lists_and_secrets() -> None:
    """_sanitize_meta recursively redacts sensitive keys and secret patterns without mutating input."""
    raw_meta: Dict[str, Any] = {
        "GEMINI_API_KEYS": ["AIzaSyDummyGeminiKeyOne1234567890", "AIzaSyDummyGeminiKeyTwo1234567890"],
        "SERVICE_API_KEY": "service-secret-xyz",
        "ADMIN_PIN": "202699",
        "api_key": "raw-api-key",
        "access_token": "tok-abc-123",
        "client_secret": "sec-xyz-456",
        "password": "super-secret-password",
        "Authorization": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig",
        "model": "gemini-2.5-flash",
        "tier": "tier2",
        "chunks_found": 4,
        "nested": {
            "service_token": "internal-tok",
            "user_Pin": "1234",
            "sub_dict": {
                "private_key": "pem-data",
                "safe_count": 10,
            },
        },
        "items": [
            {"client_secret": "item-secret", "tier": "tier1"},
            {"Authorization": "Basic abc", "chunks_found": 2},
        ],
        "bearer_leak": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.aaa.bbb",
        "aiza_leak": "AIzaSyDummyLeakedGeminiKey123456789",
        "raw_list": [
            "safe_note",
            "Bearer eyJhbGciOiJIUzI1NiJ9.ccc.ddd",
            "AIzaSyDummyListGeminiKey1234567890",
        ],
    }
    snapshot = copy.deepcopy(raw_meta)

    sanitized = _sanitize_meta(raw_meta)

    # Caller's dict and nested structures must never be mutated
    assert raw_meta == snapshot

    for sensitive_key in (
        "GEMINI_API_KEYS",
        "SERVICE_API_KEY",
        "ADMIN_PIN",
        "api_key",
        "access_token",
        "client_secret",
        "password",
        "Authorization",
    ):
        assert sanitized[sensitive_key] == REDACTED_VALUE

    assert sanitized["model"] == "gemini-2.5-flash"
    assert sanitized["tier"] == "tier2"
    assert sanitized["chunks_found"] == 4

    assert sanitized["nested"]["service_token"] == REDACTED_VALUE
    assert sanitized["nested"]["user_Pin"] == REDACTED_VALUE
    assert sanitized["nested"]["sub_dict"]["private_key"] == REDACTED_VALUE
    assert sanitized["nested"]["sub_dict"]["safe_count"] == 10

    assert sanitized["items"][0]["client_secret"] == REDACTED_VALUE
    assert sanitized["items"][0]["tier"] == "tier1"
    assert sanitized["items"][1]["Authorization"] == REDACTED_VALUE
    assert sanitized["items"][1]["chunks_found"] == 2

    _assert_redacted_string(sanitized["bearer_leak"], "eyJhbGci")
    _assert_redacted_string(sanitized["aiza_leak"], "AIzaSy")
    assert sanitized["raw_list"][0] == "safe_note"
    _assert_redacted_string(sanitized["raw_list"][1], "eyJhbGci")
    _assert_redacted_string(sanitized["raw_list"][2], "AIzaSy")


# ==============================================================================
# 5. RotatingFileHandler & setup_logging Tests
# ==============================================================================


def test_setup_logging_creates_dir_writes_utf8_json_and_rotates(tmp_path: Path) -> None:
    """setup_logging creates missing parent directories, writes UTF-8 JSON, and rotates backups."""
    log_path = tmp_path / "nested" / "sub" / "app.log"
    vietnamese_event = "Truy vấn quy chế Đại học Nguyễn Trãi"

    with _restore_root_logging():
        setup_logging(log_file=str(log_path), level="INFO", max_bytes=300, backup_count=2)
        assert log_path.parent.exists()
        assert log_path.parent.is_dir()

        logger = get_logger("test.ntu.rotation")
        assert logger is logging.getLogger("test.ntu.rotation")

        for idx in range(6):
            logger.info(
                f"{vietnamese_event} #{idx}",
                extra={"stage": "rag", "meta": {"index": idx, "note": vietnamese_event}},
            )

        for handler in logging.getLogger().handlers:
            if getattr(handler, "_ntu_managed", False):
                handler.flush()

        backup_1 = Path(f"{log_path}.1")
        backup_3 = Path(f"{log_path}.3")
        assert log_path.exists()
        assert backup_1.exists(), "Expected RotatingFileHandler to create .1 backup file"
        assert not backup_3.exists(), "backup_count=2 must prevent .3 backup file"

        all_lines: List[str] = []
        for candidate in (backup_1, log_path):
            raw_text = candidate.read_text(encoding="utf-8")
            assert vietnamese_event in raw_text
            all_lines.extend(line for line in raw_text.splitlines() if line.strip())

        assert len(all_lines) >= 2
        for line in all_lines:
            parsed = json.loads(line)
            assert REQUIRED_LOG_KEYS.issubset(parsed.keys())
            assert vietnamese_event in parsed["event"]


def test_setup_logging_is_idempotent_and_preserves_caplog(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Repeated setup_logging calls do not duplicate handlers and preserve pytest caplog."""
    log_path = tmp_path / "idempotent" / "app.log"

    with _restore_root_logging():
        with caplog.at_level(logging.INFO):
            root_logger = setup_logging(
                log_file=str(log_path),
                level="INFO",
                max_bytes=4096,
                backup_count=2,
            )
            setup_logging(log_file=str(log_path), level="INFO", max_bytes=4096, backup_count=2)
            setup_logging(log_file=str(log_path), level="DEBUG", max_bytes=4096, backup_count=2)

            managed = [
                h for h in root_logger.handlers if getattr(h, "_ntu_managed", False)
            ]
            managed_files = [
                h for h in managed if isinstance(h, logging.handlers.RotatingFileHandler)
            ]
            managed_streams = [
                h
                for h in managed
                if isinstance(h, logging.StreamHandler)
                and not isinstance(h, logging.FileHandler)
            ]

            assert len(managed_files) == 1
            assert len(managed_streams) == 1
            assert isinstance(managed_files[0].formatter, JsonFormatter)
            assert isinstance(managed_streams[0].formatter, JsonFormatter)
            assert caplog.handler in root_logger.handlers

            get_logger("test.ntu.idempotent").info(
                "Kiểm tra idempotent",
                extra={"stage": "http"},
            )
            managed_files[0].flush()

        lines = [
            line
            for line in log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(lines) == 1
        assert json.loads(lines[0])["event"] == "Kiểm tra idempotent"
        assert any(rec.getMessage() == "Kiểm tra idempotent" for rec in caplog.records)


def test_setup_logging_reconfigures_cleanly_on_new_path(tmp_path: Path) -> None:
    """Reconfiguring setup_logging to a new path closes the old managed file handler cleanly."""
    first_log = tmp_path / "first" / "a.log"
    second_log = tmp_path / "second" / "b.log"

    with _restore_root_logging():
        setup_logging(log_file=str(first_log), level="INFO", max_bytes=2048, backup_count=1)
        logger = get_logger("test.ntu.reconfig")
        logger.info("first-target")

        setup_logging(log_file=str(second_log), level="INFO", max_bytes=4096, backup_count=2)
        logger.info("second-target")

        root_logger = logging.getLogger()
        managed = [h for h in root_logger.handlers if getattr(h, "_ntu_managed", False)]
        managed_files = [
            h for h in managed if isinstance(h, logging.handlers.RotatingFileHandler)
        ]
        assert len(managed_files) == 1
        assert Path(managed_files[0].baseFilename).resolve() == second_log.resolve()
        managed_files[0].flush()

        first_lines = [
            line
            for line in first_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        second_lines = [
            line
            for line in second_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(first_lines) == 1
        assert json.loads(first_lines[0])["event"] == "first-target"
        assert len(second_lines) == 1
        assert json.loads(second_lines[0])["event"] == "second-target"


# ==============================================================================
# 6. FastAPI X-Request-ID Integration Tests (Middleware in app.main)
# ==============================================================================


def test_request_id_header_generated_and_distinct(client: TestClient) -> None:
    """Requests without X-Request-ID receive distinct generated X-Request-ID response headers."""
    resp1 = client.get("/api/v1/voice/config")
    resp2 = client.get("/api/v1/voice/config")

    assert resp1.status_code == 200
    assert resp2.status_code == 200

    rid1 = resp1.headers.get("X-Request-ID", "").strip()
    rid2 = resp2.headers.get("X-Request-ID", "").strip()
    assert rid1
    assert rid2
    assert rid1 != rid2
    assert request_id_ctx.get() == "-"


def test_request_id_header_propagated_and_context_reset(client: TestClient) -> None:
    """Incoming X-Request-ID is echoed in response and request_id_ctx resets to '-' afterward."""
    custom_req_id = "custom-ntu-req-123"
    resp = client.get("/api/v1/voice/config", headers={"X-Request-ID": custom_req_id})

    assert resp.status_code == 200
    assert resp.headers.get("X-Request-ID") == custom_req_id
    assert request_id_ctx.get() == "-"
