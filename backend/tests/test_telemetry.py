"""Tests for OpenTelemetry local JSONL tracing, fail-open OTLP, GenAI usage, and /admin/traces."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any, AsyncGenerator, Dict, Generator, List
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from google.genai import types
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.core.key_manager import key_manager  # noqa: E402
from app.core.logging import REDACTED_VALUE, log_latency, request_id_ctx  # noqa: E402
from app.core.telemetry import (  # noqa: E402
    MODEL_PRICING_PER_MILLION_USD,
    LocalJsonlSpanProcessor,
    init_telemetry,
    is_otlp_configured,
    read_grouped_traces,
    record_llm_usage,
    shutdown_telemetry,
    start_span,
)
from app.services.llm.llm import GeminiLLM  # noqa: E402


@pytest.fixture
def isolated_otel_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Path, None, None]:
    """Point OpenTelemetry at a temporary JSONL file and restore test session state afterward."""
    trace_path = tmp_path / "otel_traces.jsonl"
    prev_file = settings.OTEL_TRACE_FILE
    monkeypatch.setattr(settings, "OTEL_ENABLED", True)
    monkeypatch.setattr(settings, "OTEL_TRACE_FILE", str(trace_path))
    monkeypatch.setattr(settings, "OTEL_EXPORTER_OTLP_ENDPOINT", "")
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "")
    init_telemetry(trace_file=trace_path, force_reinit=True)
    try:
        yield trace_path
    finally:
        settings.OTEL_TRACE_FILE = prev_file
        init_telemetry(trace_file=prev_file, force_reinit=True)


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    """Parse all JSON lines from an OTEL JSONL trace file."""
    assert path.is_file(), f"Expected trace file {path} to exist"
    rows: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


# ==============================================================================
# 1. LocalJsonlSpanProcessor Format, Cost Calculation, Rotation & Redaction
# ==============================================================================


def test_local_jsonl_span_processor_writes_hierarchy_usage_and_redacts_secrets(
    isolated_otel_file: Path,
) -> None:
    """Verify JSONL spans record parent_span_id, gen_ai.usage.* cost, and redact all secrets."""
    secret_aiza = "AIzaSySecretUnitTestGeminiKey1234567890"
    secret_bearer = "Bearer eyJhbGciOiJIUzI1NiJ9.payload.signature"
    secret_pin = "998877"
    secret_pw = "super-secret-password"

    token = request_id_ctx.set("req-otel-001")
    try:
        with start_span(
            "chat.turn",
            attributes={"session_id": "sess-otel-1", "student_id": "SV2026", "route": "regulation_rag"},
            is_root_turn=True,
        ):
            with start_span(
                "llm",
                attributes={
                    "api_key": secret_aiza,
                    "access_token": "tok-leak-value",
                    "admin_pin": secret_pin,
                    "client_secret": "langfuse-secret-leak",
                    "password": secret_pw,
                    "Authorization": secret_bearer,
                    "mixed_note": f"Header {secret_bearer} and key {secret_aiza}",
                },
            ) as llm_span:
                usage = record_llm_usage(
                    llm_span,
                    model="gemini-2.5-flash",
                    input_tokens=1000,
                    output_tokens=200,
                    cached_tokens=100,
                    total_tokens=1200,
                )
    finally:
        request_id_ctx.reset(token)

    rates = MODEL_PRICING_PER_MILLION_USD["gemini-2.5-flash"]
    expected_cost = round(
        ((900 * rates["input"]) + (100 * rates["cached"]) + (200 * rates["output"])) / 1_000_000.0,
        8,
    )
    assert usage["gen_ai.usage.estimated_cost_usd"] == expected_cost

    rows = _read_jsonl(isolated_otel_file)
    assert len(rows) == 2

    by_name = {r["name"]: r for r in rows}
    root = by_name["chat.turn"]
    child = by_name["llm"]

    assert len(root["trace_id"]) == 32
    assert root["trace_id"] == child["trace_id"]
    assert len(root["span_id"]) == 16
    assert len(child["span_id"]) == 16
    assert root["parent_span_id"] is None
    assert child["parent_span_id"] == root["span_id"]
    assert root["start_time_iso"].endswith("Z")
    assert isinstance(child["duration_ms"], (int, float)) and child["duration_ms"] >= 0
    assert root["status"] == "OK" and child["status"] == "OK"

    attrs = child["attributes"]
    assert attrs["request_id"] == "req-otel-001"
    assert attrs["gen_ai.request.model"] == "gemini-2.5-flash"
    assert attrs["gen_ai.usage.input_tokens"] == 1000
    assert attrs["gen_ai.usage.output_tokens"] == 200
    assert attrs["gen_ai.usage.total_tokens"] == 1200
    assert attrs["gen_ai.usage.cached_tokens"] == 100
    assert attrs["gen_ai.usage.estimated_cost_usd"] == expected_cost

    for sensitive_key in (
        "api_key",
        "access_token",
        "admin_pin",
        "client_secret",
        "password",
        "Authorization",
    ):
        assert attrs[sensitive_key] == REDACTED_VALUE

    raw_text = isolated_otel_file.read_text(encoding="utf-8")
    assert secret_aiza not in raw_text
    assert "tok-leak-value" not in raw_text
    assert secret_pin not in raw_text
    assert secret_pw not in raw_text
    assert "langfuse-secret-leak" not in raw_text
    assert "eyJhbGciOi" not in raw_text


def test_local_jsonl_span_processor_rotates_files(tmp_path: Path) -> None:
    """LocalJsonlSpanProcessor rotates trace files when reaching max_bytes."""
    trace_file = tmp_path / "rotate_traces.jsonl"
    processor = LocalJsonlSpanProcessor(trace_file, max_bytes=1024, backup_count=2)

    fake_ctx = MagicMock(trace_id=0x1234, span_id=0xABCD)
    fake_status = MagicMock(status_code=MagicMock(name="OK"))
    fake_status.status_code.name = "OK"

    for i in range(12):
        fake_span = MagicMock()
        fake_span.get_span_context.return_value = fake_ctx
        fake_span.parent = None
        fake_span.name = f"span.rotate.{i}"
        fake_span.start_time = 1_700_000_000_000_000_000
        fake_span.end_time = 1_700_000_000_050_000_000
        fake_span.status = fake_status
        fake_span.attributes = {"payload": "Quy chế NTU " + ("x" * 220)}
        processor.on_end(fake_span)

    processor.shutdown()
    assert trace_file.is_file()
    assert Path(f"{trace_file}.1").is_file()
    assert not Path(f"{trace_file}.3").exists()


# ==============================================================================
# 2. Fail-Open Behavior Without Langfuse Keys / OTLP Errors
# ==============================================================================


def test_telemetry_fail_open_without_langfuse_keys_or_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When LANGFUSE_* and OTLP endpoint are empty, OTLPSpanExporter is never instantiated."""
    trace_path = tmp_path / "fail_open.jsonl"
    monkeypatch.setattr(settings, "OTEL_ENABLED", True)
    monkeypatch.setattr(settings, "OTEL_TRACE_FILE", str(trace_path))
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "")
    monkeypatch.setattr(settings, "OTEL_EXPORTER_OTLP_ENDPOINT", "")

    import opentelemetry.exporter.otlp.proto.http.trace_exporter as otlp_mod

    exporter_calls = 0

    def _forbidden_exporter(*args: Any, **kwargs: Any) -> Any:
        nonlocal exporter_calls
        exporter_calls += 1
        raise AssertionError("OTLPSpanExporter must not be constructed without keys")

    monkeypatch.setattr(otlp_mod, "OTLPSpanExporter", _forbidden_exporter)

    try:
        provider = init_telemetry(trace_file=trace_path, force_reinit=True)
        assert provider is not None
        assert exporter_calls == 0
        assert is_otlp_configured() is False

        with start_span("local.only", attributes={"route": "greeting"}):
            pass

        rows = _read_jsonl(trace_path)
        assert len(rows) == 1
        assert rows[0]["name"] == "local.only"
    finally:
        shutdown_telemetry()
        init_telemetry(trace_file=settings.OTEL_TRACE_FILE, force_reinit=True)


