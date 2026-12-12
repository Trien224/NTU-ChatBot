"""Tests for NTU-EduBot FastMCP server tools, anti-IDOR enforcement, resource, and CLI."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any, Dict, List
from unittest.mock import AsyncMock

from docx import Document
import pymongo
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import mcp_server  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services.agent.tools import handlers as tool_handlers  # noqa: E402
from app.services.rag.embedding import generate_pseudo_embedding  # noqa: E402


def _extract_input_schema(tool_obj: Any) -> Dict[str, Any]:
    """Read Tool JSON schema across MCP v1 (inputSchema) and v2 (input_schema)."""
    schema = getattr(tool_obj, "input_schema", None) or getattr(tool_obj, "inputSchema", None)
    assert isinstance(schema, dict), f"Expected dict JSON schema, got {type(schema)}"
    return schema


def _parse_call_tool_json(result: Any) -> Dict[str, Any]:
    """Extract and parse JSON payload returned by FastMCP/MCPServer call_tool."""
    is_err = bool(getattr(result, "is_error", getattr(result, "isError", False)))
    assert is_err is False, f"Unexpected MCP tool error: {result}"

    if isinstance(result, tuple):
        content_blocks = result[0]
    else:
        content_blocks = getattr(result, "content", result)

    assert isinstance(content_blocks, list) and len(content_blocks) >= 1
    first_block = content_blocks[0]
    raw_text = getattr(first_block, "text", None)
    assert isinstance(raw_text, str) and raw_text.strip()
    return json.loads(raw_text)


# ==============================================================================
# 1. MCP Tool Discovery & JSON Schema Validation
# ==============================================================================


async def test_mcp_list_tools_exposes_exact_four_tools_with_valid_schemas() -> None:
    """mcp.list_tools() exposes exact 4 Agent tools with Vietnamese descriptions and schemas."""
    tools = await mcp_server.mcp.list_tools()
    by_name = {t.name: t for t in tools}

    expected_names = {
        "tra_quy_che",
        "doc_file_sinh_vien",
        "xuat_file_word",
        "tra_cuu_cau_hinh_gpa",
    }
    assert set(by_name.keys()) == expected_names

    # Verify descriptions & parameter schemas cleanly
    for name, tool in by_name.items():
        desc = (getattr(tool, "description", "") or "").strip()
        assert desc, f"Tool '{name}' missing description"
        schema = _extract_input_schema(tool)
        assert schema.get("type") == "object"

    assert set(_extract_input_schema(by_name["tra_quy_che"]).get("required", [])) == {"query"}
    assert set(_extract_input_schema(by_name["doc_file_sinh_vien"]).get("required", [])) == {
        "student_id",
        "query",
    }
    assert set(_extract_input_schema(by_name["xuat_file_word"]).get("required", [])) == {
        "session_id",
        "student_id",
    }
    assert _extract_input_schema(by_name["tra_cuu_cau_hinh_gpa"]).get("required", []) == []


# ==============================================================================
# 2. Handler Delegation & Functional Tests on Isolated Test DB
# ==============================================================================


async def test_mcp_tools_delegate_to_handlers_on_isolated_test_db(
    isolated_test_env: Dict[str, Path],
    test_db: pymongo.database.Database,
    test_storage_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Calling all 4 MCP tools delegates to handlers.py and enforces student isolation."""
    _ = isolated_test_env

    # 1. tra_quy_che delegates to tool_handlers.tra_quy_che with is_admin=False & top_k trim
    spy_results = [
        {"chunk_id": f"c_{i}", "title": f"Điều {i}", "content": f"Nội dung {i}", "score": 0.9 - i * 0.05}
        for i in range(5)
    ]
    tra_spy = AsyncMock(
        return_value={
            "ok": True,
            "data": {"query": "học bổng", "category": "all", "total": 5, "results": spy_results},
            "error": None,
        }
    )
    monkeypatch.setattr(tool_handlers, "tra_quy_che", tra_spy)

    res_rules = _parse_call_tool_json(
        await mcp_server.mcp.call_tool("tra_quy_che", {"query": "học bổng Giỏi", "top_k": 2})
    )
    assert res_rules["ok"] is True
    assert res_rules["data"]["total"] == 2
    assert len(res_rules["data"]["results"]) == 2
    tra_spy.assert_awaited_once()
    assert tra_spy.call_args.kwargs["ctx"].is_admin is False

    # 2. doc_file_sinh_vien isolates SV_MCP_A vs SV_MCP_B on ntu_edubot_test_db
    stu_coll = test_db[settings.STUDENT_VECTOR_COLLECTION]
    stu_coll.delete_many({"metadata.doc_id": {"$in": ["mcp_doc_a", "mcp_doc_b"]}})
    try:
        stu_coll.insert_many(
            [
                {
                    "chunk_id": "mcp_doc_a_c0",
                    "text": "Bảng điểm cá nhân của SV_MCP_A đạt GPA 3.65 học kỳ 1.",
                    "embedding": generate_pseudo_embedding("Bảng điểm GPA 3.65"),
                    "metadata": {
                        "doc_id": "mcp_doc_a",
                        "student_id": "SV_MCP_A",
                        "scope": "student",
                        "filename": "bang_diem_a.pdf",
                        "title": "Bảng điểm A",
                        "chunk_index": 0,
                        "created_at": datetime.now(timezone.utc),
                    },
                },
                {
                    "chunk_id": "mcp_doc_b_c0",
                    "text": "BÍ MẬT CỦA SV_MCP_B KHÔNG ĐƯỢC LỘ GPA 2.10.",
                    "embedding": generate_pseudo_embedding("Bí mật GPA 2.10"),
                    "metadata": {
                        "doc_id": "mcp_doc_b",
                        "student_id": "SV_MCP_B",
                        "scope": "student",
                        "filename": "bang_diem_b.pdf",
                        "title": "Bảng điểm B",
                        "chunk_index": 0,
                        "created_at": datetime.now(timezone.utc),
                    },
                },
            ]
        )

        # Ensure offline deterministic embedding without external API calls
        monkeypatch.setattr(
            tool_handlers.embedding_service,
            "get_embedding",
            AsyncMock(return_value=generate_pseudo_embedding("GPA học kỳ")),
        )

        res_doc_a = _parse_call_tool_json(
            await mcp_server.mcp.call_tool(
                "doc_file_sinh_vien",
                {"student_id": "SV_MCP_A", "query": "GPA học kỳ", "top_k": 3},
            )
        )
        assert res_doc_a["ok"] is True
        assert res_doc_a["data"]["total"] >= 1
        contents = "\n".join(c["content"] for c in res_doc_a["data"]["chunks"])
        assert "SV_MCP_A" in contents
        assert "SV_MCP_B" not in contents
    finally:
        stu_coll.delete_many({"metadata.doc_id": {"$in": ["mcp_doc_a", "mcp_doc_b"]}})

    # 3. xuat_file_word delegates to tool_handlers.xuat_file_word and generates .docx on test_storage_dir
    sess_id = "mcp_sess_a_001"
    test_db["chat_sessions"].delete_many({"session_id": sess_id})
    test_db[settings.CHAT_COLLECTION].delete_many({"session_id": sess_id})
    try:
        now = datetime.now(timezone.utc)
        test_db["chat_sessions"].insert_one(
            {
                "session_id": sess_id,
                "title": "Tra cứu học bổng MCP",
                "student_id": "SV_MCP_A",
                "is_pinned": False,
                "created_at": now,
                "updated_at": now,
                "message_count": 2,
                "is_deleted": False,
                "deleted_at": None,
            }
        )
        test_db[settings.CHAT_COLLECTION].insert_many(
            [
                {
                    "session_id": sess_id,
                    "student_id": "SV_MCP_A",
                    "role": "user",
                    "content": "GPA 3.65 đạt học bổng nào?",
                    "sources": [],
                    "timestamp": now,
                },
                {
                    "session_id": sess_id,
                    "student_id": "SV_MCP_A",
                    "role": "assistant",
                    "content": "Bạn đủ điều kiện mức **Xuất sắc** theo Điều 12.",
                    "sources": [],
                    "timestamp": now,
                },
            ]
        )

        res_word = _parse_call_tool_json(
            await mcp_server.mcp.call_tool(
                "xuat_file_word",
                {"session_id": sess_id, "student_id": "SV_MCP_A"},
            )
        )
        assert res_word["ok"] is True
        saved_path = Path(res_word["data"]["file_path"])
        assert saved_path.parent.resolve() == test_storage_dir.resolve()
        assert saved_path.is_file()
        doc = Document(str(saved_path))
        full_doc_text = "\n".join(p.text for p in doc.paragraphs)
        assert "Tra cứu học bổng MCP" in full_doc_text
        assert "GPA 3.65" in full_doc_text
    finally:
        test_db["chat_sessions"].delete_many({"session_id": sess_id})
        test_db[settings.CHAT_COLLECTION].delete_many({"session_id": sess_id})

    # 4. tra_cuu_cau_hinh_gpa reads seeded ntu_gpa_config
    res_gpa = _parse_call_tool_json(
        await mcp_server.mcp.call_tool("tra_cuu_cau_hinh_gpa", {})
    )
    assert res_gpa["ok"] is True
    assert res_gpa["data"]["config_id"] == "ntu_gpa_config"
    assert res_gpa["data"]["process_weight"] == 40
    assert res_gpa["data"]["final_weight"] == 60
    assert len(res_gpa["data"]["grade_scale"]) >= 5


