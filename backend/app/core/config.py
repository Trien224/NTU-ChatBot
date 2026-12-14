"""Configuration settings module loaded from environment variables and .env file.

Uses Pydantic BaseSettings to parse, validate, and provide application configurations
including MongoDB, Gemini API keys, and file storage directories.
"""
import json
import logging
from pathlib import Path
from typing import Any, List, Literal, Union
from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

# Base backend directory
BACKEND_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    """Application configuration loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=(str(BACKEND_DIR / ".env"), ".env", "backend/.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application settings
    APP_NAME: str = Field(default="NTU EduBot API", description="Application display name")
    DEBUG: bool = Field(default=False, description="Enable debug mode and verbose logging")
    TRUST_PROXY_HEADERS: bool = Field(
        default=False,
        description="Trust X-Forwarded-For and X-Real-IP headers from reverse proxy when resolving client IP",
    )
    CORS_ALLOWED_ORIGINS: Union[List[str], str] = Field(
        default_factory=lambda: ["http://localhost:8000", "http://127.0.0.1:8000"],
        description="Explicit allowed CORS origins (CSV or JSON list; '*' excluded when credentials enabled)",
    )

    # MongoDB Atlas Configuration
    MONGODB_URI: str = Field(
        default="mongodb://localhost:27017",
        validation_alias=AliasChoices("MONGODB_URI", "MONGO_URI"),
        description="MongoDB connection URI (MongoDB Atlas or local)",
    )
    DB_NAME: str = Field(
        default="ntu_edubot_db",
        validation_alias=AliasChoices("DB_NAME", "MONGO_DB_NAME"),
        description="Name of the application database",
    )
    VECTOR_COLLECTION: str = Field(
        default="document_chunks",
        description="Collection name for official document vector embeddings",
    )
    STUDENT_VECTOR_COLLECTION: str = Field(
        default="student_chunks",
        description="Collection name for student personal documents vector embeddings",
    )
    CHAT_COLLECTION: str = Field(
        default="chat_histories",
        description="Collection name for session chat histories",
    )
    VECTOR_INDEX_NAME: str = Field(
        default="vector_index",
        description="Atlas Vector Search index name",
    )

    # Vector Search Backend & Qdrant Configuration (Dual-write: MongoDB Source of Truth)
    VECTOR_BACKEND: Literal["mongodb", "qdrant"] = Field(
        default="mongodb",
        description="Active vector search backend ('mongodb' or 'qdrant')",
    )
    QDRANT_URL: str = Field(
        default="http://localhost:6333",
        description="Qdrant server HTTP/HTTPS URL (local Docker or Qdrant Cloud)",
    )
    QDRANT_API_KEY: str = Field(
        default="",
        description="Optional Qdrant API key for authenticated/Cloud instances",
    )
    QDRANT_TIMEOUT_SECONDS: float = Field(
        default=3.0,
        gt=0.0,
        le=60.0,
        description="Timeout in seconds for Qdrant client network calls",
    )
    QDRANT_RETRY_BACKOFF_SECONDS: int = Field(
        default=15,
        ge=1,
        le=600,
        description="Cooldown seconds before retrying Qdrant after a transient failure",
    )
    QDRANT_COLLECTION_PREFIX: str = Field(
        default="",
        description="Optional prefix prepended to Qdrant collection names",
    )
    QDRANT_PREFER_GRPC: bool = Field(
        default=False,
        description="Use gRPC instead of HTTP when communicating with Qdrant",
    )
    QDRANT_FAIL_OPEN: bool = Field(
        default=True,
        description="Gracefully fall back to MongoDB when Qdrant is unavailable",
    )

    # Gemini AI Configuration (List of API keys for round-robin rotation and failover)
    GEMINI_API_KEYS: Union[List[str], str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("GEMINI_API_KEYS", "GEMINI_API_KEY"),
        description="List of Gemini API keys for round-robin rotation and failover",
    )

    # Storage and Upload Directories
    UPLOAD_DIR: Path = Field(
        default_factory=lambda: (BACKEND_DIR / "data_temp").resolve(),
        description="Directory for temporary uploaded file buffer during processing",
    )
    DATA_STORAGE_DIR: Path = Field(
        default_factory=lambda: (BACKEND_DIR.parent / "data_storage").resolve(),
        description="Master persistent storage for document files and preview assets",
    )

    # Admin Authentication Configuration
    ADMIN_PIN: str = Field(
        default="",
        description="Admin PIN/password configured in environment for /admin portal access",
    )
    ADMIN_TOKEN_SECRET: str = Field(
        default="",
        description="HMAC secret key used to sign Admin session tokens",
    )
    ADMIN_TOKEN_EXPIRE_HOURS: int = Field(
        default=12,
        ge=1,
        le=720,
        description="Expiration duration of Admin tokens in hours",
    )

    # Student Authentication Configuration
    STUDENT_DEFAULT_PIN: str = Field(
        default="123456",
        description="Default PIN used to auto-provision demo student accounts on first login",
    )
    STUDENT_TOKEN_SECRET: str = Field(
        default="",
        description="Dedicated HMAC secret key used to sign Student tokens (falls back to ADMIN_TOKEN_SECRET when empty)",
    )
    STUDENT_TOKEN_EXPIRE_HOURS: int = Field(
        default=24,
        ge=1,
        le=720,
        description="Expiration duration of Student HMAC tokens in hours",
    )

    # AI Models Configuration
    EMBEDDING_MODEL: str = Field(
        default="gemini-embedding-001",
        description="Gemini text embedding model name",
    )
    EMBEDDING_DIMENSION: int = Field(
        default=768,
        description="Target embedding vector dimensionality",
    )
    LLM_MODEL: str = Field(
        default="gemini-2.5-flash",
        description="Gemini generative model name",
    )
    LLM_FAST_MODEL: str = Field(
        default="gemini-2.5-flash-lite",
        description="Fast Gemini model for greetings, out-of-scope, and single-intent regulation lookup",
    )
    LLM_STRONG_MODEL: str = Field(
        default="gemini-2.5-flash",
        description="Strong Gemini model for 3-pillar student audits, comparisons, GPA math, and Word export",
    )
    ENABLE_PROMPT_CACHING: bool = Field(
        default=True,
        description="Enable Gemini Context Caching for static system prompt and regulation prefixes",
    )
    PROMPT_CACHE_TTL_SECONDS: int = Field(
        default=1800,
        ge=60,
        le=86400,
        description="Lifetime in seconds for Gemini explicit prompt cache entries",
    )
    PROMPT_CACHE_MIN_CHARS: int = Field(
        default=4000,
        ge=0,
        description="Minimum character length required before creating a Gemini prompt cache",
    )

    # OpenTelemetry & Observability Configuration
    OTEL_ENABLED: bool = Field(
        default=True,
        description="Enable OpenTelemetry tracing with LocalJsonlSpanProcessor and optional OTLP export",
    )
    OTEL_TRACE_FILE: str = Field(
        default="logs/otel_traces.jsonl",
        description="Path to local rotating JSONL OpenTelemetry trace file",
    )
    OTEL_EXPORTER_OTLP_ENDPOINT: str = Field(
        default="",
        description="Optional generic OTLP/HTTP traces endpoint URL",
    )
    LANGFUSE_HOST: str = Field(
        default="https://cloud.langfuse.com",
        description="Optional Langfuse host URL for OTLP trace export",
    )
    LANGFUSE_PUBLIC_KEY: str = Field(
        default="",
        description="Optional Langfuse public key for OTLP Basic Auth",
    )
    LANGFUSE_SECRET_KEY: str = Field(
        default="",
        description="Optional Langfuse secret key for OTLP Basic Auth",
    )

    # Guardrails (Defense-in-Depth) Configuration
    GUARDRAIL_ML_ENABLED: bool = Field(
        default=True,
        description="Enable Tier-2 pure-Python ML prompt-injection classifier",
    )
    GUARDRAIL_ML_BLOCK_THRESHOLD: float = Field(
        default=0.72,
        ge=0.0,
        le=1.0,
        description="ML score threshold at or above which input is immediately blocked",
    )
    GUARDRAIL_ML_SUSPICIOUS_THRESHOLD: float = Field(
        default=0.45,
        ge=0.0,
        le=1.0,
        description="Lower bound of grey-zone score forwarded to optional Tier-3 LLM Judge",
    )
    GUARDRAIL_LLM_JUDGE_ENABLED: bool = Field(
        default=False,
        description="Enable optional Tier-3 Gemini LLM Judge for grey-zone inputs (fail-open)",
    )

    @field_validator("VECTOR_BACKEND", mode="before")
    @classmethod
    def normalize_vector_backend(cls, v: Any) -> str:
        """Normalize VECTOR_BACKEND strings before Literal validation."""
        if isinstance(v, str):
            clean = v.strip().lower()
            return clean or "mongodb"
        return v

    @field_validator("LLM_MODEL", mode="after")
    @classmethod
    def normalize_llm_model(cls, v: str) -> str:
        """Normalize empty or non-existent legacy model names to gemini-2.5-flash."""
        clean = (v or "").strip()
        if not clean or clean == "gemini-3.8-flash":
            return "gemini-2.5-flash"
        return clean

    @field_validator("LLM_FAST_MODEL", "LLM_STRONG_MODEL", mode="after")
    @classmethod
    def normalize_routing_models(cls, v: str, info: Any) -> str:
        """Ensure routing model names fall back cleanly when empty."""
        clean = (v or "").strip()
        if clean:
            return clean
        if getattr(info, "field_name", "") == "LLM_FAST_MODEL":
            return "gemini-2.5-flash-lite"
        return "gemini-2.5-flash"

    @field_validator("CORS_ALLOWED_ORIGINS", mode="after")
    @classmethod
    def ensure_cors_origins_list(cls, v: Any) -> List[str]:
        """Parse comma-separated or JSON CORS origins and drop unsafe wildcard '*'."""
        default_origins = ["http://localhost:8000", "http://127.0.0.1:8000"]
        raw_items: List[str] = []
        if isinstance(v, str):
            clean = v.strip()
            if clean.startswith("[") and clean.endswith("]"):
                try:
                    loaded = json.loads(clean)
                    if isinstance(loaded, list):
                        raw_items = [str(item).strip() for item in loaded]
                except Exception:
                    raw_items = [item.strip() for item in clean.split(",")]
            elif clean:
                raw_items = [item.strip() for item in clean.split(",")]
        elif isinstance(v, (list, tuple, set)):
            raw_items = [str(item).strip() for item in v]

        cleaned: List[str] = []
        for origin in raw_items:
            normalized = origin.rstrip("/")
            if not normalized or normalized == "*":
                continue
            if normalized not in cleaned:
                cleaned.append(normalized)
        return cleaned or default_origins

    @field_validator("GEMINI_API_KEYS", mode="after")
    @classmethod
    def ensure_gemini_keys_list(cls, v: Any) -> List[str]:
        """Convert string input (comma-separated or JSON array) into a clean list of keys."""
        def _clean(raw_item: Any) -> str:
            return str(raw_item).strip(" \t\r\n'\"")

        if isinstance(v, str):
            clean = v.strip()
            if not clean:
                return []
            if clean.startswith("[") and clean.endswith("]"):
                try:
                    loaded = json.loads(clean)
                    if isinstance(loaded, list):
                        return [_clean(k) for k in loaded if _clean(k)]
                except Exception:
                    pass
            return [_clean(k) for k in clean.split(",") if _clean(k)]
        elif isinstance(v, (list, tuple, set)):
            return [_clean(k) for k in v if _clean(k)]
        return []

    @field_validator("UPLOAD_DIR", "DATA_STORAGE_DIR", mode="after")
    @classmethod
    def ensure_directory_exists(cls, v: Any) -> Path:
        """Ensure storage directory is converted to Path and exists on disk."""
        p = Path(v).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    # Backward compatibility properties
    @property
    def MONGO_URI(self) -> str:
        """Alias for MONGODB_URI."""
        return self.MONGODB_URI

    @property
    def MONGO_DB_NAME(self) -> str:
        """Alias for DB_NAME."""
        return self.DB_NAME

    @property
    def gemini_keys_list(self) -> List[str]:
        """Alias for GEMINI_API_KEYS as list."""
        return self.GEMINI_API_KEYS if isinstance(self.GEMINI_API_KEYS, list) else []


# Singleton settings instance
settings: Settings = Settings()
