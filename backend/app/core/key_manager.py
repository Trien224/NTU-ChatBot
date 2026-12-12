"""Thread-safe Gemini API Key Rotation Manager with Cooldown and Failover Support.

Handles round-robin key scheduling, automatic detection and tagging of 429 Rate Limit
or Quota Exceeded errors, dynamic cooldown timeouts, and automatic backup key failover.
"""
import logging
import threading
import time
from typing import Any, Dict, List, Optional
from app.core.config import settings

logger = logging.getLogger(__name__)


class GeminiKeyManager:
    """Thread-safe Round-Robin Manager with cooldown tracking and automated backup failover."""

    def __init__(
        self,
        keys: Optional[List[str]] = None,
        default_cooldown: float = 60.0,
    ) -> None:
        """Initialize the GeminiKeyManager.

        Args:
            keys: Optional explicit list of API keys. Defaults to settings.GEMINI_API_KEYS.
            default_cooldown: Cooldown duration in seconds when 429/Quota error occurs (default 60s).
        """
        self._lock: threading.RLock = threading.RLock()
        self.default_cooldown: float = default_cooldown
        self._index: int = 0
        self._keys: List[str] = []
        self._cooldowns: Dict[str, float] = {}  # key -> cooldown_until_timestamp
        self._error_counts: Dict[str, int] = {}  # key -> total error count
        self._success_counts: Dict[str, int] = {}  # key -> total success count
        self._last_errors: Dict[str, str] = {}  # key -> last error message
        self._clients: Dict[str, Any] = {}  # key -> genai.Client cache

        initial_keys = keys if keys is not None else settings.gemini_keys_list
        self.reload_keys(initial_keys)

    def reload_keys(self, new_keys: List[str]) -> None:
        """Reload the key list and reset the state in a thread-safe manner.

        Args:
            new_keys: New list of API keys to configure.
        """
        with self._lock:
            self._keys = [k.strip() for k in new_keys if k and k.strip()]
            self._index = 0
            self._cooldowns.clear()
            self._clients.clear()
            logger.info("GeminiKeyManager reloaded with %d keys.", len(self._keys))

    def is_in_cooldown(self, api_key: str) -> bool:
        """Check whether a specific API key is currently in cooldown.

        Automatically lifts cooldown if the cooldown expiration timestamp has passed.

        Args:
            api_key: The API key to check.

        Returns:
            bool: True if key is currently cooled down, False otherwise.
        """
        with self._lock:
            if api_key not in self._cooldowns:
                return False
            until = self._cooldowns[api_key]
            now = time.time()
            if now < until:
                return True
            # Cooldown expired, lift cooldown
            del self._cooldowns[api_key]
            logger.info(
                "Gemini API key ...%s cooldown expired; restored to active pool.",
                api_key[-6:] if len(api_key) >= 6 else "***",
            )
            return False

    def get_remaining_cooldown(self, api_key: str) -> float:
        """Get the remaining cooldown time in seconds for a key."""
        with self._lock:
            if api_key in self._cooldowns:
                rem = self._cooldowns[api_key] - time.time()
                return max(0.0, rem)
            return 0.0

    def mark_cooldown(
        self,
        api_key: str,
        cooldown_seconds: Optional[float] = None,
        error_message: str = "",
    ) -> None:
        """Mark an API key as in cooldown due to 429/Quota or rate limit issues.

        Args:
            api_key: The exhausted or rate-limited API key.
            cooldown_seconds: Duration in seconds for cooldown. Defaults to default_cooldown.
            error_message: Optional error message or exception reason.
        """
        with self._lock:
            duration = cooldown_seconds if cooldown_seconds is not None else self.default_cooldown
            self._cooldowns[api_key] = time.time() + duration
            self._error_counts[api_key] = self._error_counts.get(api_key, 0) + 1
            if error_message:
                self._last_errors[api_key] = str(error_message)[:200]
            logger.warning(
                "Gemini API key ...%s marked in cooldown for %.1fs (Total fails: %d). Reason: %s",
                api_key[-6:] if len(api_key) >= 6 else "***",
                duration,
                self._error_counts[api_key],
                error_message or "429 / Quota Exceeded",
            )

    def mark_success(self, api_key: str) -> None:
        """Mark a successful operation for an API key, clearing any stale cooldown state."""
        with self._lock:
            if api_key in self._cooldowns:
                del self._cooldowns[api_key]
            self._success_counts[api_key] = self._success_counts.get(api_key, 0) + 1

    def get_available_keys(self) -> List[str]:
        """Return list of keys that are not currently in cooldown."""
        with self._lock:
            return [k for k in self._keys if not self.is_in_cooldown(k)]

    def get_next_key(self) -> str:
        """Retrieve the next healthy Gemini API key using round-robin rotation.

        If all keys are currently in cooldown, automatically falls back to the key
        with the earliest cooldown expiration to prevent total system starvation.

        Returns:
            str: An active or best-available Gemini API key.

        Raises:
            ValueError: If no Gemini API keys are configured at all.
        """
        with self._lock:
            if not self._keys:
                current_keys = settings.gemini_keys_list
                if current_keys:
                    self.reload_keys(current_keys)
                else:
                    raise ValueError(
                        "No Gemini API keys configured. Please specify GEMINI_API_KEYS in your environment or .env file."
                    )

            # Filter keys that are NOT in cooldown
            active_keys = [k for k in self._keys if not self.is_in_cooldown(k)]

            if active_keys:
                key = active_keys[self._index % len(active_keys)]
                self._index = (self._index + 1) % len(active_keys)
                return key

            # Fallback when all keys are in cooldown: select the key with lowest remaining cooldown
            logger.warning(
                "All %d Gemini API keys are currently in cooldown! Selecting key with earliest cooldown expiration.",
                len(self._keys),
            )
            best_key = min(self._keys, key=lambda k: self._cooldowns.get(k, 0.0))
            return best_key

    def get_backup_key(
        self,
        failed_key: Optional[str] = None,
        exc: Optional[Exception] = None,
        cooldown_seconds: Optional[float] = None,
    ) -> str:
        """Mark failed key into cooldown and automatically switch to the next backup key.

        Args:
            failed_key: The key that failed (optional).
            exc: The exception encountered.
            cooldown_seconds: Cooldown duration in seconds.

        Returns:
            str: An alternative healthy backup API key.
        """
        with self._lock:
            if failed_key:
                err_msg = str(exc) if exc else "Automatic failover switch"
                self.mark_cooldown(failed_key, cooldown_seconds=cooldown_seconds, error_message=err_msg)
            backup_key = self.get_next_key()
            logger.info(
                "Switched from failed key ...%s to backup key ...%s",
                failed_key[-6:] if failed_key and len(failed_key) >= 6 else "***",
                backup_key[-6:] if len(backup_key) >= 6 else "***",
            )
            return backup_key

    @staticmethod
    def is_quota_or_rate_limit_error(exc: Exception) -> bool:
        """Detect whether an exception is related to rate limiting (429) or quota exhaustion."""
        if not exc:
            return False
        err_str = str(exc).lower()
        patterns = [
            "429",
            "resource_exhausted",
            "quota",
            "too many requests",
            "rate limit",
            "rate_limit_exceeded",
            "daily limit",
            "credits",
            "exhausted",
        ]
        if any(p in err_str for p in patterns):
            return True

        # Check status code attribute if available
        status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
        if status_code in (429, "429", "RESOURCE_EXHAUSTED"):
            return True
        return False

    def handle_api_error(
        self,
        api_key: str,
        exc: Exception,
        cooldown_seconds: Optional[float] = None,
    ) -> str:
        """Inspect API error; if 429/Quota issue, enter cooldown and return next backup key.

        Args:
            api_key: The API key that encountered the error.
            exc: The caught exception.
            cooldown_seconds: Optional custom cooldown duration.

        Returns:
            str: The next backup key to retry with.
        """
        with self._lock:
            if self.is_quota_or_rate_limit_error(exc):
                return self.get_backup_key(
                    failed_key=api_key,
                    exc=exc,
                    cooldown_seconds=cooldown_seconds,
                )
            else:
                self._error_counts[api_key] = self._error_counts.get(api_key, 0) + 1
                return self.get_next_key()

    def get_client(self, api_key: Optional[str] = None) -> Any:
        """Retrieve or create a cached Google GenAI Client instance.

        Args:
            api_key: Optional Gemini API key. If omitted, fetches the next round-robin key.

        Returns:
            genai.Client: Reusable Google GenAI client instance.
        """
        if not api_key:
            api_key = self.get_next_key()
        with self._lock:
            if api_key not in self._clients:
                from google import genai
                self._clients[api_key] = genai.Client(api_key=api_key)
            return self._clients[api_key]

    @property
    def total_keys(self) -> int:
        """Return the count of configured keys."""
        return len(self._keys)

    @property
    def available_keys_count(self) -> int:
        """Return count of active keys not currently in cooldown."""
        return len(self.get_available_keys())

    @property
    def cooldown_keys_count(self) -> int:
        """Return count of keys currently in cooldown."""
        with self._lock:
            return len([k for k in self._keys if self.is_in_cooldown(k)])

    @property
    def valid_aiza_keys(self) -> List[str]:
        """Return list of active non-cooldown keys starting with standard prefix 'AIza'.

        If all 'AIza' keys are in cooldown, falls back to all configured 'AIza' keys.
        """
        with self._lock:
            aiza_keys = [k for k in self._keys if k and k.startswith("AIza")]
            active_aiza = [k for k in aiza_keys if not self.is_in_cooldown(k)]
            return active_aiza if active_aiza else aiza_keys

    @property
    def has_valid_aiza_keys(self) -> bool:
        """Check if any configured key starts with 'AIza'."""
        return len(self.valid_aiza_keys) > 0

    def get_status(self) -> Dict[str, Any]:
        """Return detailed diagnostic metrics of all managed keys."""
        with self._lock:
            key_details = []
            for k in self._keys:
                masked = f"...{k[-6:]}" if len(k) >= 6 else "***"
                in_cd = self.is_in_cooldown(k)
                key_details.append({
                    "masked_key": masked,
                    "is_active": not in_cd,
                    "cooldown_remaining_sec": round(self.get_remaining_cooldown(k), 1),
                    "success_count": self._success_counts.get(k, 0),
                    "error_count": self._error_counts.get(k, 0),
                    "last_error": self._last_errors.get(k, None),
                })
            return {
                "total_keys": len(self._keys),
                "available_keys": self.available_keys_count,
                "cooldown_keys": self.cooldown_keys_count,
                "keys": key_details,
            }


# Singleton key manager instance
key_manager: GeminiKeyManager = GeminiKeyManager()
