"""OpenTelemetry tracing with local rotating JSONL storage and fail-open OTLP/Langfuse export."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Status, StatusCode

from app.core.config import BACKEND_DIR, settings
from app.core.logging import _sanitize_meta, _sanitize_string, get_logger, request_id_ctx

__all__ = [
    "LocalJsonlSpanProcessor",
    "MODEL_PRICING_PER_MILLION_USD",
    "init_telemetry",
    "shutdown_telemetry",
    "get_tracer",
    "start_span",
    "set_span_attributes",
    "set_turn_attribute",
    "record_llm_usage",
    "read_grouped_traces",
    "resolve_trace_file_path",
]

logger = get_logger("ntu_edubot.telemetry")

_DEFAULT_TRACE_MAX_BYTES: int = 5 * 1024 * 1024
_DEFAULT_TRACE_BACKUP_COUNT: int = 3
_SERVICE_NAME: str = "ntu-edubot"

# Reference USD pricing per 1,000,000 tokens for supported Gemini models.
MODEL_PRICING_PER_MILLION_USD: Dict[str, Dict[str, float]] = {
    "gemini-3.8-flash": {"input": 0.30, "output": 2.50, "cached": 0.03},
    "gemini-3.5-flash-lite": {"input": 0.10, "output": 0.40, "cached": 0.01},
    "gemini-2.5-flash": {"input": 0.30, "output": 2.50, "cached": 0.03},
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40, "cached": 0.01},
    "gemini-2.5-pro": {"input": 1.25, "output": 10.00, "cached": 0.125},
    "gemini-2.0-flash": {"input": 0.10, "output": 0.40, "cached": 0.025},
}
_DEFAULT_MODEL_PRICING: Dict[str, float] = MODEL_PRICING_PER_MILLION_USD["gemini-2.5-flash"]

_provider_lock: threading.Lock = threading.Lock()
_tracer_provider: Optional[TracerProvider] = None
_global_provider_registered: bool = False
_otlp_configured: bool = False
_active_trace_file: Optional[Path] = None

# Tracks the active request's root chat turn span so downstream stages (e.g. Router)
# can stamp top-level attributes like `route` without re-classifying at the API boundary.
_root_span_ctx: ContextVar[Optional[Any]] = ContextVar("ntu_root_span", default=None)


def resolve_trace_file_path(trace_file: Optional[Union[str, Path]] = None) -> Path:
    """Resolve OTEL trace file path safely inside backend/ unless given an absolute path."""
    raw = (
        trace_file
        if trace_file is not None
        else getattr(settings, "OTEL_TRACE_FILE", "logs/otel_traces.jsonl")
    )
    if isinstance(raw, Path):
        candidate = raw
    else:
        cleaned = str(raw or "logs/otel_traces.jsonl").strip() or "logs/otel_traces.jsonl"
        candidate = Path(cleaned)

    if candidate.is_absolute():
        return candidate.resolve()
    parts = candidate.parts
    if parts and parts[0].lower() == "backend":
        return (BACKEND_DIR.parent / candidate).resolve()
    return (BACKEND_DIR / candidate).resolve()


def _normalize_otel_value(value: Any) -> Any:
    """Convert sanitized Python values into OpenTelemetry-compatible attribute primitives."""
    if value is None:
        return None
    if isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return json.dumps(dict(value), ensure_ascii=False, default=str)
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        if not items:
            return []
        first_primitive = [
            item
            for item in items
            if isinstance(item, (bool, int, float, str))
        ]
        if len(first_primitive) == len(items):
            first_type = type(items[0])
            if all(type(item) is first_type for item in items):
                return list(items)
        return json.dumps(items, ensure_ascii=False, default=str)
    return _sanitize_string(str(value))


def sanitize_span_attributes(attributes: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Redact sensitive keys/patterns recursively while preserving numeric GenAI telemetry."""
    if not attributes:
        return {}
    sanitized_mapping = _sanitize_meta(attributes)
    normalized: Dict[str, Any] = {}
    for key, val in sanitized_mapping.items():
        otel_val = _normalize_otel_value(val)
        if otel_val is not None:
            normalized[str(key)] = otel_val
    return normalized


