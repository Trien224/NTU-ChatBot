"""Gemini function-calling tool definitions, context, handlers, and dispatcher."""
from app.services.agent.tools.context import ToolContext
from app.services.agent.tools.handlers import (
    doc_file_sinh_vien,
    gui_yeu_cau_giao_vu,
    tra_cuu_cau_hinh_gpa,
    tra_quy_che,
    xuat_file_word,
)
from app.services.agent.tools.registry import (
    TOOL_DECLARATIONS,
    dispatch_tool,
    get_gemini_tools,
)

__all__ = [
    "ToolContext",
    "TOOL_DECLARATIONS",
    "get_gemini_tools",
    "dispatch_tool",
    "tra_quy_che",
    "doc_file_sinh_vien",
    "xuat_file_word",
    "tra_cuu_cau_hinh_gpa",
    "gui_yeu_cau_giao_vu",
]
