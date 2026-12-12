"""Gemini explicit Context Caching manager with TTL refresh, loop-safe locking, and fallback."""
import asyncio
from dataclasses import dataclass
import hashlib
import inspect
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import weakref
from google.genai import types
from app.core.config import settings
from app.core.key_manager import key_manager
from app.core.logging import get_logger, log_latency

__all__ = [
    "PromptCacheEntry",
    "PromptCacheManager",
    "prompt_cache_manager",
]

logger = get_logger(__name__)


@dataclass
class PromptCacheEntry:
    """In-memory metadata describing an active Gemini cached content entry."""

    cache_name: str
    prefix_hash: str
    model: str
    expires_at: float
    cached_tokens: int = 0


class PromptCacheManager:
    """Thread-safe and multi-event-loop-safe manager for Gemini Context Caching."""

    def __init__(
        self,
        *,
        ttl_seconds: Optional[int] = None,
        min_chars: Optional[int] = None,
        refresh_buffer_seconds: float = 60.0,
        create_timeout_seconds: float = 2.5,
        time_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self._ttl_seconds: Optional[int] = ttl_seconds
        self._min_chars: Optional[int] = min_chars
        self._refresh_buffer_seconds: float = float(refresh_buffer_seconds)
        self._create_timeout_seconds: float = float(create_timeout_seconds)
        self._time_fn: Callable[[], float] = (
            time_fn if time_fn is not None else time.monotonic
        )

        # Separate sync state lock from per-loop asyncio locks so sync invalidation
        # never deadlocks or blocks on an event loop, and repeated test loops stay isolated.
        self._state_lock: threading.Lock = threading.Lock()
        self._loop_locks: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Lock
        ] = weakref.WeakKeyDictionary()
        self._fallback_loop_locks: Dict[int, asyncio.Lock] = {}

        self._entries: Dict[Tuple[str, str, bool], PromptCacheEntry] = {}
        self._hits: int = 0
        self._misses: int = 0
        self._fallbacks: int = 0

    def _get_loop_lock(self) -> asyncio.Lock:
        """Lazily return an asyncio.Lock bound to the currently running event loop."""
        loop = asyncio.get_running_loop()
        with self._state_lock:
            lock = self._loop_locks.get(loop)
            if lock is not None:
                return lock

            lock = asyncio.Lock()
            try:
                self._loop_locks[loop] = lock
                return lock
            except TypeError:
                # Non-weakrefable loop doubles fall back to a bounded id-keyed lookup.
                loop_id = id(loop)
                existing = self._fallback_loop_locks.get(loop_id)
                if existing is not None:
                    return existing
                if len(self._fallback_loop_locks) >= 64:
                    self._fallback_loop_locks.clear()
                self._fallback_loop_locks[loop_id] = lock
                return lock

    def _resolve_ttl_seconds(self, ttl_seconds: Optional[int]) -> int:
        """Resolve effective TTL seconds from call override, instance override, or settings."""
        raw_ttl = (
            ttl_seconds
            if ttl_seconds is not None
            else (
                self._ttl_seconds
                if self._ttl_seconds is not None
                else getattr(settings, "PROMPT_CACHE_TTL_SECONDS", 1800)
            )
        )
        return max(1, int(1800 if raw_ttl is None else raw_ttl))

    def _resolve_min_chars(self, min_chars: Optional[int]) -> int:
        """Resolve minimum prompt character threshold before creating remote caches."""
        raw_min_chars = (
            min_chars
            if min_chars is not None
            else (
                self._min_chars
                if self._min_chars is not None
                else getattr(settings, "PROMPT_CACHE_MIN_CHARS", 4000)
            )
        )
        return max(0, int(4000 if raw_min_chars is None else raw_min_chars))

    @staticmethod
    def compute_prefix_hash(
        model: str,
        system_prompt: str,
        static_prefix: str = "",
    ) -> str:
        """Compute deterministic 16-character SHA-256 prefix hash for cache keys."""
        payload = f"{model or ''}{system_prompt or ''}{static_prefix or ''}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _resolve_caches_api(resolved_client: Any) -> Optional[Any]:
        """Select sync `client.caches` or async `client.aio.caches` if `create` is callable."""
        sync_caches = getattr(resolved_client, "caches", None)
        if sync_caches is not None and callable(getattr(sync_caches, "create", None)):
            return sync_caches

        aio_ns = getattr(resolved_client, "aio", None)
        aio_caches = getattr(aio_ns, "caches", None) if aio_ns is not None else None
        if aio_caches is not None and callable(getattr(aio_caches, "create", None)):
            return aio_caches

        return None

    @staticmethod
    def _extract_cached_tokens(cached: Any) -> int:
        """Extract cached token count from `usage_metadata.total_token_count` safely."""
        usage_meta = getattr(cached, "usage_metadata", None)
        if usage_meta is None:
            return 0
        if isinstance(usage_meta, dict):
            raw_tokens = usage_meta.get("total_token_count", 0)
        else:
            raw_tokens = getattr(usage_meta, "total_token_count", 0)
        if isinstance(raw_tokens, (int, float, str)) and not isinstance(
            raw_tokens, bool
        ):
            try:
                return int(raw_tokens or 0)
            except (TypeError, ValueError):
                return 0
        return 0

    async def _call_caches_create(
        self,
        *,
        caches_api: Any,
        model: str,
        cache_config: types.CreateCachedContentConfig,
    ) -> Any:
        """Invoke `caches_api.create` under `create_timeout_seconds` for sync or async clients."""
        create_fn = caches_api.create
        if inspect.iscoroutinefunction(create_fn):
            return await asyncio.wait_for(
                create_fn(model=model, config=cache_config),
                timeout=self._create_timeout_seconds,
            )

        result = await asyncio.wait_for(
            asyncio.to_thread(create_fn, model=model, config=cache_config),
            timeout=self._create_timeout_seconds,
        )
        if inspect.isawaitable(result):
            return await asyncio.wait_for(
                result,
                timeout=self._create_timeout_seconds,
            )
        return result

    def _record_creation_failure(
        self,
        exc: Exception,
        prefix_hash: str,
        log_meta: Dict[str, Any],
    ) -> None:
        """Increment fallback counter and emit warning without logging secret payloads."""
        error_type = type(exc).__name__
        with self._state_lock:
            self._fallbacks += 1
        log_meta["fallback"] = True
        log_meta["cached_tokens"] = 0
        log_meta["error_type"] = error_type
        logger.warning(
            "Prompt cache creation failed (%s); using uncached fallback",
            error_type,
            extra={
                "stage": "cache",
                "event": "prompt_cache_fallback",
                "meta": {
                    "cache_hit": False,
                    "prefix_hash": prefix_hash,
                    "cached_tokens": 0,
                    "fallback": True,
                    "error_type": error_type,
                },
            },
        )
        return None

    async def get_or_create_cache(
        self,
        *,
        model: str,
        system_prompt: str,
        static_prefix: str = "",
        tools: Optional[List[Any]] = None,
        client: Optional[Any] = None,
        api_key: Optional[str] = None,
        ttl_seconds: Optional[int] = None,
        min_chars: Optional[int] = None,
    ) -> Optional[str]:
        """Return an active cached content name or `None` to fall back to uncached prompting."""
        prefix_hash = self.compute_prefix_hash(model, system_prompt, static_prefix)
        effective_ttl = self._resolve_ttl_seconds(ttl_seconds)
        effective_min_chars = self._resolve_min_chars(min_chars)
        # Hash the API key scope so per-key caches stay isolated without persisting raw keys.
        scope_key = (
            hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:8]
            if api_key
            else "default"
        )

        async with log_latency(
            stage="cache",
            event="prompt_cache_lookup",
            meta={
                "cache_hit": False,
                "prefix_hash": prefix_hash,
                "cached_tokens": 0,
                "fallback": False,
            },
        ) as log_meta:
            total_chars = len(system_prompt or "") + len(static_prefix or "")
            if total_chars < effective_min_chars:
                log_meta["fallback"] = True
                log_meta["reason"] = "below_min_chars"
                return None

            entry_key: Tuple[str, str, bool] = (scope_key, prefix_hash, bool(tools))
            loop_lock = self._get_loop_lock()

            async with loop_lock:
                now = self._time_fn()
                with self._state_lock:
                    entry = self._entries.get(entry_key)
                    if (
                        entry is not None
                        and now < entry.expires_at - self._refresh_buffer_seconds
                    ):
                        self._hits += 1
                        hit_cache_name: Optional[str] = entry.cache_name
                        hit_cached_tokens = entry.cached_tokens
                    else:
                        hit_cache_name = None
                        hit_cached_tokens = 0
                        self._misses += 1
                        if entry is not None:
                            # Remove expired/refresh-due entry before attempting recreation.
                            self._entries.pop(entry_key, None)

                if hit_cache_name is not None:
                    log_meta["cache_hit"] = True
                    log_meta["cached_tokens"] = hit_cached_tokens
                    log_meta["fallback"] = False
                    return hit_cache_name

                try:
                    resolved_client = (
                        client
                        if client is not None
                        else key_manager.get_client(api_key=api_key)
                    )
                except Exception as exc:
                    return self._record_creation_failure(exc, prefix_hash, log_meta)

                caches_api = self._resolve_caches_api(resolved_client)
                if caches_api is None:
                    with self._state_lock:
                        self._fallbacks += 1
                    log_meta["fallback"] = True
                    log_meta["reason"] = "caches_api_unavailable"
                    logger.warning(
                        "Gemini caches API unavailable; falling back to uncached prompt",
                        extra={
                            "stage": "cache",
                            "event": "prompt_cache_fallback",
                            "meta": {
                                "cache_hit": False,
                                "prefix_hash": prefix_hash,
                                "cached_tokens": 0,
                                "fallback": True,
                            },
                        },
                    )
                    return None

                try:
                    config_kwargs: Dict[str, Any] = {
                        "system_instruction": system_prompt,
                        "ttl": f"{effective_ttl}s",
                    }
                    if static_prefix:
                        config_kwargs["contents"] = [static_prefix]
                    if tools:
                        config_kwargs["tools"] = tools

                    cache_config = types.CreateCachedContentConfig(**config_kwargs)
                    cached = await self._call_caches_create(
                        caches_api=caches_api,
                        model=model,
                        cache_config=cache_config,
                    )

                    cache_name = getattr(cached, "name", None)
                    if not cache_name or not str(cache_name).strip():
                        raise ValueError("Empty cached content name")

                    normalized_name = str(cache_name)
                    cached_tokens = self._extract_cached_tokens(cached)
                    new_entry = PromptCacheEntry(
                        cache_name=normalized_name,
                        prefix_hash=prefix_hash,
                        model=model,
                        expires_at=self._time_fn() + effective_ttl,
                        cached_tokens=cached_tokens,
                    )
                    with self._state_lock:
                        self._entries[entry_key] = new_entry

                    log_meta["cached_tokens"] = cached_tokens
                    log_meta["cache_hit"] = False
                    log_meta["fallback"] = False
                    return normalized_name
                except Exception as exc:
                    return self._record_creation_failure(exc, prefix_hash, log_meta)

    def invalidate(self, prefix_hash: Optional[str] = None) -> int:
        """Invalidate matching entries by `prefix_hash`, or clear all entries when `None`."""
        with self._state_lock:
            if prefix_hash is None:
                removed = len(self._entries)
                self._entries.clear()
                return removed

            matching_keys = [key for key in self._entries if key[1] == prefix_hash]
            for key in matching_keys:
                del self._entries[key]
            return len(matching_keys)

    def invalidate_cache_name(self, cache_name: str) -> int:
        """Invalidate all cached entries matching a specific remote `cache_name`."""
        with self._state_lock:
            matching_keys = [
                key
                for key, entry in self._entries.items()
                if entry.cache_name == cache_name
            ]
            for key in matching_keys:
                del self._entries[key]
            return len(matching_keys)

    def get_stats(self) -> Dict[str, int]:
        """Return cache hit, miss, fallback, and active entry counters."""
        with self._state_lock:
            return {
                "hits": self._hits,
                "misses": self._misses,
                "fallbacks": self._fallbacks,
                "active_entries": len(self._entries),
            }


prompt_cache_manager: PromptCacheManager = PromptCacheManager()
