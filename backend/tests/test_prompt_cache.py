"""Offline unit and integration tests for Gemini context prompt caching (`app.services.agent.prompt_cache`)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, AsyncGenerator, Callable, Dict, Generator, List, Optional

import pytest
from google.genai import types

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.core.key_manager import key_manager  # noqa: E402
from app.core.logging import REDACTED_VALUE, JsonFormatter, _sanitize_meta  # noqa: E402
from app.services.llm.llm import SYSTEM_PROMPT, GeminiLLM  # noqa: E402


# ------------------------------------------------------------------------------
# Local test helpers & fixtures (deferred prompt_cache import for safe collection)
# ------------------------------------------------------------------------------


def _prompt_cache_mod() -> Any:
    """Import app.services.agent.prompt_cache on demand."""
    import app.services.agent.prompt_cache as mod

    return mod


def _prompt_cache_symbols() -> tuple[Any, Any, Any]:
    """Return (PromptCacheEntry, PromptCacheManager, prompt_cache_manager)."""
    mod = _prompt_cache_mod()
    return mod.PromptCacheEntry, mod.PromptCacheManager, mod.prompt_cache_manager


class _MemoryJsonHandler(logging.Handler):
    """In-memory logging handler capturing formatted JSON lines and parsed payloads."""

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
def _capture_json_logs(level: int = logging.INFO) -> Generator[_MemoryJsonHandler, None, None]:
    """Attach an in-memory JsonFormatter handler to root logger and restore state safely."""
    root_logger = logging.getLogger()
    orig_level = root_logger.level
    orig_handlers = list(root_logger.handlers)

    handler = _MemoryJsonHandler()
    handler.setLevel(level)
    target_level = level if orig_level == logging.NOTSET else min(orig_level, level)
    root_logger.setLevel(target_level)
    root_logger.addHandler(handler)
    try:
        yield handler
    finally:
        root_logger.removeHandler(handler)
        for existing in list(root_logger.handlers):
            if existing not in orig_handlers:
                root_logger.removeHandler(existing)
        root_logger.setLevel(orig_level)
        handler.close()


def _records_for_stage(handler: _MemoryJsonHandler, stage: str) -> List[Dict[str, Any]]:
    """Filter captured JSON log records by structured stage field."""
    return [rec for rec in handler.records if rec.get("stage") == stage]


class _FakeClock:
    """Deterministic fake monotonic clock for TTL and refresh-buffer tests."""

    def __init__(self, initial: float = 1000.0) -> None:
        self.now: float = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        """Advance fake clock forward by the given number of seconds."""
        self.now += seconds
        return self.now


def _make_text_response(
    text: str,
    *,
    cached_tokens: Optional[int] = None,
    prompt_tokens: int = 1800,
    total_tokens: int = 1900,
) -> types.GenerateContentResponse:
    """Build a GenerateContentResponse with optional cached_content_token_count metadata."""
    usage = None
    if cached_tokens is not None:
        usage = types.GenerateContentResponseUsageMetadata(
            cached_content_token_count=cached_tokens,
            prompt_token_count=prompt_tokens,
            total_token_count=total_tokens,
        )
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=text)],
                )
            )
        ],
        usage_metadata=usage,
    )


class _MockGeminiClient:
    """Offline mock Gemini client supporting caches.create and aio.models.generate_content*."""

    def __init__(
        self,
        *,
        cache_name_prefix: str = "cachedContents/mock_cache",
        cached_token_count: int = 1536,
        cache_error: Optional[BaseException] = None,
        cache_delay_seconds: float = 0.0,
        async_cache_create: bool = False,
        omit_caches_api: bool = False,
        answer_handler: Optional[Callable[[int, Dict[str, Any]], Any]] = None,
        stream_handler: Optional[Callable[[int, Dict[str, Any]], Any]] = None,
    ) -> None:
        self.cache_create_calls: List[Dict[str, Any]] = []
        self.model_calls: List[Dict[str, Any]] = []
        self._cache_name_prefix = cache_name_prefix
        self._cached_token_count = cached_token_count
        self._cache_error = cache_error
        self._cache_delay_seconds = cache_delay_seconds
        self._answer_handler = answer_handler
        self._stream_handler = stream_handler

        outer = self

        class _FakeSyncCaches:
            def create(self, *, model: str, config: Any = None) -> types.CachedContent:
                outer.cache_create_calls.append({"model": model, "config": config})
                if outer._cache_error is not None:
                    raise outer._cache_error
                idx = len(outer.cache_create_calls)
                return types.CachedContent(
                    name=f"{outer._cache_name_prefix}_{idx}",
                    model=model,
                    usage_metadata=types.CachedContentUsageMetadata(
                        total_token_count=outer._cached_token_count
                    ),
                )

        class _FakeAsyncCaches:
            async def create(self, *, model: str, config: Any = None) -> types.CachedContent:
                outer.cache_create_calls.append({"model": model, "config": config})
                if outer._cache_delay_seconds > 0:
                    await asyncio.sleep(outer._cache_delay_seconds)
                if outer._cache_error is not None:
                    raise outer._cache_error
                idx = len(outer.cache_create_calls)
                return types.CachedContent(
                    name=f"{outer._cache_name_prefix}_{idx}",
                    model=model,
                    usage_metadata=types.CachedContentUsageMetadata(
                        total_token_count=outer._cached_token_count
                    ),
                )

        class _FakeModels:
            async def generate_content(self, **kwargs: Any) -> Any:
                idx = len(outer.model_calls)
                outer.model_calls.append(
                    {
                        "method": "generate_content",
                        "model": kwargs.get("model"),
                        "contents": list(kwargs.get("contents") or []),
                        "config": kwargs.get("config"),
                    }
                )
                if outer._answer_handler is None:
                    raise AssertionError("Unexpected call to generate_content")
                return await outer._answer_handler(idx, kwargs)

            async def generate_content_stream(self, **kwargs: Any) -> AsyncGenerator[Any, None]:
                idx = len(outer.model_calls)
                outer.model_calls.append(
                    {
                        "method": "generate_content_stream",
                        "model": kwargs.get("model"),
                        "contents": list(kwargs.get("contents") or []),
                        "config": kwargs.get("config"),
                    }
                )
                if outer._stream_handler is None:
                    raise AssertionError("Unexpected call to generate_content_stream")
                chunks = await outer._stream_handler(idx, kwargs)

                async def _gen() -> AsyncGenerator[Any, None]:
                    for chunk in chunks:
                        yield chunk

                return _gen()

        class _FakeAio:
            def __init__(self) -> None:
                self.models = _FakeModels()

        if not omit_caches_api:
            self.caches: Any = _FakeAsyncCaches() if async_cache_create else _FakeSyncCaches()
        self.aio = _FakeAio()


def _configure_fake_key_manager(
    monkeypatch: pytest.MonkeyPatch,
    *,
    keys: List[str],
    client: Any,
) -> None:
    """Configure key_manager with isolated fake AIza keys and mock client factory."""
    monkeypatch.setattr(key_manager, "_keys", list(keys))
    monkeypatch.setattr(key_manager, "_index", 0)
    monkeypatch.setattr(key_manager, "_cooldowns", {})
    monkeypatch.setattr(key_manager, "_error_counts", {})
    monkeypatch.setattr(key_manager, "_success_counts", {})
    monkeypatch.setattr(key_manager, "_last_errors", {})
    monkeypatch.setattr(key_manager, "_clients", {})
    monkeypatch.setattr(key_manager, "get_client", lambda api_key=None: client)


async def _invoke_llm(
    llm: GeminiLLM,
    *,
    stream_mode: bool,
    prompt: str,
    context: str,
    max_tool_steps: int = 3,
) -> str:
    """Execute either generate_answer or generate_stream and collect full output text."""
    if not stream_mode:
        return await llm.generate_answer(
            prompt=prompt,
            context=context,
            history=None,
            max_tool_steps=max_tool_steps,
        )

    chunks: List[str] = []
    async for chunk in llm.generate_stream(
        prompt=prompt,
        context=context,
        history=None,
        max_tool_steps=max_tool_steps,
    ):
        chunks.append(chunk)
    return "".join(chunks)


@pytest.fixture(autouse=True)
def _reset_prompt_cache_singleton() -> Generator[None, None, None]:
    """Ensure prompt_cache_manager singleton holds no stale entries before or after each test."""
    mod = sys.modules.get("app.services.agent.prompt_cache")
    if mod is not None and hasattr(mod, "prompt_cache_manager"):
        mod.prompt_cache_manager.invalidate()
    yield
    mod = sys.modules.get("app.services.agent.prompt_cache")
    if mod is not None and hasattr(mod, "prompt_cache_manager"):
        mod.prompt_cache_manager.invalidate()


# ==============================================================================
# Case 1: Below min_chars threshold
# ==============================================================================


async def test_below_min_chars_skips_cache_creation_and_logs_fallback() -> None:
    """Case 1: Prompts shorter than min_chars skip caches.create, return None, and keep fallbacks == 0."""
    _, PromptCacheManager, _ = _prompt_cache_symbols()
    clock = _FakeClock(1000.0)
    manager = PromptCacheManager(ttl_seconds=1800, min_chars=4000, time_fn=clock)
    client = _MockGeminiClient()

    short_prompt = "x" * 3999
    with _capture_json_logs() as log_handler:
        cache_name = await manager.get_or_create_cache(
            model="gemini-2.5-flash",
            system_prompt=short_prompt,
            static_prefix="",
            client=client,
        )

    assert cache_name is None
    assert len(client.cache_create_calls) == 0

    stats = manager.get_stats()
    assert stats["fallbacks"] == 0
    assert stats["hits"] == 0
    assert stats["misses"] == 0
    assert stats["active_entries"] == 0

    cache_logs = _records_for_stage(log_handler, "cache")
    assert len(cache_logs) >= 1
    meta = cache_logs[-1]["meta"]
    assert meta["fallback"] is True
    assert meta["cache_hit"] is False


# ==============================================================================
# Case 2: Miss then Hit within TTL
# ==============================================================================


async def test_miss_then_hit_within_ttl_and_prefix_hash_formula() -> None:
    """Case 2: Cold miss creates cache once; warm hit within TTL reuses cache and logs cache_hit=True."""
    PromptCacheEntry, PromptCacheManager, _ = _prompt_cache_symbols()
    sample_entry = PromptCacheEntry(
        cache_name="cachedContents/sample",
        prefix_hash="0123456789abcdef",
        model="gemini-2.5-flash",
        expires_at=2800.0,
        cached_tokens=512,
    )
    assert sample_entry.cache_name == "cachedContents/sample"
    assert sample_entry.cached_tokens == 512

    clock = _FakeClock(1000.0)
    manager = PromptCacheManager(
        ttl_seconds=1800,
        min_chars=100,
        refresh_buffer_seconds=60.0,
        time_fn=clock,
    )
    client = _MockGeminiClient(cache_name_prefix="cachedContents/ntu_hit", cached_token_count=1440)

    model = "gemini-2.5-flash"
    system_prompt = "Quy chế Đào tạo Trường Đại học Nguyễn Trãi. " * 10
    static_prefix = "Phụ lục học bổng Khuyến khích học tập NTU. " * 5

    expected_hash = hashlib.sha256((model + system_prompt + static_prefix).encode("utf-8")).hexdigest()[:16]
    assert PromptCacheManager.compute_prefix_hash(model, system_prompt, static_prefix) == expected_hash

    with _capture_json_logs() as log_handler:
        first_name = await manager.get_or_create_cache(
            model=model,
            system_prompt=system_prompt,
            static_prefix=static_prefix,
            client=client,
        )
        assert manager.get_stats() == {
            "hits": 0,
            "misses": 1,
            "fallbacks": 0,
            "active_entries": 1,
        }

        clock.advance(300.0)
        second_name = await manager.get_or_create_cache(
            model=model,
            system_prompt=system_prompt,
            static_prefix=static_prefix,
            client=client,
        )

    assert first_name == "cachedContents/ntu_hit_1"
    assert second_name == first_name
    assert len(client.cache_create_calls) == 1
    assert manager.get_stats() == {
        "hits": 1,
        "misses": 1,
        "fallbacks": 0,
        "active_entries": 1,
    }

    cache_logs = _records_for_stage(log_handler, "cache")
    assert len(cache_logs) == 2
    assert cache_logs[0]["meta"]["cache_hit"] is False
    assert cache_logs[0]["meta"]["prefix_hash"] == expected_hash
    assert cache_logs[1]["meta"]["cache_hit"] is True
    assert cache_logs[1]["meta"]["prefix_hash"] == expected_hash
    assert cache_logs[1]["meta"]["fallback"] is False


# ==============================================================================
# Case 3: Prefix change invalidates lookup key & creates second entry
# ==============================================================================


@pytest.mark.parametrize("change_target", ["system_prompt", "static_prefix"])
async def test_prefix_change_creates_new_cache_entry(change_target: str) -> None:
    """Case 3: Changing system_prompt or static_prefix alters prefix_hash and creates a 2nd entry."""
    _, PromptCacheManager, _ = _prompt_cache_symbols()
    clock = _FakeClock(2000.0)
    manager = PromptCacheManager(ttl_seconds=1800, min_chars=50, time_fn=clock)
    client = _MockGeminiClient(cache_name_prefix="cachedContents/prefix")

    model = "gemini-2.5-flash"
    sys_a = "Hướng dẫn học vụ NTU phiên bản A. " * 8
    sys_b = "Hướng dẫn học vụ NTU phiên bản B. " * 8
    static_a = "Tài liệu tĩnh A. " * 8
    static_b = "Tài liệu tĩnh B. " * 8

    hash_1 = PromptCacheManager.compute_prefix_hash(model, sys_a, static_a)
    name_1 = await manager.get_or_create_cache(
        model=model,
        system_prompt=sys_a,
        static_prefix=static_a,
        client=client,
    )

    next_sys = sys_b if change_target == "system_prompt" else sys_a
    next_static = static_b if change_target == "static_prefix" else static_a
    hash_2 = PromptCacheManager.compute_prefix_hash(model, next_sys, next_static)

    assert hash_2 != hash_1
    name_2 = await manager.get_or_create_cache(
        model=model,
        system_prompt=next_sys,
        static_prefix=next_static,
        client=client,
    )

    assert name_1 != name_2
    assert len(client.cache_create_calls) == 2
    stats = manager.get_stats()
    assert stats["misses"] == 2
    assert stats["hits"] == 0
    assert stats["active_entries"] == 2

    cfg2 = client.cache_create_calls[1]["config"]
    assert cfg2.system_instruction == next_sys
    assert cfg2.contents == [next_static]


# ==============================================================================
# Case 4: TTL expiry, 60s refresh buffer & invalidate()
# ==============================================================================


async def test_ttl_refresh_buffer_and_invalidate_force_recreation() -> None:
    """Case 4: Advancing clock past expires_at - 60 and calling invalidate() force recreation."""
    _, PromptCacheManager, _ = _prompt_cache_symbols()
    clock = _FakeClock(1000.0)
    manager = PromptCacheManager(
        ttl_seconds=1800,
        min_chars=50,
        refresh_buffer_seconds=60.0,
        time_fn=clock,
    )
    client = _MockGeminiClient(cache_name_prefix="cachedContents/ttl")

    model = "gemini-2.5-flash"
    sys_a = "Quy chế đào tạo NTU mục A. " * 8
    sys_b = "Quy chế đào tạo NTU mục B. " * 8
    hash_a = PromptCacheManager.compute_prefix_hash(model, sys_a)

    # Created at t=1000 -> expires_at = 2800 -> refresh boundary = 2740
    name_1 = await manager.get_or_create_cache(model=model, system_prompt=sys_a, client=client)
    assert len(client.cache_create_calls) == 1

    # Just before the 60s refresh buffer (t=2739): still valid cache hit
    clock.now = 2739.0
    name_hit = await manager.get_or_create_cache(model=model, system_prompt=sys_a, client=client)
    assert name_hit == name_1
    assert len(client.cache_create_calls) == 1
    assert manager.get_stats()["hits"] == 1

    # Past expires_at - 60 (t=2741): proactive refresh recreates cache
    clock.now = 2741.0
    name_refreshed = await manager.get_or_create_cache(model=model, system_prompt=sys_a, client=client)
    assert name_refreshed != name_1
    assert len(client.cache_create_calls) == 2
    assert manager.get_stats()["misses"] == 2
    assert manager.get_stats()["active_entries"] == 1

    # Add second entry, then test selective invalidate(prefix_hash)
    name_b = await manager.get_or_create_cache(model=model, system_prompt=sys_b, client=client)
    assert len(client.cache_create_calls) == 3
    assert manager.get_stats()["active_entries"] == 2

    removed_one = manager.invalidate(hash_a)
    assert removed_one == 1
    assert manager.get_stats()["active_entries"] == 1

    # Entry B still hits; Entry A must recreate
    assert await manager.get_or_create_cache(model=model, system_prompt=sys_b, client=client) == name_b
    assert len(client.cache_create_calls) == 3
    name_a_recreated = await manager.get_or_create_cache(model=model, system_prompt=sys_a, client=client)
    assert name_a_recreated != name_refreshed
    assert len(client.cache_create_calls) == 4
    assert manager.get_stats()["active_entries"] == 2

    # Full invalidate() clears everything
    removed_all = manager.invalidate()
    assert removed_all == 2
    assert manager.get_stats()["active_entries"] == 0

    name_after_clear = await manager.get_or_create_cache(model=model, system_prompt=sys_a, client=client)
    assert name_after_clear != name_a_recreated
    assert len(client.cache_create_calls) == 5

    # invalidate_cache_name() removes exact cache name
    assert manager.invalidate_cache_name(str(name_after_clear)) == 1
    assert manager.get_stats()["active_entries"] == 0


# ==============================================================================
# Case 5: caches.create failure (429 & TimeoutError)
# ==============================================================================


@pytest.mark.parametrize(
    "failure_mode",
    ["rate_limit_429", "timeout_error", "timeout_hang", "missing_caches_api"],
)
async def test_caches_create_failure_returns_none_and_logs_fallback(failure_mode: str) -> None:
    """Case 5: 429, TimeoutError, slow timeout, and missing caches API never raise and log fallback=True."""
    _, PromptCacheManager, _ = _prompt_cache_symbols()
    clock = _FakeClock(1000.0)
    manager = PromptCacheManager(
        ttl_seconds=1800,
        min_chars=50,
        create_timeout_seconds=0.02,
        time_fn=clock,
    )

    if failure_mode == "rate_limit_429":
        client = _MockGeminiClient(cache_error=RuntimeError("429 RESOURCE_EXHAUSTED"))
    elif failure_mode == "timeout_error":
        client = _MockGeminiClient(cache_error=asyncio.TimeoutError("cache creation timed out"))
    elif failure_mode == "timeout_hang":
        client = _MockGeminiClient(async_cache_create=True, cache_delay_seconds=0.2)
    else:
        client = _MockGeminiClient(omit_caches_api=True)

    system_prompt = "Quy chế học vụ NTU đầy đủ cho kiểm thử lỗi tạo cache. " * 5
    with _capture_json_logs() as log_handler:
        result = await manager.get_or_create_cache(
            model="gemini-2.5-flash",
            system_prompt=system_prompt,
            client=client,
        )

    assert result is None
    stats = manager.get_stats()
    assert stats["fallbacks"] == 1
    assert stats["misses"] == 1
    assert stats["hits"] == 0
    assert stats["active_entries"] == 0

    cache_logs = _records_for_stage(log_handler, "cache")
    assert len(cache_logs) >= 1
    assert any(rec.get("meta", {}).get("fallback") is True for rec in cache_logs)
    assert all(rec.get("meta", {}).get("cache_hit") is False for rec in cache_logs)


# ==============================================================================
# Case 6: Async concurrency single-flight protection
# ==============================================================================


async def test_async_concurrency_invokes_caches_create_once() -> None:
    """Case 6: Concurrent cold requests with identical prefix invoke caches.create exactly once."""
    _, PromptCacheManager, _ = _prompt_cache_symbols()
    clock = _FakeClock(1000.0)
    manager = PromptCacheManager(ttl_seconds=1800, min_chars=50, time_fn=clock)
    client = _MockGeminiClient(
        cache_name_prefix="cachedContents/concurrent",
        async_cache_create=True,
        cache_delay_seconds=0.02,
    )

    system_prompt = "Quy chế đồng bộ concurrency NTU-EduBot. " * 6
    results = await asyncio.gather(
        *[
            manager.get_or_create_cache(
                model="gemini-2.5-flash",
                system_prompt=system_prompt,
                client=client,
            )
            for _ in range(8)
        ]
    )

    assert len(client.cache_create_calls) == 1
    assert len(set(results)) == 1
    assert results[0] == "cachedContents/concurrent_1"

    stats = manager.get_stats()
    assert stats["misses"] == 1
    assert stats["hits"] == 7
    assert stats["fallbacks"] == 0
    assert stats["active_entries"] == 1


# ==============================================================================
# Case 7: GeminiLLM integration with valid cache (answer & stream)
# ==============================================================================


@pytest.mark.parametrize("stream_mode", [False, True], ids=["generate_answer", "generate_stream"])
async def test_gemini_llm_uses_cached_content_and_logs_cached_tokens(
    stream_mode: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case 7: GeminiLLM passes cached_content without duplicating system_instruction/tools and logs cached_tokens."""
    _, _, prompt_cache_manager = _prompt_cache_symbols()
    monkeypatch.setattr(settings, "ENABLE_PROMPT_CACHING", True)
    monkeypatch.setattr(settings, "PROMPT_CACHE_TTL_SECONDS", 1800)
    monkeypatch.setattr(settings, "PROMPT_CACHE_MIN_CHARS", 4000)

    expected_text = "Theo Điều 12 Quy chế NTU, sinh viên cần GPA từ 3.20 để đạt học bổng Giỏi."

    async def _answer(idx: int, kwargs: Dict[str, Any]) -> types.GenerateContentResponse:
        return _make_text_response(expected_text, cached_tokens=1536)

    async def _stream(idx: int, kwargs: Dict[str, Any]) -> List[types.GenerateContentResponse]:
        return [
            _make_text_response("Theo Điều 12 Quy chế NTU, "),
            _make_text_response(
                "sinh viên cần GPA từ 3.20 để đạt học bổng Giỏi.",
                cached_tokens=1536,
            ),
        ]

    client = _MockGeminiClient(
        cache_name_prefix="cachedContents/llm_valid",
        cached_token_count=1536,
        answer_handler=_answer,
        stream_handler=_stream,
    )
    _configure_fake_key_manager(
        monkeypatch,
        keys=["AIzaSyFakeCacheValidKey01_1234567890"],
        client=client,
    )

    llm = GeminiLLM(model="gemini-2.5-flash")

    with _capture_json_logs() as log_handler:
        first_output = await _invoke_llm(
            llm,
            stream_mode=stream_mode,
            prompt="Điều kiện học bổng loại Giỏi là gì?",
            context="Điều 12. Học bổng loại Giỏi yêu cầu GPA >= 3.20 và ĐRL >= 80.",
        )
        second_output = await _invoke_llm(
            llm,
            stream_mode=stream_mode,
            prompt="Còn điểm rèn luyện thì sao?",
            context="Điều 12. Điểm rèn luyện loại Giỏi yêu cầu >= 80.",
        )

    assert first_output == expected_text
    assert second_output == expected_text
    assert len(client.cache_create_calls) == 1
    assert len(client.model_calls) == 2

    # Ensure cache creation received SYSTEM_PROMPT and tools, while GenerateContentConfig avoided duplication
    create_cfg = client.cache_create_calls[0]["config"]
    assert create_cfg.system_instruction == SYSTEM_PROMPT
    assert create_cfg.tools is not None

    for call in client.model_calls:
        cfg = call["config"]
        assert isinstance(cfg, types.GenerateContentConfig)
        assert cfg.cached_content == "cachedContents/llm_valid_1"
        assert cfg.system_instruction is None
        assert cfg.tools is None

    llm_logs = _records_for_stage(log_handler, "llm")
    assert len(llm_logs) == 2
    for rec in llm_logs:
        meta = rec["meta"]
        assert meta["fallback"] is False
        assert meta["cache_hit"] is True
        assert isinstance(meta["cached_tokens"], int) and not isinstance(meta["cached_tokens"], bool)
        assert meta["cached_tokens"] == 1536

    cache_logs = _records_for_stage(log_handler, "cache")
    assert len(cache_logs) >= 2
    assert cache_logs[-1]["meta"]["cache_hit"] is True
    assert prompt_cache_manager.get_stats()["active_entries"] == 1


