"""Official MCP (Model Context Protocol) Thin Adapter exposing NTU-EduBot's 4 Agent tools.

Supports both standard stdio transport (for Antigravity IDE / Claude Desktop / Cursor)
and local SSE HTTP transport (`--transport sse --port 8001`), delegating all business
logic directly to ``app.services.agent.tools.handlers`` with strict anti-IDOR checks.
"""
from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
import json
import logging
import re
import sys
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence

try:
    from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]
except ImportError:
    from mcp.server.mcpserver import MCPServer as FastMCP

from app.core.config import settings
from app.core.logging import get_logger, setup_logging
from app.db.mongodb import close_mongo_connection, connect_to_mongo
from app.db.repositories.chat_repo import chat_repo
from app.db.repositories.vector_repo import vector_repo
from app.services.agent.tools import ToolContext
from app.services.agent.tools import handlers as tool_handlers

__all__ = [
    "mcp",
    "is_loopback_host",
    "tra_quy_che",
    "doc_file_sinh_vien",
    "xuat_file_word",
    "tra_cuu_cau_hinh_gpa",
    "get_gpa_config_resource",
    "parse_args",
    "main",
]

logger = get_logger("ntu_edubot.mcp")

_STUDENT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{2,64}$")
_RESERVED_STUDENT_IDS = frozenset({"all", "anonymous", "admin", "guest", "system", "root"})
_MAX_TOP_K = 20
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def is_loopback_host(host: str) -> bool:
    """Return True only when host binds strictly to a local loopback address."""
    normalized = str(host or "").strip().lower()
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1].strip()
    return normalized in _LOOPBACK_HOSTS


def _configure_stderr_logging() -> None:
    """Redirect stdout log handlers to stderr so stdio MCP JSON-RPC frames remain uncorrupted."""
    setup_logging(level="DEBUG" if settings.DEBUG else "INFO")
    root_logger = logging.getLogger()
    for handler in root_logger.handlers:
        if isinstance(handler, logging.StreamHandler) and not isinstance(
            handler, logging.FileHandler
        ):
            if getattr(handler, "stream", None) is sys.stdout:
                handler.setStream(sys.stderr)


def _clamp_top_k(top_k: int) -> int:
    """Normalize top_k safely into [1, _MAX_TOP_K] defaulting to 5."""
    if isinstance(top_k, bool) or not isinstance(top_k, int):
        return 5
    return max(1, min(_MAX_TOP_K, top_k))


def _validate_student_id(student_id: Any, *, action: str) -> Optional[str]:
    """Validate and sanitize student_id to enforce strict multi-tenant anti-IDOR checks."""
    clean_sid = student_id.strip() if isinstance(student_id, str) else ""
    if (
        not clean_sid
        or clean_sid.lower() in _RESERVED_STUDENT_IDS
        or not _STUDENT_ID_RE.fullmatch(clean_sid)
    ):
        logger.warning(
            "MCP anti-IDOR rejected invalid student_id for action '%s'",
            action,
            extra={
                "stage": "authz",
                "event": "authz_mcp_invalid_student_id",
                "status": "error",
                "meta": {"action": action, "is_admin": False},
            },
        )
        return None
    return clean_sid


def _format_session_markdown(session: Any, messages: Sequence[Any]) -> str:
    """Render chronological session Q&A turns into Markdown for xuat_file_word."""
    session_title = str(getattr(session, "title", None) or "Tư vấn Quy chế Học vụ NTU").strip()
    created_at = getattr(session, "created_at", None)
    created_str = created_at.strftime("%d/%m/%Y %H:%M") if created_at else "N/A"
    lines: List[str] = [
        f"## Thông tin phiên tư vấn",
        f"- **Chủ đề:** {session_title}",
        f"- **Mã phiên:** {getattr(session, 'session_id', '')}",
        f"- **Thời điểm tạo:** {created_str}",
        "",
        "## Nội dung trao đổi",
    ]
    if not messages:
        lines.append("- *(Phiên hội thoại chưa có tin nhắn nào được ghi nhận.)*")
        return "\n".join(lines)

    turn = 1
    for msg in messages:
        role = str(getattr(msg, "role", "user")).strip().lower()
        content = str(getattr(msg, "content", "") or "").strip()
        if role == "user":
            lines.append(f"### Câu hỏi #{turn}")
            lines.append(content or "(Trống)")
            lines.append("")
        else:
            lines.append("**Trả lời từ NTU EduBot:**")
            lines.append(content or "(Không có nội dung)")
            lines.append("")
            turn += 1
    return "\n".join(lines)