def test_telemetry_fail_open_when_otlp_exporter_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If OTLPSpanExporter construction fails with network/config error, local tracing stays up."""
    trace_path = tmp_path / "fail_open_err.jsonl"
    monkeypatch.setattr(settings, "OTEL_ENABLED", True)
    monkeypatch.setattr(settings, "OTEL_TRACE_FILE", str(trace_path))
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk-lf-test-123")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk-lf-test-456")

    import opentelemetry.exporter.otlp.proto.http.trace_exporter as otlp_mod

    def _broken_exporter(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Simulated unreachable Langfuse endpoint")

    monkeypatch.setattr(otlp_mod, "OTLPSpanExporter", _broken_exporter)

    try:
        provider = init_telemetry(trace_file=trace_path, force_reinit=True)
        assert provider is not None
        assert is_otlp_configured() is False

        with start_span("local.resilient"):
            pass

        rows = _read_jsonl(trace_path)
        assert len(rows) == 1
        assert rows[0]["name"] == "local.resilient"
    finally:
        shutdown_telemetry()
        init_telemetry(trace_file=settings.OTEL_TRACE_FILE, force_reinit=True)


# ==============================================================================
# 3. log_latency Child Spans & GeminiLLM usage_metadata Integration
# ==============================================================================


async def test_log_latency_creates_nested_otel_spans_and_captures_errors(
    isolated_otel_file: Path,
) -> None:
    """log_latency creates child spans with request_id and marks status='ERROR' cleanly."""
    token = request_id_ctx.set("req-latency-span")
    try:
        with start_span("chat.turn", is_root_turn=True):
            async with log_latency(stage="vector", meta={"chunks_found": 4}):
                pass
            with pytest.raises(ValueError, match="boom"):
                with log_latency(stage="rerank", meta={"input_count": 4}):
                    raise ValueError("boom")
    finally:
        request_id_ctx.reset(token)

    rows = _read_jsonl(isolated_otel_file)
    by_name = {r["name"]: r for r in rows}
    assert by_name["vector"]["parent_span_id"] == by_name["chat.turn"]["span_id"]
    assert by_name["vector"]["attributes"]["chunks_found"] == 4
    assert by_name["vector"]["attributes"]["request_id"] == "req-latency-span"
    assert by_name["rerank"]["status"] == "ERROR"
    assert by_name["rerank"]["attributes"]["error.type"] == "ValueError"


@pytest.mark.parametrize("stream_mode", [False, True], ids=["answer", "stream"])
async def test_gemini_llm_records_usage_metadata_to_otel_span(
    stream_mode: bool,
    isolated_otel_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GeminiLLM reads usage_metadata and populates gen_ai.usage.* on the llm span."""
    monkeypatch.setattr(settings, "ENABLE_PROMPT_CACHING", False)

    resp = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text="Theo Điều 12, học bổng Giỏi cần GPA >= 3.20.")],
                )
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=900,
            candidates_token_count=120,
            total_token_count=1020,
            cached_content_token_count=0,
        ),
    )

    class _FakeModels:
        async def generate_content(self, **kwargs: Any) -> Any:
            return resp

        async def generate_content_stream(self, **kwargs: Any) -> AsyncGenerator[Any, None]:
            async def _gen() -> AsyncGenerator[Any, None]:
                yield resp

            return _gen()

    class _FakeClient:
        def __init__(self) -> None:
            self.aio = MagicMock(models=_FakeModels())

    fake_client = _FakeClient()
    monkeypatch.setattr(key_manager, "_keys", ["AIzaSyFakeOtelLlmTestKey1234567890"])
    monkeypatch.setattr(key_manager, "_index", 0)
    monkeypatch.setattr(key_manager, "_cooldowns", {})
    monkeypatch.setattr(key_manager, "get_client", lambda api_key=None: fake_client)

    llm = GeminiLLM(model="gemini-2.5-flash")
    token = request_id_ctx.set(f"req-llm-{stream_mode}")
    try:
        with start_span("chat.turn", is_root_turn=True):
            if stream_mode:
                parts: List[str] = []
                async for piece in llm.generate_stream("Học bổng Giỏi?", "Điều 12: GPA >= 3.20"):
                    parts.append(piece)
                output_text = "".join(parts)
            else:
                output_text = await llm.generate_answer("Học bổng Giỏi?", "Điều 12: GPA >= 3.20")
    finally:
        request_id_ctx.reset(token)

    assert "3.20" in output_text
    rows = _read_jsonl(isolated_otel_file)
    llm_row = next(r for r in rows if r["name"] == "llm")
    attrs = llm_row["attributes"]
    assert attrs["gen_ai.request.model"] == "gemini-2.5-flash"
    assert attrs["gen_ai.usage.input_tokens"] == 900
    assert attrs["gen_ai.usage.output_tokens"] == 120
    assert attrs["gen_ai.usage.total_tokens"] == 1020
    assert attrs["gen_ai.usage.estimated_cost_usd"] > 0