# ==============================================================================
# Case 8: GeminiLLM fallback paths (cache create fail, disabled flag, remote 404)
# ==============================================================================


@pytest.mark.parametrize("stream_mode", [False, True], ids=["generate_answer", "generate_stream"])
async def test_gemini_llm_falls_back_to_system_instruction_when_cache_create_fails(
    stream_mode: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case 8a: When caches.create fails, GeminiLLM cleanly uses system_instruction=SYSTEM_PROMPT."""
    _, _, prompt_cache_manager = _prompt_cache_symbols()
    monkeypatch.setattr(settings, "ENABLE_PROMPT_CACHING", True)
    monkeypatch.setattr(settings, "PROMPT_CACHE_TTL_SECONDS", 1800)
    monkeypatch.setattr(settings, "PROMPT_CACHE_MIN_CHARS", 4000)

    expected_text = "Bạn cần tối thiểu 15 tín chỉ để xét học bổng KKHT theo Điều 12 nhé."
    before_fallbacks = prompt_cache_manager.get_stats()["fallbacks"]

    async def _answer(idx: int, kwargs: Dict[str, Any]) -> types.GenerateContentResponse:
        return _make_text_response(expected_text)

    async def _stream(idx: int, kwargs: Dict[str, Any]) -> List[types.GenerateContentResponse]:
        return [_make_text_response(expected_text)]

    client = _MockGeminiClient(
        cache_error=RuntimeError("429 RESOURCE_EXHAUSTED"),
        answer_handler=_answer,
        stream_handler=_stream,
    )
    _configure_fake_key_manager(
        monkeypatch,
        keys=["AIzaSyFakeCacheCreateFail01_1234567890"],
        client=client,
    )

    llm = GeminiLLM(model="gemini-2.5-flash")
    with _capture_json_logs() as log_handler:
        output = await _invoke_llm(
            llm,
            stream_mode=stream_mode,
            prompt="Cần bao nhiêu tín chỉ để xét học bổng?",
            context="Điều 12. Tối thiểu 15 tín chỉ trong học kỳ.",
        )

    assert output == expected_text
    assert len(client.model_calls) == 1
    cfg = client.model_calls[0]["config"]
    assert cfg.cached_content is None
    assert cfg.system_instruction == SYSTEM_PROMPT
    assert cfg.tools is not None

    assert prompt_cache_manager.get_stats()["fallbacks"] >= before_fallbacks + 1
    llm_logs = _records_for_stage(log_handler, "llm")
    assert len(llm_logs) == 1
    assert llm_logs[0]["meta"]["fallback"] is False
    assert llm_logs[0]["meta"]["cache_hit"] is False


@pytest.mark.parametrize("stream_mode", [False, True], ids=["generate_answer", "generate_stream"])
async def test_gemini_llm_skips_cache_when_disabled_in_settings(
    stream_mode: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case 8b: When ENABLE_PROMPT_CACHING=False, GeminiLLM skips caches.create and uses system_instruction."""
    monkeypatch.setattr(settings, "ENABLE_PROMPT_CACHING", False)
    monkeypatch.setattr(settings, "PROMPT_CACHE_TTL_SECONDS", 1800)
    monkeypatch.setattr(settings, "PROMPT_CACHE_MIN_CHARS", 4000)

    expected_text = "Quy chế đào tạo NTU tính điểm GPA theo thang 4.0."

    async def _answer(idx: int, kwargs: Dict[str, Any]) -> types.GenerateContentResponse:
        return _make_text_response(expected_text)

    async def _stream(idx: int, kwargs: Dict[str, Any]) -> List[types.GenerateContentResponse]:
        return [_make_text_response(expected_text)]

    client = _MockGeminiClient(
        answer_handler=_answer,
        stream_handler=_stream,
    )
    _configure_fake_key_manager(
        monkeypatch,
        keys=["AIzaSyFakeCacheDisabled01_1234567890"],
        client=client,
    )

    llm = GeminiLLM(model="gemini-2.5-flash")
    with _capture_json_logs() as log_handler:
        output = await _invoke_llm(
            llm,
            stream_mode=stream_mode,
            prompt="Trường tính GPA thang điểm nào?",
            context="Điều 9. Thang điểm 4.0.",
        )

    assert output == expected_text
    assert len(client.cache_create_calls) == 0
    assert len(client.model_calls) == 1
    cfg = client.model_calls[0]["config"]
    assert cfg.cached_content is None
    assert cfg.system_instruction == SYSTEM_PROMPT
    assert cfg.tools is not None

    llm_logs = _records_for_stage(log_handler, "llm")
    assert len(llm_logs) == 1
    assert llm_logs[0]["meta"]["fallback"] is False
    assert llm_logs[0]["meta"]["cache_hit"] is False


@pytest.mark.parametrize("stream_mode", [False, True], ids=["generate_answer", "generate_stream"])
async def test_gemini_llm_invalidates_and_retries_uncached_on_remote_cache_404(
    stream_mode: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case 8c: Remote cache 404 error invalidates stale cache entry and succeeds via uncached fallback."""
    _, _, prompt_cache_manager = _prompt_cache_symbols()
    monkeypatch.setattr(settings, "ENABLE_PROMPT_CACHING", True)
    monkeypatch.setattr(settings, "PROMPT_CACHE_TTL_SECONDS", 1800)
    monkeypatch.setattr(settings, "PROMPT_CACHE_MIN_CHARS", 4000)

    expected_text = "Theo Điều 15 Quy chế NTU, sinh viên cần hoàn thành >= 85% tổng tín chỉ để nhận ĐATN."

    async def _answer(idx: int, kwargs: Dict[str, Any]) -> types.GenerateContentResponse:
        cfg = kwargs.get("config")
        if getattr(cfg, "cached_content", None):
            raise RuntimeError("404 NOT_FOUND: CachedContent not found on server")
        return _make_text_response(expected_text)

    async def _stream(idx: int, kwargs: Dict[str, Any]) -> List[types.GenerateContentResponse]:
        cfg = kwargs.get("config")
        if getattr(cfg, "cached_content", None):
            raise RuntimeError("404 NOT_FOUND: CachedContent not found on server")
        return [_make_text_response(expected_text)]

    client = _MockGeminiClient(
        cache_name_prefix="cachedContents/remote_stale",
        answer_handler=_answer,
        stream_handler=_stream,
    )
    _configure_fake_key_manager(
        monkeypatch,
        keys=["AIzaSyFakeRemote404Test01_1234567890"],
        client=client,
    )

    llm = GeminiLLM(model="gemini-2.5-flash")
    with _capture_json_logs() as log_handler:
        output = await _invoke_llm(
            llm,
            stream_mode=stream_mode,
            prompt="Điều kiện nhận đồ án tốt nghiệp là gì?",
            context="Điều 15. Sinh viên tích lũy >= 85% tổng số tín chỉ.",
        )

    assert output == expected_text
    assert len(client.model_calls) >= 2

    first_cfg = client.model_calls[0]["config"]
    retry_cfg = client.model_calls[1]["config"]
    assert first_cfg.cached_content == "cachedContents/remote_stale_1"
    assert first_cfg.system_instruction is None
    assert retry_cfg.cached_content is None
    assert retry_cfg.system_instruction == SYSTEM_PROMPT
    assert retry_cfg.tools is not None

    # Stale cache entry must be purged so future calls re-create cleanly
    assert prompt_cache_manager.get_stats()["active_entries"] == 0

    llm_logs = _records_for_stage(log_handler, "llm")
    assert len(llm_logs) == 1
    assert llm_logs[0]["meta"]["fallback"] is False
    assert llm_logs[0]["meta"]["cache_hit"] is False


# ==============================================================================
# Case 9: API key isolation & zero secret leakage in logs
# ==============================================================================


async def test_different_api_keys_are_isolated_and_never_logged_raw() -> None:
    """Case 9: Distinct api_key values maintain separate scoped caches and never appear in JSON logs."""
    _, PromptCacheManager, _ = _prompt_cache_symbols()
    clock = _FakeClock(1000.0)
    manager = PromptCacheManager(ttl_seconds=1800, min_chars=50, time_fn=clock)

    key_alpha = "AIzaSyIsolatedAlphaKeySecret1234567890"
    key_beta = "AIzaSyIsolatedBetaKeySecret0987654321"
    key_fail = "AIzaSyIsolatedFailKeySecret5555555555"

    client_ok = _MockGeminiClient(cache_name_prefix="cachedContents/scoped")
    client_fail = _MockGeminiClient(
        cache_error=RuntimeError(f"429 quota error for key {key_fail}")
    )
    system_prompt = "Quy chế đào tạo NTU dùng chung cho hai khóa API khác nhau. " * 6

    with _capture_json_logs() as log_handler:
        name_alpha = await manager.get_or_create_cache(
            model="gemini-2.5-flash",
            system_prompt=system_prompt,
            client=client_ok,
            api_key=key_alpha,
        )
        name_beta = await manager.get_or_create_cache(
            model="gemini-2.5-flash",
            system_prompt=system_prompt,
            client=client_ok,
            api_key=key_beta,
        )
        hit_alpha = await manager.get_or_create_cache(
            model="gemini-2.5-flash",
            system_prompt=system_prompt,
            client=client_ok,
            api_key=key_alpha,
        )
        hit_beta = await manager.get_or_create_cache(
            model="gemini-2.5-flash",
            system_prompt=system_prompt,
            client=client_ok,
            api_key=key_beta,
        )
        fail_res = await manager.get_or_create_cache(
            model="gemini-2.5-flash",
            system_prompt=system_prompt,
            client=client_fail,
            api_key=key_fail,
        )

    assert name_alpha is not None and name_beta is not None
    assert name_alpha != name_beta
    assert hit_alpha == name_alpha
    assert hit_beta == name_beta
    assert fail_res is None
    assert len(client_ok.cache_create_calls) == 2
    assert manager.get_stats() == {
        "hits": 2,
        "misses": 3,
        "fallbacks": 1,
        "active_entries": 2,
    }

    assert len(log_handler.lines) >= 5
    for line in log_handler.lines:
        assert key_alpha not in line
        assert key_beta not in line
        assert key_fail not in line


def test_logging_sanitization_preserves_cached_tokens_int_and_redacts_secrets() -> None:
    """Integer cached_tokens telemetry passes through _sanitize_meta while secrets remain redacted."""
    raw_meta: Dict[str, Any] = {
        "cached_tokens": 1536,
        "cache_hit": True,
        "api_key": "AIzaSySecretKeyNeverLeak1234567890",
        "access_token": "secret-access-token-value",
        "Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
    }
    sanitized = _sanitize_meta(raw_meta)

    assert sanitized["cached_tokens"] == 1536
    assert isinstance(sanitized["cached_tokens"], int) and not isinstance(sanitized["cached_tokens"], bool)
    assert sanitized["cache_hit"] is True
    assert sanitized["api_key"] == REDACTED_VALUE
    assert sanitized["access_token"] == REDACTED_VALUE
    assert sanitized["Authorization"] == REDACTED_VALUE

    leaked_str_meta = _sanitize_meta({"cached_tokens": "AIzaSyNotAnIntSecret1234567890"})
    assert leaked_str_meta["cached_tokens"] == REDACTED_VALUE