@asynccontextmanager
async def _mcp_lifespan(_: FastMCP) -> AsyncIterator[Dict[str, Any]]:
    """Manage standalone MongoDB and Vector store connections for MCP server lifetime."""
    await connect_to_mongo()
    try:
        await vector_repo.ensure_ready()
    except Exception as exc:
        logger.warning("MCP Vector store init warning (fail-open): %s", type(exc).__name__)

    try:
        yield {}
    finally:
        try:
            await vector_repo.close()
        except Exception as exc:
            logger.warning("MCP Vector store close warning: %s", type(exc).__name__)
        await close_mongo_connection()


mcp: FastMCP = FastMCP(
    "ntu-edubot-mcp",
    instructions=(
        "Máy chủ MCP chính thức của NTU EduBot (Trường Đại học Nguyễn Trãi). "
        "Cung cấp 4 công cụ tra cứu quy chế đào tạo, đọc tài liệu cá nhân của sinh viên, "
        "xuất báo cáo Word (.docx) và tra cứu cấu hình GPA chuẩn NTU."
    ),
    lifespan=_mcp_lifespan,
)


@mcp.tool()
async def tra_quy_che(query: str, top_k: int = 5) -> Dict[str, Any]:
    """Tra cứu quy chế đào tạo đại học, học bổng, cảnh báo học vụ, đồ án (ĐATN) và thư viện số (DLib) NTU.

    Args:
        query: Từ khóa hoặc câu hỏi học vụ cụ thể cần tra cứu trong kho quy chế chính thức.
        top_k: Số lượng đoạn trích dẫn tối đa cần trả về (từ 1 đến 20, mặc định 5).
    """
    safe_top_k = _clamp_top_k(top_k)
    res = await tool_handlers.tra_quy_che(
        query=query,
        category="all",
        ctx=ToolContext(is_admin=False),
    )
    if res.get("ok") and isinstance(res.get("data"), dict):
        items = res["data"].get("results")
        if isinstance(items, list):
            trimmed = items[:safe_top_k]
            res["data"]["results"] = trimmed
            res["data"]["total"] = len(trimmed)
    return res


@mcp.tool()
async def doc_file_sinh_vien(
    student_id: str,
    query: str,
    top_k: int = 5,
) -> Dict[str, Any]:
    """Đọc và tìm kiếm nội dung tài liệu, bảng điểm hoặc báo cáo cá nhân do đúng sinh viên đã tải lên.

    Args:
        student_id: Mã số sinh viên (MSSV) bắt buộc để cô lập dữ liệu cá nhân và chống truy cập chéo IDOR.
        query: Từ khóa hoặc nội dung cần tìm trong tài liệu cá nhân của sinh viên.
        top_k: Số lượng đoạn văn bản tối đa cần trả về (từ 1 đến 20, mặc định 5).
    """
    clean_sid = _validate_student_id(student_id, action="doc_file_sinh_vien")
    if not clean_sid:
        return {
            "ok": False,
            "data": None,
            "error": "Mã sinh viên (student_id) không hợp lệ hoặc bị trống",
        }

    safe_top_k = _clamp_top_k(top_k)
    res = await tool_handlers.doc_file_sinh_vien(
        query=query,
        doc_id=None,
        ctx=ToolContext(student_id=clean_sid, is_admin=False),
    )
    if res.get("ok") and isinstance(res.get("data"), dict):
        chunks = res["data"].get("chunks")
        if isinstance(chunks, list):
            trimmed = chunks[:safe_top_k]
            res["data"]["chunks"] = trimmed
            res["data"]["total"] = len(trimmed)
    return res


@mcp.tool()
async def xuat_file_word(session_id: str, student_id: str) -> Dict[str, Any]:
    """Xuất nội dung lịch sử phiên tư vấn học vụ thuộc quyền sở hữu của sinh viên ra tệp Microsoft Word (.docx).

    Args:
        session_id: Mã định danh phiên trò chuyện cần xuất báo cáo Word.
        student_id: Mã số sinh viên (MSSV) sở hữu phiên trò chuyện để xác minh quyền truy cập.
    """
    clean_sid = _validate_student_id(student_id, action="xuat_file_word")
    if not clean_sid:
        return {
            "ok": False,
            "data": None,
            "error": "Mã sinh viên (student_id) không hợp lệ hoặc bị trống",
        }

    clean_session_id = session_id.strip() if isinstance(session_id, str) else ""
    if not clean_session_id:
        return {
            "ok": False,
            "data": None,
            "error": "Mã phiên trò chuyện (session_id) không được để trống",
        }

    try:
        session = await chat_repo.get_session(clean_session_id)
        if not session:
            return {
                "ok": False,
                "data": None,
                "error": f"Không tìm thấy phiên trò chuyện '{clean_session_id}'",
            }

        owner_sid = (session.student_id or "").strip()
        if not owner_sid or owner_sid != clean_sid:
            logger.warning(
                "MCP anti-IDOR denied xuat_file_word for session_id=%s",
                clean_session_id,
                extra={
                    "stage": "authz",
                    "event": "authz_mcp_session_idor_denied",
                    "status": "error",
                    "meta": {"session_id": clean_session_id, "is_admin": False},
                },
            )
            return {
                "ok": False,
                "data": None,
                "error": "Bạn không có quyền xuất báo cáo Word cho phiên của sinh viên khác",
            }

        messages = await chat_repo.get_history(session_id=clean_session_id, limit=200)
        doc_title = (session.title or "").strip() or f"Biên bản tư vấn {clean_session_id[:12]}"
        markdown_body = _format_session_markdown(session, messages)
        return await tool_handlers.xuat_file_word(
            title=doc_title,
            content_markdown=markdown_body,
            ctx=ToolContext(
                student_id=clean_sid,
                session_id=clean_session_id,
                is_admin=False,
            ),
        )
    except Exception as exc:
        return {"ok": False, "data": None, "error": str(exc)}