# ==============================================================================
# 4. /api/v1/admin/traces Endpoint & End-to-End Grouping Waterfall
# ==============================================================================


def test_admin_traces_requires_auth_and_groups_chat_and_stream_traces(
    client: TestClient,
    admin_headers: Dict[str, str],
    isolated_otel_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/v1/admin/traces enforces 401 and returns grouped traces with offsets and summary."""
    # Unauthenticated access must fail with 401
    unauth_resp = client.get("/api/v1/admin/traces?limit=20")
    assert unauth_resp.status_code == 401

    monkeypatch.setattr(settings, "ENABLE_PROMPT_CACHING", False)
    resp_obj = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text="Sinh viên cần tích lũy tối thiểu 15 tín chỉ để xét học bổng KKHT.")],
                )
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=1100,
            candidates_token_count=80,
            total_token_count=1180,
            cached_content_token_count=300,
        ),
    )

    class _FakeModels:
        async def generate_content(self, **kwargs: Any) -> Any:
            return resp_obj

        async def generate_content_stream(self, **kwargs: Any) -> AsyncGenerator[Any, None]:
            async def _gen() -> AsyncGenerator[Any, None]:
                yield resp_obj

            return _gen()

    class _FakeClient:
        def __init__(self) -> None:
            self.aio = MagicMock(models=_FakeModels())

    monkeypatch.setattr(key_manager, "_keys", ["AIzaSyFakeE2EOtelTestKey1234567890"])
    monkeypatch.setattr(key_manager, "_index", 0)
    monkeypatch.setattr(key_manager, "_cooldowns", {})
    monkeypatch.setattr(key_manager, "get_client", lambda api_key=None: _FakeClient())

    # 1. Non-streaming chat turn
    msg_resp = client.post(
        "/api/v1/chat/message",
        headers={"X-Request-ID": "req-e2e-turn-1"},
        json={
            "session_id": "temp_otel_msg_1",
            "question": "Điều kiện số tín chỉ xét học bổng KKHT theo Quy chế NTU?",
            "top_k": 3,
            "search_mode": "rules",
        },
    )
    assert msg_resp.status_code == 200
    assert msg_resp.headers.get("X-Request-ID") == "req-e2e-turn-1"

    # 2. Streaming SSE chat turn (ensure SSE still emits sources, message, done in order)
    events: List[str] = []
    with client.stream(
        "POST",
        "/api/v1/chat/stream",
        headers={"X-Request-ID": "req-e2e-stream-2"},
        json={
            "session_id": "temp_otel_stream_2",
            "question": "Xin chào NTU EduBot!",
            "top_k": 3,
            "search_mode": "rules",
        },
    ) as stream_resp:
        assert stream_resp.status_code == 200
        for line in stream_resp.iter_lines():
            if line.startswith("event: "):
                events.append(line[7:].strip())

    assert events[0] == "sources"
    assert "message" in events
    assert events[-1] == "done"

    # 3. Query Admin Traces API
    traces_resp = client.get("/api/v1/admin/traces?limit=50", headers=admin_headers)
    assert traces_resp.status_code == 200
    body = traces_resp.json()

    summary = body["summary"]
    traces = body["traces"]
    assert summary["total_traces"] >= 2
    assert summary["returned_traces"] == len(traces)
    assert summary["total_input_tokens"] >= 1100
    assert summary["total_output_tokens"] >= 80
    assert summary["total_tokens"] >= 1180
    assert summary["avg_latency_ms"] >= 0
    assert summary["total_estimated_cost_usd"] > 0

    by_req = {t["request_id"]: t for t in traces}
    assert "req-e2e-turn-1" in by_req
    assert "req-e2e-stream-2" in by_req

    turn_trace = by_req["req-e2e-turn-1"]
    assert turn_trace["name"] == "chat.turn"
    assert turn_trace["route"] == "regulation_rag"
    assert turn_trace["input_tokens"] == 1100
    assert turn_trace["output_tokens"] == 80
    assert turn_trace["estimated_cost_usd"] > 0
    child_names = {s["name"] for s in turn_trace["spans"]}
    assert {"chat.turn", "router", "vector", "rerank", "llm"}.issubset(child_names)
    assert all("offset_ms" in s and "duration_ms" in s and "attributes" in s for s in turn_trace["spans"])
    assert len(turn_trace["children"]) >= 1

    stream_trace = by_req["req-e2e-stream-2"]
    assert stream_trace["name"] == "chat.stream"
    assert stream_trace["route"] == "greeting"

    # Direct read_grouped_traces sanity check on empty/missing file
    empty_res = read_grouped_traces(limit=10, trace_file=isolated_otel_file.parent / "nonexistent.jsonl")
    assert empty_res["summary"]["total_traces"] == 0
    assert empty_res["traces"] == []


def test_read_grouped_traces_summary_includes_thinking_tokens(
    client: TestClient,
    admin_headers: Dict[str, str],
    isolated_otel_file: Path,
) -> None:
    """summary['total_tokens'] sums trace['total_tokens'] and accounts for Gemini thinking tokens."""
    with start_span("chat.turn", attributes={"route": "regulation_rag"}, is_root_turn=True):
        with start_span("llm") as llm_span:
            record_llm_usage(
                llm_span,
                model="gemini-2.5-flash",
                input_tokens=400,
                output_tokens=150,
                cached_tokens=0,
                total_tokens=900,  # includes 350 thinking tokens
            )

    grouped = read_grouped_traces(limit=20, trace_file=isolated_otel_file)
    assert len(grouped["traces"]) == 1
    trace_item = grouped["traces"][0]
    assert trace_item["input_tokens"] == 400
    assert trace_item["output_tokens"] == 150
    assert trace_item["thinking_tokens"] == 350
    assert trace_item["total_tokens"] == 900

    summary = grouped["summary"]
    assert summary["total_input_tokens"] == 400
    assert summary["total_output_tokens"] == 150
    assert summary["total_thinking_tokens"] == 350
    assert summary["total_tokens"] == 900
    assert summary["total_tokens"] == sum(t["total_tokens"] for t in grouped["traces"])

    api_resp = client.get("/api/v1/admin/traces?limit=20", headers=admin_headers)
    assert api_resp.status_code == 200
    api_summary = api_resp.json()["summary"]
    assert api_summary["total_tokens"] == 900
    assert api_summary["total_thinking_tokens"] == 350


def test_local_jsonl_span_processor_continues_writing_on_rotation_permission_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simulated Windows WinError 32 PermissionError during rotation never drops new spans."""
    trace_file = tmp_path / "locked_rotate.jsonl"
    processor = LocalJsonlSpanProcessor(trace_file, max_bytes=1024, backup_count=2)

    fake_status = MagicMock(status_code=MagicMock(name="OK"))
    fake_status.status_code.name = "OK"

    def _make_span(name: str, payload: str) -> MagicMock:
        span = MagicMock()
        span.get_span_context.return_value = MagicMock(trace_id=0x5678, span_id=0x1111)
        span.parent = None
        span.name = name
        span.start_time = 1_700_000_000_000_000_000
        span.end_time = 1_700_000_000_010_000_000
        span.status = fake_status
        span.attributes = {"payload": payload}
        return span

    # Write seed spans until _approx_size reaches max_bytes so the very next write triggers rotation
    idx = 0
    while processor._approx_size < processor.max_bytes:
        processor.on_end(_make_span(f"span.seed.{idx}", "x" * 240))
        idx += 1

    assert processor._approx_size >= processor.max_bytes
    rows_before = _read_jsonl(trace_file)
    replace_attempts = 0

    def _raise_winerror32(self: Path, target: Any) -> Path:
        nonlocal replace_attempts
        replace_attempts += 1
        raise PermissionError(13, "Simulated WinError 32: file is being used by another process")

    monkeypatch.setattr(Path, "replace", _raise_winerror32)
    processor.on_end(_make_span("span.after.permission_error", "must-not-be-dropped"))
    processor.shutdown()

    assert replace_attempts >= 1
    rows_after = _read_jsonl(trace_file)
    names = [r["name"] for r in rows_after]
    assert "span.after.permission_error" in names
    assert rows_after[-1]["name"] == "span.after.permission_error"
    assert len(rows_after) == len(rows_before) + 1


def test_read_grouped_traces_filters_background_noise_by_default_and_api_toggles(
    client: TestClient,
    admin_headers: Dict[str, str],
    isolated_otel_file: Path,
) -> None:
    """Polling, health, auth, and standalone FastAPI internal spans are hidden unless include_background=true."""
    import json

    noise_records = [
        {
            "trace_id": "t_poll_notif",
            "span_id": "s1",
            "parent_span_id": None,
            "name": "GET /api/v1/chat/notifications http receive",
            "start_time_iso": "2026-12-14T10:00:01Z",
            "start_time_ns": 1_700_000_001_000_000_000,
            "end_time_ns": 1_700_000_001_005_000_000,
            "duration_ms": 5.0,
            "status": "OK",
            "attributes": {"http.route": "/api/v1/chat/notifications"},
        },
        {
            "trace_id": "t_poll_approvals",
            "span_id": "s2",
            "parent_span_id": None,
            "name": "GET /api/v1/admin/approvals",
            "start_time_iso": "2026-12-14T10:00:02Z",
            "start_time_ns": 1_700_000_002_000_000_000,
            "end_time_ns": 1_700_000_002_004_000_000,
            "duration_ms": 4.0,
            "status": "OK",
            "attributes": {"url.path": "/api/v1/admin/approvals"},
        },
        {
            "trace_id": "t_poll_traces",
            "span_id": "s3",
            "parent_span_id": None,
            "name": "GET /api/v1/admin/traces",
            "start_time_iso": "2026-12-14T10:00:03Z",
            "start_time_ns": 1_700_000_003_000_000_000,
            "end_time_ns": 1_700_000_003_003_000_000,
            "duration_ms": 3.0,
            "status": "OK",
            "attributes": {"url.path": "/api/v1/admin/traces"},
        },
        {
            "trace_id": "t_health",
            "span_id": "s4",
            "parent_span_id": None,
            "name": "GET /health",
            "start_time_iso": "2026-12-14T10:00:04Z",
            "start_time_ns": 1_700_000_004_000_000_000,
            "end_time_ns": 1_700_000_004_002_000_000,
            "duration_ms": 2.0,
            "status": "OK",
            "attributes": {"http.target": "/health"},
        },
        {
            "trace_id": "t_fastapi_dep",
            "span_id": "s5",
            "parent_span_id": None,
            "name": "fastapi.dependencies",
            "start_time_iso": "2026-12-14T10:00:05Z",
            "start_time_ns": 1_700_000_005_000_000_000,
            "end_time_ns": 1_700_000_005_001_000_000,
            "duration_ms": 1.0,
            "status": "OK",
            "attributes": {},
        },
        {
            "trace_id": "t_chat_stream",
            "span_id": "s6_root",
            "parent_span_id": None,
            "name": "POST /api/v1/chat/stream",
            "start_time_iso": "2026-12-14T10:00:06Z",
            "start_time_ns": 1_700_000_006_000_000_000,
            "end_time_ns": 1_700_000_006_500_000_000,
            "duration_ms": 500.0,
            "status": "OK",
            "attributes": {"url.path": "/api/v1/chat/stream"},
        },
        {
            "trace_id": "t_chat_stream",
            "span_id": "s6_child",
            "parent_span_id": "s6_root",
            "name": "chat.stream",
            "start_time_iso": "2026-12-14T10:00:06Z",
            "start_time_ns": 1_700_000_006_010_000_000,
            "end_time_ns": 1_700_000_006_490_000_000,
            "duration_ms": 480.0,
            "status": "OK",
            "attributes": {"route": "regulation_rag", "session_id": "s_demo"},
        },
    ]
    isolated_otel_file.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in noise_records) + "\n",
        encoding="utf-8",
    )

    with start_span("chat.turn", attributes={"route": "regulation_rag"}, is_root_turn=True):
        with start_span("llm") as llm_span:
            record_llm_usage(
                llm_span,
                model="gemini-2.5-flash",
                input_tokens=100,
                output_tokens=50,
                total_tokens=150,
            )

    default_res = read_grouped_traces(limit=50, trace_file=isolated_otel_file)
    default_names = [t["name"] for t in default_res["traces"]]
    assert default_res["summary"]["include_background"] is False
    assert default_res["summary"]["filtered_background_traces"] == 5
    assert default_res["summary"]["total_traces"] == 2
    assert "chat.turn" in default_names
    assert "POST /api/v1/chat/stream" in default_names

    full_res = read_grouped_traces(limit=50, trace_file=isolated_otel_file, include_background=True)
    assert full_res["summary"]["include_background"] is True
    assert full_res["summary"]["filtered_background_traces"] == 0
    assert full_res["summary"]["total_traces"] == 7

    api_default = client.get("/api/v1/admin/traces?limit=50", headers=admin_headers)
    assert api_default.status_code == 200
    body_default = api_default.json()
    assert body_default["summary"]["include_background"] is False
    assert body_default["summary"]["filtered_background_traces"] == 5
    assert body_default["summary"]["total_traces"] == 2

    api_with_bg = client.get("/api/v1/admin/traces?limit=50&include_background=true", headers=admin_headers)
    assert api_with_bg.status_code == 200
    body_with_bg = api_with_bg.json()
    assert body_with_bg["summary"]["include_background"] is True
    assert body_with_bg["summary"]["filtered_background_traces"] == 0
    assert body_with_bg["summary"]["total_traces"] == 7