class LocalJsonlSpanProcessor(SpanProcessor):
    """Thread-safe OpenTelemetry SpanProcessor writing UTF-8 JSONL to rotating files."""

    def __init__(
        self,
        trace_file: Union[str, Path],
        *,
        max_bytes: int = _DEFAULT_TRACE_MAX_BYTES,
        backup_count: int = _DEFAULT_TRACE_BACKUP_COUNT,
    ) -> None:
        self.trace_file: Path = resolve_trace_file_path(trace_file)
        self.max_bytes: int = max(1024, int(max_bytes))
        self.backup_count: int = max(1, int(backup_count))
        self._lock: threading.Lock = threading.Lock()
        self._closed: bool = False
        self._stream: Optional[Any] = None
        self._dir_ready: bool = False
        try:
            self._approx_size: int = (
                self.trace_file.stat().st_size if self.trace_file.exists() else 0
            )
        except OSError:
            self._approx_size = 0

    def _close_stream_unlocked(self) -> None:
        """Close the active trace file handle if open (caller holds _lock)."""
        if self._stream is not None:
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _ensure_stream_unlocked(self) -> Any:
        """Ensure parent directory exists once and return an open append stream."""
        if not self._dir_ready:
            self.trace_file.parent.mkdir(parents=True, exist_ok=True)
            self._dir_ready = True
        if self._stream is None or getattr(self._stream, "closed", False):
            self._stream = self.trace_file.open("a", encoding="utf-8")
        return self._stream

    def _rotate_if_needed(self) -> None:
        """Rotate JSONL backups (.1 .. .backup_count) safely under Windows file-lock contention."""
        if self._approx_size < self.max_bytes:
            return
        self._close_stream_unlocked()
        if not self.trace_file.exists():
            self._approx_size = 0
            return
        try:
            current_size = self.trace_file.stat().st_size
        except OSError:
            return
        if current_size < self.max_bytes:
            self._approx_size = current_size
            return

        try:
            for idx in range(self.backup_count, 0, -1):
                src = (
                    self.trace_file
                    if idx == 1
                    else Path(f"{self.trace_file}.{idx - 1}")
                )
                dst = Path(f"{self.trace_file}.{idx}")
                if not src.exists():
                    continue
                if idx == self.backup_count and dst.exists():
                    dst.unlink(missing_ok=True)
                if dst.exists():
                    dst.unlink(missing_ok=True)
                src.replace(dst)
            self._approx_size = 0
        except (PermissionError, OSError) as exc:
            # Windows WinError 32: keep appending to the active file instead of dropping spans.
            self._approx_size = current_size
            logger.debug(
                "Telemetry trace rotation skipped due to locked file (%s)",
                type(exc).__name__,
            )

    @staticmethod
    def serialize_span(span: ReadableSpan) -> Dict[str, Any]:
        """Serialize a ReadableSpan into a sanitized, JSONL-friendly dict."""
        ctx = span.get_span_context()
        trace_id = f"{ctx.trace_id:032x}" if ctx and ctx.trace_id else "0" * 32
        span_id = f"{ctx.span_id:016x}" if ctx and ctx.span_id else "0" * 16
        parent_span_id = (
            f"{span.parent.span_id:016x}"
            if span.parent is not None and span.parent.span_id
            else None
        )

        start_ns = int(span.start_time or 0)
        end_ns = int(span.end_time or start_ns)
        duration_ms = round(max(0, end_ns - start_ns) / 1_000_000.0, 2)
        start_time_iso = (
            datetime.fromtimestamp(start_ns / 1_000_000_000.0, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )

        raw_code = (
            span.status.status_code
            if span.status is not None and span.status.status_code is not None
            else StatusCode.UNSET
        )
        status_str = "ERROR" if raw_code == StatusCode.ERROR else "OK"

        sanitized_attrs = sanitize_span_attributes(dict(span.attributes or {}))

        return {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "name": str(span.name),
            "start_time_iso": start_time_iso,
            "start_time_ns": start_ns,
            "end_time_ns": end_ns,
            "duration_ms": duration_ms,
            "status": status_str,
            "attributes": sanitized_attrs,
        }

    def on_start(self, span: Any, parent_context: Optional[Any] = None) -> None:
        """Hook required by SpanProcessor interface."""
        return None

    def on_end(self, span: ReadableSpan) -> None:
        """Append one UTF-8 JSON line for the finished span in a fail-open manner."""
        if self._closed:
            return
        try:
            payload = self.serialize_span(span)
            line = json.dumps(payload, ensure_ascii=False, default=str) + "\n"
            line_bytes = len(line.encode("utf-8"))
            with self._lock:
                if self._closed:
                    return
                self._rotate_if_needed()
                stream = self._ensure_stream_unlocked()
                stream.write(line)
                stream.flush()
                self._approx_size += line_bytes
        except Exception as exc:
            # Never crash application execution if disk logging fails.
            with self._lock:
                self._close_stream_unlocked()
            logger.debug("LocalJsonlSpanProcessor fail-open write error: %s", type(exc).__name__)

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Flush buffered trace data cleanly to disk."""
        with self._lock:
            if self._stream is not None and not getattr(self._stream, "closed", False):
                try:
                    self._stream.flush()
                except Exception:
                    pass
        return True

    def shutdown(self) -> None:
        """Close the trace stream cleanly on telemetry shutdown."""
        with self._lock:
            self._closed = True
            self._close_stream_unlocked()


def _build_otlp_processor() -> Optional[BatchSpanProcessor]:
    """Build optional OTLP BatchSpanProcessor (Langfuse Basic Auth or custom endpoint)."""
    public_key = str(getattr(settings, "LANGFUSE_PUBLIC_KEY", "") or "").strip()
    secret_key = str(getattr(settings, "LANGFUSE_SECRET_KEY", "") or "").strip()
    langfuse_host = str(getattr(settings, "LANGFUSE_HOST", "https://cloud.langfuse.com") or "").strip()
    custom_endpoint = str(getattr(settings, "OTEL_EXPORTER_OTLP_ENDPOINT", "") or "").strip()

    if public_key and secret_key:
        if not langfuse_host:
            langfuse_host = "https://cloud.langfuse.com"
        endpoint = f"{langfuse_host.rstrip('/')}/api/public/otel/v1/traces"
        credentials = base64.b64encode(f"{public_key}:{secret_key}".encode("utf-8")).decode("ascii")
        headers = {"Authorization": f"Basic {credentials}"}
    elif custom_endpoint:
        endpoint = custom_endpoint
        headers = None
    else:
        return None

    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = (
            OTLPSpanExporter(endpoint=endpoint, headers=headers, timeout=5)
            if headers
            else OTLPSpanExporter(endpoint=endpoint, timeout=5)
        )
        return BatchSpanProcessor(exporter)
    except Exception as exc:
        logger.warning(
            "OpenTelemetry OTLP exporter disabled (fail-open initialization error: %s)",
            type(exc).__name__,
        )
        return None


def is_otlp_configured() -> bool:
    """Return True when an optional OTLP/Langfuse exporter is active on the current provider."""
    return bool(_otlp_configured)


def init_telemetry(
    *,
    enabled: Optional[bool] = None,
    trace_file: Optional[Union[str, Path]] = None,
    force_reinit: bool = False,
) -> Optional[TracerProvider]:
    """Initialize global/module OpenTelemetry TracerProvider idempotently and fail-open."""
    global _tracer_provider, _global_provider_registered, _otlp_configured, _active_trace_file

    effective_enabled = (
        bool(enabled)
        if enabled is not None
        else bool(getattr(settings, "OTEL_ENABLED", True))
    )

    with _provider_lock:
        if not effective_enabled:
            old_provider = _tracer_provider
            _tracer_provider = None
            _otlp_configured = False
            _active_trace_file = None
            if old_provider is not None:
                try:
                    old_provider.shutdown()
                except Exception:
                    pass
            return None

        resolved_path = resolve_trace_file_path(trace_file)
        if (
            not force_reinit
            and _tracer_provider is not None
            and _active_trace_file == resolved_path
        ):
            return _tracer_provider

        old_provider = _tracer_provider
        _tracer_provider = None
        _otlp_configured = False
        _active_trace_file = None
        if old_provider is not None:
            try:
                old_provider.shutdown()
            except Exception:
                pass

        try:
            resource = Resource.create({"service.name": _SERVICE_NAME})
            provider = TracerProvider(resource=resource)
            provider.add_span_processor(LocalJsonlSpanProcessor(resolved_path))

            otlp_processor = _build_otlp_processor()
            if otlp_processor is not None:
                provider.add_span_processor(otlp_processor)
                _otlp_configured = True

            if not _global_provider_registered:
                try:
                    trace.set_tracer_provider(provider)
                    _global_provider_registered = True
                except Exception:
                    pass

            _tracer_provider = provider
            _active_trace_file = resolved_path
            return provider
        except Exception as exc:
            _tracer_provider = None
            _otlp_configured = False
            _active_trace_file = None
            logger.warning("Failed to initialize OpenTelemetry (fail-open): %s", type(exc).__name__)
            return None


def shutdown_telemetry() -> None:
    """Flush pending spans and shut down active TracerProvider safely."""
    global _tracer_provider, _otlp_configured, _active_trace_file
    with _provider_lock:
        provider = _tracer_provider
        _tracer_provider = None
        _otlp_configured = False
        _active_trace_file = None

    if provider is not None:
        try:
            provider.force_flush(timeout_millis=2000)
        except Exception:
            pass
        try:
            provider.shutdown()
        except Exception:
            pass


def get_tracer(name: str = "ntu_edubot") -> trace.Tracer:
    """Return an active OpenTelemetry Tracer or NoOpTracer if OTEL_ENABLED is False."""
    if not getattr(settings, "OTEL_ENABLED", True):
        return trace.NoOpTracer()
    provider = _tracer_provider
    if provider is None:
        provider = init_telemetry()
    if provider is None:
        return trace.NoOpTracer()
    return provider.get_tracer(name)


def set_span_attributes(
    span: Optional[Any],
    attributes: Optional[Mapping[str, Any]],
) -> None:
    """Sanitize and attach attributes onto a recording OpenTelemetry span safely."""
    if span is None or not attributes:
        return
    try:
        if hasattr(span, "is_recording") and not span.is_recording():
            return
        clean = sanitize_span_attributes(attributes)
        for key, val in clean.items():
            span.set_attribute(key, val)
    except Exception:
        pass


def set_turn_attribute(key: str, value: Any) -> None:
    """Stamp an attribute onto the active request's root turn span if available."""
    root_span = _root_span_ctx.get()
    if root_span is not None:
        set_span_attributes(root_span, {key: value})


@contextmanager
def start_span(
    name: str,
    attributes: Optional[Mapping[str, Any]] = None,
    *,
    is_root_turn: bool = False,
) -> Iterator[Any]:
    """Open an OpenTelemetry span safely across async tasks and SSE generators."""
    if not getattr(settings, "OTEL_ENABLED", True):
        yield None
        return

    tracer = get_tracer("ntu_edubot")
    merged_attrs: Dict[str, Any] = dict(attributes or {})
    req_id = request_id_ctx.get()
    if req_id and req_id != "-" and "request_id" not in merged_attrs:
        merged_attrs["request_id"] = req_id

    span = tracer.start_span(name)
    set_span_attributes(span, merged_attrs)
    ctx_token = otel_context.attach(trace.set_span_in_context(span))
    root_token = _root_span_ctx.set(span) if is_root_turn else None

    try:
        yield span
        try:
            span.set_status(Status(StatusCode.OK))
        except Exception:
            pass
    except GeneratorExit:
        set_span_attributes(span, {"client_closed": True})
        raise
    except Exception as exc:
        try:
            span.set_attribute("error.type", type(exc).__name__)
            span.set_status(Status(StatusCode.ERROR, _sanitize_string(str(exc))[:200]))
        except Exception:
            pass
        raise
    finally:
        if root_token is not None:
            try:
                _root_span_ctx.reset(root_token)
            except ValueError:
                pass
        try:
            otel_context.detach(ctx_token)
        except ValueError:
            # Async generators aborted across tasks may detach from another context;
            # closing the span itself remains mandatory and safe.
            pass
        try:
            span.end()
        except Exception:
            pass


def _resolve_model_pricing(model: str) -> Dict[str, float]:
    """Look up reference USD pricing per 1M tokens for the given Gemini model."""
    clean = (model or "").strip().lower()
    for prefix, rates in MODEL_PRICING_PER_MILLION_USD.items():
        if clean.startswith(prefix):
            return rates
    return _DEFAULT_MODEL_PRICING


def record_llm_usage(
    span: Optional[Any],
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    cached_tokens: int = 0,
    total_tokens: Optional[int] = None,
) -> Dict[str, Any]:
    """Record GenAI token usage and estimated USD cost onto target or active span."""
    safe_input = max(0, int(input_tokens or 0))
    safe_output = max(0, int(output_tokens or 0))
    safe_cached = max(0, int(cached_tokens or 0))
    safe_total = (
        max(0, int(total_tokens))
        if total_tokens is not None
        else safe_input + safe_output
    )

    rates = _resolve_model_pricing(model)
    billed_cached = min(safe_cached, safe_input) if safe_input > 0 else safe_cached
    non_cached_input = max(0, safe_input - billed_cached)
    cost_usd = round(
        (
            non_cached_input * rates["input"]
            + billed_cached * rates["cached"]
            + safe_output * rates["output"]
        )
        / 1_000_000.0,
        8,
    )

    usage_attrs: Dict[str, Any] = {
        "gen_ai.system": "gemini",
        "gen_ai.request.model": str(model or settings.LLM_MODEL),
        "gen_ai.usage.input_tokens": safe_input,
        "gen_ai.usage.output_tokens": safe_output,
        "gen_ai.usage.total_tokens": safe_total,
        "gen_ai.usage.cached_tokens": safe_cached,
        "gen_ai.usage.estimated_cost_usd": cost_usd,
    }

    target_span = span if span is not None else trace.get_current_span()
    set_span_attributes(target_span, usage_attrs)
    return usage_attrs


def _build_span_tree(spans: Sequence[Dict[str, Any]]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Pick root span and construct nested child span tree alongside flat spans."""
    id_set = {s["span_id"] for s in spans}
    root_span = next(
        (s for s in spans if not s["parent_span_id"] or s["parent_span_id"] not in id_set),
        spans[0],
    )

    nodes_by_id: Dict[str, Dict[str, Any]] = {}
    for s in spans:
        nodes_by_id[s["span_id"]] = {
            "span_id": s["span_id"],
            "parent_span_id": s["parent_span_id"],
            "name": s["name"],
            "start_time_iso": s["start_time_iso"],
            "duration_ms": s["duration_ms"],
            "offset_ms": s["offset_ms"],
            "status": s["status"],
            "attributes": s["attributes"],
            "children": [],
        }

    top_children: List[Dict[str, Any]] = []
    root_id = root_span["span_id"]
    for s in spans:
        sid = s["span_id"]
        if sid == root_id:
            continue
        pid = s["parent_span_id"]
        node = nodes_by_id[sid]
        if pid and pid in nodes_by_id:
            nodes_by_id[pid]["children"].append(node)
        else:
            top_children.append(node)

    root_node = nodes_by_id[root_id]
    children_tree = list(root_node["children"]) + top_children
    return root_span, children_tree


def _safe_int(value: Any) -> int:
    """Safely coerce numeric attribute values to non-negative integers."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(0, int(value))
    return 0


def _safe_float(value: Any) -> float:
    """Safely coerce numeric attribute values to non-negative floats."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(0.0, float(value))
    return 0.0


_AI_CHAT_SPAN_NAMES: frozenset[str] = frozenset(
    {
        "chat.turn",
        "chat.stream",
        "orchestrator",
        "router",
        "guardrail",
        "vector",
        "rerank",
        "llm",
        "tool_call",
        "cache",
    }
)
_BACKGROUND_TRACE_PATH_PREFIXES: Tuple[str, ...] = (
    "/api/v1/chat/notifications",
    "/api/v1/admin/approvals",
    "/api/v1/admin/traces",
    "/health",
    "/api/v1/status",
    "/api/v1/auth/",
    "/favicon.ico",
)
_FASTAPI_INTERNAL_SPAN_NAMES: frozenset[str] = frozenset(
    {"fastapi.dependencies", "fastapi.endpoint", "fastapi.serialization"}
)
_HTTP_METHOD_PREFIX_RE = ("get ", "post ", "put ", "patch ", "delete ", "head ", "options ")


def _is_background_or_noise_trace(
    root_name: str,
    spans: Sequence[Mapping[str, Any]],
) -> bool:
    """Return True for polling/health/CRUD FastAPI traces that do not belong to an AI chat turn."""
    span_names = {str(s.get("name") or "").strip().lower() for s in spans if s.get("name")}
    if span_names & _AI_CHAT_SPAN_NAMES:
        return False

    paths_and_routes: List[str] = []
    for s in spans:
        attrs = s.get("attributes")
        if isinstance(attrs, Mapping):
            for key in ("http.route", "url.path", "http.target"):
                val = attrs.get(key)
                if isinstance(val, str) and val.strip():
                    paths_and_routes.append(val.strip().lower())

    lower_root = str(root_name or "").strip().lower()
    if any(
        candidate.startswith(_BACKGROUND_TRACE_PATH_PREFIXES)
        for candidate in paths_and_routes
    ):
        return True

    if any(prefix in lower_root for prefix in _BACKGROUND_TRACE_PATH_PREFIXES):
        return True

    if any(
        candidate in ("/api/v1/chat/stream", "/api/v1/chat/message", "/api/v1/chat")
        for candidate in paths_and_routes
    ):
        return False

    if (span_names & _FASTAPI_INTERNAL_SPAN_NAMES) or lower_root.startswith(_HTTP_METHOD_PREFIX_RE):
        return True

    return False


def read_grouped_traces(
    limit: int = 50,
    trace_file: Optional[Union[str, Path]] = None,
    include_background: bool = False,
) -> Dict[str, Any]:
    """Read local JSONL OpenTelemetry spans, group by trace_id, and compute summary stats."""
    safe_limit = max(1, min(200, int(limit or 50)))
    resolved_path = resolve_trace_file_path(trace_file)

    grouped_raw: Dict[str, List[Dict[str, Any]]] = {}
    if resolved_path.is_file():
        try:
            with resolved_path.open("r", encoding="utf-8") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    tid = str(rec.get("trace_id") or "").strip()
                    sid = str(rec.get("span_id") or "").strip()
                    if not tid or not sid:
                        continue
                    grouped_raw.setdefault(tid, []).append(
                        {
                            "trace_id": tid,
                            "span_id": sid,
                            "parent_span_id": rec.get("parent_span_id") or None,
                            "name": str(rec.get("name") or "span"),
                            "start_time_iso": str(rec.get("start_time_iso") or ""),
                            "start_time_ns": int(rec.get("start_time_ns") or 0),
                            "end_time_ns": int(rec.get("end_time_ns") or 0),
                            "duration_ms": float(rec.get("duration_ms") or 0.0),
                            "status": str(rec.get("status") or "OK"),
                            "attributes": _sanitize_meta(
                                rec.get("attributes")
                                if isinstance(rec.get("attributes"), dict)
                                else {}
                            ),
                        }
                    )
        except OSError as exc:
            logger.warning("Could not read telemetry trace file (%s)", type(exc).__name__)

    trace_items: List[Tuple[int, Dict[str, Any]]] = []
    filtered_background_count = 0
    total_input_tokens = 0
    total_output_tokens = 0
    total_thinking_tokens = 0
    total_tokens_sum = 0
    total_cached_tokens = 0
    total_cost_usd = 0.0
    duration_sum_ms = 0.0
    error_count = 0

    for tid, raw_spans in grouped_raw.items():
        ordered = sorted(raw_spans, key=lambda item: (item["start_time_ns"], item["span_id"]))
        min_start_ns = min((s["start_time_ns"] for s in ordered), default=0)
        max_end_ns = max((s["end_time_ns"] for s in ordered), default=min_start_ns)

        enriched_spans: List[Dict[str, Any]] = []
        trace_in = 0
        trace_out = 0
        trace_thinking = 0
        trace_total = 0
        trace_cached = 0
        trace_cost = 0.0
        trace_req_id = "-"
        trace_session_id: Optional[str] = None
        trace_student_id: Optional[str] = None
        trace_route: Optional[str] = None
        trace_model: Optional[str] = None
        trace_q_len: Optional[int] = None
        trace_has_error = False

        for s in ordered:
            offset_ms = round(max(0, s["start_time_ns"] - min_start_ns) / 1_000_000.0, 2)
            attrs = s["attributes"]
            enriched = {
                "span_id": s["span_id"],
                "parent_span_id": s["parent_span_id"],
                "name": s["name"],
                "start_time_iso": s["start_time_iso"],
                "duration_ms": round(float(s["duration_ms"]), 2),
                "offset_ms": offset_ms,
                "status": s["status"],
                "attributes": attrs,
            }
            enriched_spans.append(enriched)

            if s["status"] == "ERROR":
                trace_has_error = True

            if trace_req_id == "-" and attrs.get("request_id") and attrs.get("request_id") != "-":
                trace_req_id = str(attrs["request_id"])
            if trace_session_id is None and attrs.get("session_id"):
                trace_session_id = str(attrs["session_id"])
            if trace_student_id is None and attrs.get("student_id"):
                trace_student_id = str(attrs["student_id"])
            if trace_route is None and attrs.get("route"):
                trace_route = str(attrs["route"])
            if trace_q_len is None and isinstance(attrs.get("question_length"), int):
                trace_q_len = int(attrs["question_length"])
            if trace_model is None and (attrs.get("gen_ai.request.model") or attrs.get("model")):
                trace_model = str(attrs.get("gen_ai.request.model") or attrs.get("model"))

            in_tok = _safe_int(attrs.get("gen_ai.usage.input_tokens"))
            out_tok = _safe_int(attrs.get("gen_ai.usage.output_tokens"))
            tot_tok = _safe_int(attrs.get("gen_ai.usage.total_tokens"))
            cached_tok = _safe_int(attrs.get("gen_ai.usage.cached_tokens"))
            cost_val = _safe_float(attrs.get("gen_ai.usage.estimated_cost_usd"))

            if in_tok or out_tok or tot_tok:
                span_total = tot_tok if tot_tok > 0 else (in_tok + out_tok)
                span_thinking = max(0, span_total - in_tok - out_tok)
                trace_in += in_tok
                trace_out += out_tok
                trace_total += span_total
                trace_thinking += span_thinking
                trace_cached += cached_tok
                trace_cost += cost_val

        root_span, children_tree = _build_span_tree(enriched_spans)
        if not include_background and _is_background_or_noise_trace(root_span["name"], ordered):
            filtered_background_count += 1
            continue

        computed_wall_ms = round(max(0, max_end_ns - min_start_ns) / 1_000_000.0, 2)
        total_duration_ms = round(max(float(root_span["duration_ms"]), computed_wall_ms), 2)

        total_input_tokens += trace_in
        total_output_tokens += trace_out
        total_thinking_tokens += trace_thinking
        total_tokens_sum += trace_total
        total_cached_tokens += trace_cached
        total_cost_usd += trace_cost
        duration_sum_ms += total_duration_ms
        if trace_has_error:
            error_count += 1

        trace_obj: Dict[str, Any] = {
            "trace_id": tid,
            "name": root_span["name"],
            "start_time_iso": root_span["start_time_iso"],
            "duration_ms": total_duration_ms,
            "status": "ERROR" if trace_has_error else "OK",
            "request_id": trace_req_id,
            "session_id": trace_session_id,
            "student_id": trace_student_id,
            "route": trace_route,
            "question_length": trace_q_len,
            "model": trace_model,
            "input_tokens": trace_in,
            "output_tokens": trace_out,
            "thinking_tokens": trace_thinking,
            "total_tokens": trace_total,
            "cached_tokens": trace_cached,
            "estimated_cost_usd": round(trace_cost, 8),
            "span_count": len(enriched_spans),
            "spans": enriched_spans,
            "children": children_tree,
        }
        trace_items.append((min_start_ns, trace_obj))

    trace_items.sort(key=lambda item: item[0], reverse=True)
    limited_traces = [item[1] for item in trace_items[:safe_limit]]
    total_traces = len(trace_items)

    return {
        "summary": {
            "total_traces": total_traces,
            "returned_traces": len(limited_traces),
            "filtered_background_traces": filtered_background_count,
            "include_background": bool(include_background),
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "total_thinking_tokens": total_thinking_tokens,
            "total_tokens": total_tokens_sum,
            "total_cached_tokens": total_cached_tokens,
            "avg_latency_ms": round(duration_sum_ms / total_traces, 2) if total_traces else 0.0,
            "total_estimated_cost_usd": round(total_cost_usd, 6),
            "error_count": error_count,
            "otel_enabled": bool(getattr(settings, "OTEL_ENABLED", True)),
            "otlp_configured": is_otlp_configured(),
        },
        "traces": limited_traces,
    }