@mcp.tool()
async def tra_cuu_cau_hinh_gpa() -> Dict[str, Any]:
    """Tra cứu bảng quy đổi thang điểm GPA (hệ 10 sang hệ 4), trọng số học phần và ngưỡng xét học bổng NTU."""
    return await tool_handlers.tra_cuu_cau_hinh_gpa(ctx=ToolContext(is_admin=False))


@mcp.resource(
    "ntu://gpa/config",
    name="ntu_gpa_config",
    description="Cấu hình thang điểm GPA và ngưỡng xét học bổng Khuyến khích học tập NTU (chỉ đọc).",
    mime_type="application/json",
)
async def get_gpa_config_resource() -> str:
    """Return read-only NTU GPA configuration serialized as UTF-8 JSON."""
    payload = await tool_handlers.tra_cuu_cau_hinh_gpa(ctx=ToolContext(is_admin=False))
    return json.dumps(payload, ensure_ascii=False, indent=2)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """Parse CLI arguments selecting stdio or SSE MCP transport."""
    parser = argparse.ArgumentParser(
        prog="app.mcp_server",
        description="NTU-EduBot FastMCP Server (stdio mặc định hoặc HTTP SSE cục bộ).",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "sse"),
        default="stdio",
        help="Giao thức truyền tải MCP ('stdio' cho IDE/Desktop hoặc 'sse' cho HTTP cục bộ).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Địa chỉ bind khi chạy --transport sse (mặc định: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8001,
        help="Cổng HTTP khi chạy --transport sse (mặc định: 8001).",
    )
    parser.add_argument(
        "--allow-external",
        action="store_true",
        default=False,
        help="Cho phép bind --transport sse ra ngoài loopback (KHÔNG khuyến nghị vì tool chưa gắn token xác thực).",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> None:
    """Entrypoint running NTU-EduBot MCP server in stdio or SSE transport mode."""
    args = parse_args(argv)
    _configure_stderr_logging()

    if args.transport == "sse":
        if not is_loopback_host(args.host):
            warning_msg = (
                f"[CẢNH BÁO BẢO MẬT MCP SSE] Địa chỉ bind '{args.host}' không phải loopback "
                "(127.0.0.1 / localhost / ::1). Các công cụ 'doc_file_sinh_vien' và 'xuat_file_word' "
                "hiện CHƯA gắn token xác thực HTTP."
            )
            if not getattr(args, "allow_external", False):
                logger.error(
                    "%s Đã chặn khởi chạy do thiếu cờ --allow-external.",
                    warning_msg,
                    extra={
                        "stage": "authz",
                        "event": "mcp_sse_external_bind_blocked",
                        "status": "error",
                        "meta": {"host": args.host, "port": args.port},
                    },
                )
                print(
                    f"{warning_msg}\n"
                    "[!] Bị chặn: Hãy giữ --host 127.0.0.1 (mặc định) hoặc truyền tường minh --allow-external nếu tự chịu rủi ro.",
                    file=sys.stderr,
                )
                raise SystemExit(2)

            logger.warning(
                "%s Đang khởi chạy ngoài loopback do có cờ --allow-external.",
                warning_msg,
                extra={
                    "stage": "authz",
                    "event": "mcp_sse_external_bind_allowed",
                    "status": "warning",
                    "meta": {"host": args.host, "port": args.port},
                },
            )
            print(warning_msg, file=sys.stderr)

        if (
            hasattr(mcp, "settings")
            and hasattr(mcp.settings, "host")
            and hasattr(mcp.settings, "port")
        ):
            mcp.settings.host = args.host
            mcp.settings.port = args.port
            mcp.run(transport="sse")
        else:
            mcp.run(transport="sse", host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