# ==============================================================================
# 3. Anti-IDOR Checks
# ==============================================================================


@pytest.mark.parametrize(
    "bad_student_id",
    ["", "   ", "admin", "all", "anonymous", "../etc/passwd", "bad$sid"],
)
async def test_mcp_doc_file_sinh_vien_rejects_invalid_student_id(
    bad_student_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid or empty student_id is rejected before reaching handlers/DB."""
    forbidden_handler = AsyncMock(side_effect=AssertionError("Handler must not be called"))
    monkeypatch.setattr(tool_handlers, "doc_file_sinh_vien", forbidden_handler)

    res = _parse_call_tool_json(
        await mcp_server.mcp.call_tool(
            "doc_file_sinh_vien",
            {"student_id": bad_student_id, "query": "bảng điểm"},
        )
    )
    assert res["ok"] is False
    assert res["data"] is None
    assert res["error"]
    forbidden_handler.assert_not_awaited()


async def test_mcp_xuat_file_word_blocks_cross_student_idor(
    test_db: pymongo.database.Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Student B cannot export Word report for a session owned by Student A."""
    sess_id = "mcp_sess_idor_owner_a"
    test_db["chat_sessions"].delete_many({"session_id": sess_id})
    now = datetime.now(timezone.utc)
    try:
        test_db["chat_sessions"].insert_one(
            {
                "session_id": sess_id,
                "title": "Hồ sơ riêng của SV A",
                "student_id": "SV_OWNER_A",
                "is_pinned": False,
                "created_at": now,
                "updated_at": now,
                "message_count": 0,
                "is_deleted": False,
                "deleted_at": None,
            }
        )
        word_spy = AsyncMock(side_effect=AssertionError("xuat_file_word handler must not run on IDOR"))
        monkeypatch.setattr(tool_handlers, "xuat_file_word", word_spy)

        res = _parse_call_tool_json(
            await mcp_server.mcp.call_tool(
                "xuat_file_word",
                {"session_id": sess_id, "student_id": "SV_ATTACKER_B"},
            )
        )
        assert res["ok"] is False
        assert "quyền" in res["error"].lower()
        word_spy.assert_not_awaited()
    finally:
        test_db["chat_sessions"].delete_many({"session_id": sess_id})


# ==============================================================================
# 4. MCP Resource (ntu://gpa/config), CLI & Lifespan
# ==============================================================================


async def test_mcp_resource_ntu_gpa_config_readable(
    isolated_test_env: Dict[str, Path],
) -> None:
    """MCP resource ntu://gpa/config is discoverable and returns valid NTU GPA JSON."""
    _ = isolated_test_env
    resources = await mcp_server.mcp.list_resources()
    uris = {str(r.uri) for r in resources}
    assert "ntu://gpa/config" in uris

    read_items = list(await mcp_server.mcp.read_resource("ntu://gpa/config"))
    assert len(read_items) >= 1
    first = read_items[0]
    raw_content = getattr(first, "content", first)
    payload = json.loads(str(raw_content))
    assert payload["ok"] is True
    assert payload["data"]["process_weight"] == 40
    assert payload["data"]["final_weight"] == 60
    assert len(payload["data"]["grade_scale"]) >= 5


def test_mcp_cli_parse_args_and_lifespan(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify default stdio CLI args, sse --port 8001 args, and lifespan mongo cleanup."""
    default_args = mcp_server.parse_args([])
    assert default_args.transport == "stdio"
    assert default_args.port == 8001

    sse_args = mcp_server.parse_args(["--transport", "sse", "--port", "8001", "--host", "0.0.0.0", "--allow-external"])
    assert sse_args.transport == "sse"
    assert sse_args.port == 8001
    assert sse_args.host == "0.0.0.0"
    assert sse_args.allow_external is True

    default_sse_args = mcp_server.parse_args(["--transport", "sse"])
    assert default_sse_args.host == "127.0.0.1"
    assert default_sse_args.allow_external is False

    assert mcp_server.is_loopback_host("127.0.0.1") is True
    assert mcp_server.is_loopback_host("localhost") is True
    assert mcp_server.is_loopback_host("::1") is True
    assert mcp_server.is_loopback_host("[::1]") is True
    assert mcp_server.is_loopback_host("0.0.0.0") is False

    connect_mock = AsyncMock()
    close_mock = AsyncMock()
    ensure_mock = AsyncMock()
    vec_close_mock = AsyncMock()
    monkeypatch.setattr(mcp_server, "connect_to_mongo", connect_mock)
    monkeypatch.setattr(mcp_server, "close_mongo_connection", close_mock)
    monkeypatch.setattr(mcp_server.vector_repo, "ensure_ready", ensure_mock)
    monkeypatch.setattr(mcp_server.vector_repo, "close", vec_close_mock)

    import asyncio

    async def _run_lifespan() -> None:
        async with mcp_server._mcp_lifespan(mcp_server.mcp):
            connect_mock.assert_awaited_once()
            ensure_mock.assert_awaited_once()
        vec_close_mock.assert_awaited_once()
        close_mock.assert_awaited_once()

    asyncio.run(_run_lifespan())


def test_mcp_sse_blocks_external_bind_without_allow_external_flag(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """SSE transport refuses non-loopback host unless --allow-external is explicitly passed."""
    run_calls: List[Any] = []
    monkeypatch.setattr(mcp_server, "_configure_stderr_logging", lambda: None)
    monkeypatch.setattr(mcp_server.mcp, "run", lambda *args, **kwargs: run_calls.append((args, kwargs)))

    # 1. External host without --allow-external must exit with security warning
    with pytest.raises(SystemExit) as exc_info:
        mcp_server.main(["--transport", "sse", "--host", "0.0.0.0", "--port", "8001"])
    assert exc_info.value.code == 2
    assert run_calls == []
    err_out = capsys.readouterr().err
    assert "doc_file_sinh_vien" in err_out
    assert "--allow-external" in err_out

    # 2. Loopback host works cleanly without --allow-external
    mcp_server.main(["--transport", "sse", "--host", "127.0.0.1", "--port", "8001"])
    assert len(run_calls) == 1

    # 3. External host with --allow-external prints warning and proceeds
    mcp_server.main(["--transport", "sse", "--host", "0.0.0.0", "--port", "8001", "--allow-external"])
    assert len(run_calls) == 2
    ext_err = capsys.readouterr().err
    assert "CẢNH BÁO BẢO MẬT" in ext_err
