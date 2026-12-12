"""Server-side execution context for AI tool calls."""
from dataclasses import dataclass
from typing import Optional

__all__ = ["ToolContext"]


@dataclass(frozen=True)
class ToolContext:
    """Server-side execution context injected into tool handlers (never controllable by LLM)."""

    student_id: Optional[str] = None
    session_id: Optional[str] = None
    is_admin: bool = False
    request_id: Optional[str] = None
