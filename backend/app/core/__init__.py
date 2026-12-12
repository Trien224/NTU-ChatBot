"""Core application components: configuration, security, and key management."""
from app.core.config import Settings, settings
from app.core.key_manager import GeminiKeyManager, key_manager
from app.core.security import (
    ALLOWED_FILE_EXTENSIONS,
    MAX_FILE_SIZE_BYTES,
    is_allowed_file_extension,
    sanitize_filename,
    setup_cors,
    validate_chat_query,
    validate_file_size,
    validate_session_id,
    validate_student_id,
    validate_upload_file,
)

__all__ = [
    "Settings",
    "settings",
    "GeminiKeyManager",
    "key_manager",
    "setup_cors",
    "ALLOWED_FILE_EXTENSIONS",
    "MAX_FILE_SIZE_BYTES",
    "is_allowed_file_extension",
    "sanitize_filename",
    "validate_file_size",
    "validate_upload_file",
    "validate_session_id",
    "validate_student_id",
    "validate_chat_query",
]
