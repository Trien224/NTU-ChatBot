"""Unit and integration tests for NTU-EduBot Agentic Function Calling tools and GeminiLLM."""
from __future__ import annotations

import asyncio
import copy
import io
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Set, Tuple

import docx
import pytest
from fastapi.testclient import TestClient
from google.genai import types

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.core.key_manager import key_manager  # noqa: E402
from app.db.repositories.chat_repo import ChatRepository  # noqa: E402
from app.db.repositories.vector_repo import VectorRepository  # noqa: E402
from app.services.rag.embedding import embedding_service, generate_pseudo_embedding  # noqa: E402
import app.services.llm.llm as llm_module  # noqa: E402
from app.services.llm.llm import GeminiLLM  # noqa: E402
import app.services.agent.tools as tools_module  # noqa: E402
import app.services.agent.tools.registry as tools_registry_module  # noqa: E402
from app.services.agent.tools import ToolContext, dispatch_tool, get_gemini_tools  # noqa: E402
from conftest import make_student_headers  # noqa: E402

EXPECTED_TOOL_NAMES = {
    "tra_quy_che",
    "doc_file_sinh_vien",
    "xuat_file_word",
    "tra_cuu_cau_hinh_gpa",
    "gui_yeu_cau_giao_vu",
}
FORBIDDEN_SCHEMA_FIELDS = {"student_id", "is_admin", "session_id", "request_id", "ctx"}


def _collect_schema_keys_and_required(node: Any) -> Set[str]:
    """Recursively collect property names and required field names from a serialized schema."""
    found: Set[str] = set()
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            for prop_name, prop_schema in props.items():
                found.add(str(prop_name))
                found.update(_collect_schema_keys_and_required(prop_schema))
        req = node.get("required")
        if isinstance(req, list):
            for item in req:
                found.add(str(item))
        for key, value in node.items():
            if key not in ("properties", "required"):
                found.update(_collect_schema_keys_and_required(value))
    elif isinstance(node, list):
        for item in node:
            found.update(_collect_schema_keys_and_required(item))
    return found


def _disable_external_ai_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force deterministic local pseudo-embeddings and local reranking without network calls."""
    monkeypatch.setattr(key_manager, "_keys", [])
    monkeypatch.setattr(key_manager, "_cooldowns", {})


def _patch_offline_tool_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep embedding/rerank offline inside GeminiLLM tests where key_manager holds fake AIza keys."""

    async def _pseudo_embed(text: str) -> List[float]:
        return generate_pseudo_embedding(text)

    monkeypatch.setattr(embedding_service, "get_embedding", _pseudo_embed)


def _upload_student_txt(
    client: TestClient,
    student_id: str,
    title: str,
    content: str,
    filename: str = "tai_lieu_sv.txt",
) -> str:
    """Upload a student-scoped text document through the official upload API and return doc_id."""
    resp = client.post(
        "/api/v1/documents/upload",
        headers=make_student_headers(student_id),
        files={"file": (filename, io.BytesIO(content.encode("utf-8")), "text/plain")},
        data={"title": title, "student_id": student_id, "scope": "student"},
    )
    assert resp.status_code == 200, f"Upload failed: {resp.status_code} {resp.text}"
    return str(resp.json()["doc_id"])


def _make_text_response(text: str) -> types.GenerateContentResponse:
    """Build a Google GenAI GenerateContentResponse containing a plain text part."""
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=text)],
                )
            )
        ]
    )


def _make_function_call_response(
    calls: List[Tuple[str, Dict[str, Any]]],
) -> types.GenerateContentResponse:
    """Build a Google GenAI GenerateContentResponse containing FunctionCall parts."""
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_function_call(name=name, args=args) for name, args in calls],
                )
            )
        ]
    )


def _extract_function_responses(contents_snapshot: Any) -> List[Tuple[str, Dict[str, Any]]]:
    """Extract (name, response) tuples from any FunctionResponse parts in a contents snapshot."""
    extracted: List[Tuple[str, Dict[str, Any]]] = []
    items = contents_snapshot if isinstance(contents_snapshot, list) else [contents_snapshot]
    for item in items:
        if isinstance(item, types.Content) and item.parts:
            parts = item.parts
        elif isinstance(item, dict) and isinstance(item.get("parts"), list):
            parts = item["parts"]
        elif isinstance(item, types.Part):
            parts = [item]
        else:
            parts = []

        for part in parts:
            if isinstance(part, types.Part) and part.function_response is not None:
                fr = part.function_response
                extracted.append((str(fr.name or ""), dict(fr.response or {})))
            elif isinstance(part, dict) and isinstance(part.get("function_response"), dict):
                fr_dict = part["function_response"]
                extracted.append((str(fr_dict.get("name") or ""), dict(fr_dict.get("response") or {})))
    return extracted


def _snapshot_contents(contents: Any) -> Any:
    """Deep-copy Gemini contents at call time so later in-place appends do not mutate call history."""
    try:
        return copy.deepcopy(list(contents) if isinstance(contents, list) else contents)
    except Exception:
        return list(contents) if isinstance(contents, list) else contents


def _setup_fake_gemini(
    monkeypatch: pytest.MonkeyPatch,
    *,
    keys: List[str],
    answer_handler: Optional[Any] = None,
    stream_handler: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Configure key_manager with fake keys and patch Gemini client async model endpoints."""
    call_records: List[Dict[str, Any]] = []

    monkeypatch.setattr(key_manager, "_keys", list(keys))
    monkeypatch.setattr(key_manager, "_index", 0)
    monkeypatch.setattr(key_manager, "_cooldowns", {})
    monkeypatch.setattr(key_manager, "_error_counts", {})
    monkeypatch.setattr(key_manager, "_success_counts", {})
    monkeypatch.setattr(key_manager, "_last_errors", {})
    monkeypatch.setattr(key_manager, "_clients", {})

    class _FakeModels:
        async def generate_content(self, **kwargs: Any) -> Any:
            idx = len(call_records)
            call_records.append(
                {
                    "method": "generate_content",
                    "model": kwargs.get("model"),
                    "contents": _snapshot_contents(kwargs.get("contents")),
                    "config": kwargs.get("config"),
                }
            )
            if answer_handler is None:
                raise AssertionError("Unexpected call to generate_content")
            return await answer_handler(idx, kwargs)

        async def generate_content_stream(self, **kwargs: Any) -> AsyncGenerator[Any, None]:
            idx = len(call_records)
            call_records.append(
                {
                    "method": "generate_content_stream",
                    "model": kwargs.get("model"),
                    "contents": _snapshot_contents(kwargs.get("contents")),
                    "config": kwargs.get("config"),
                }
            )
            if stream_handler is None:
                raise AssertionError("Unexpected call to generate_content_stream")
            chunks = await stream_handler(idx, kwargs)

            async def _gen() -> AsyncGenerator[Any, None]:
                for chunk in chunks:
                    yield chunk

            return _gen()

    fake_client = type("FakeGenAIClient", (), {"aio": type("FakeAio", (), {"models": _FakeModels()})()})()
    monkeypatch.setattr(key_manager, "get_client", lambda api_key=None: fake_client)
    return call_records


def _spy_dispatch_tool(
    monkeypatch: pytest.MonkeyPatch,
    call_log: List[Dict[str, Any]],
) -> None:
    """Wrap real dispatch_tool across modules to record arguments, context, and results."""
    real_dispatch = dispatch_tool

    async def _wrapped(
        name: str,
        args: Optional[Dict[str, Any]],
        ctx: ToolContext,
    ) -> Dict[str, Any]:
        result = await real_dispatch(name, args, ctx)
        call_log.append(
            {
                "name": name,
                "args": copy.deepcopy(args),
                "ctx": ctx,
                "result": result,
            }
        )
        return result

    monkeypatch.setattr(tools_module, "dispatch_tool", _wrapped)
    monkeypatch.setattr(tools_registry_module, "dispatch_tool", _wrapped)
    monkeypatch.setattr(llm_module, "dispatch_tool", _wrapped, raising=False)


async def _invoke_llm(
    llm: GeminiLLM,
    *,
    stream_mode: bool,
    prompt: str,
    context: str,
    tool_context: Optional[ToolContext] = None,
    max_tool_steps: int = 3,
) -> str:
    """Invoke either generate_answer or generate_stream uniformly and collect full output text."""
    if not stream_mode:
        return await llm.generate_answer(
            prompt=prompt,
            context=context,
            history=None,
            tool_context=tool_context,
            max_tool_steps=max_tool_steps,
        )

    chunks: List[str] = []
    async for chunk in llm.generate_stream(
        prompt=prompt,
        context=context,
        history=None,
        tool_context=tool_context,
        max_tool_steps=max_tool_steps,
    ):
        chunks.append(chunk)
    return "".join(chunks)


# ==============================================================================
# 1. Schema & Anti-IDOR Declaration Tests
# ==============================================================================


class TestToolDeclarationsAndAntiIDOR:
    def test_get_gemini_tools_returns_exact_four_vietnamese_declarations(self) -> None:
        """get_gemini_tools returns exact 4 FunctionDeclarations with Vietnamese descriptions."""
        tools = get_gemini_tools()
        assert isinstance(tools, list) and len(tools) >= 1
        assert all(isinstance(t, types.Tool) for t in tools)

        declarations: List[types.FunctionDeclaration] = []
        for tool in tools:
            if tool.function_declarations:
                declarations.extend(tool.function_declarations)

        names = [d.name for d in declarations]
        assert len(names) == 5
        assert set(names) == EXPECTED_TOOL_NAMES

        for decl in declarations:
            desc = (decl.description or "").strip()
            assert len(desc) >= 10, f"Tool '{decl.name}' description is too short"
            # Verify Vietnamese description contains accented Vietnamese characters
            assert any(ord(ch) > 127 for ch in desc), (
                f"Tool '{decl.name}' description should be in Vietnamese: {desc!r}"
            )

    def test_tool_schemas_never_expose_server_context_or_idor_fields(self) -> None:
        """Serialized FunctionDeclaration parameters must never expose student_id/is_admin/session_id/ctx."""
        tools = get_gemini_tools()
        declarations: Dict[str, types.FunctionDeclaration] = {}
        for tool in tools:
            for decl in tool.function_declarations or []:
                if decl.name:
                    declarations[decl.name] = decl

        assert set(declarations.keys()) == EXPECTED_TOOL_NAMES

        for name, decl in declarations.items():
            dumped = decl.model_dump(mode="json")
            params_dict = dumped.get("parameters") or {}
            schema_keys = _collect_schema_keys_and_required(params_dict)
            leaked_keys = schema_keys & FORBIDDEN_SCHEMA_FIELDS
            assert not leaked_keys, f"Tool '{name}' leaked server context fields in schema: {leaked_keys}"

            serialized = json.dumps(params_dict, ensure_ascii=False).lower()
            for forbidden in ("student_id", "is_admin", "session_id", "request_id"):
                assert forbidden not in serialized, (
                    f"Tool '{name}' schema JSON contains forbidden field '{forbidden}': {serialized}"
                )
            assert not re.search(r"\bctx\b", serialized), (
                f"Tool '{name}' schema JSON contains forbidden token 'ctx': {serialized}"
            )

        # Verify expected tool property shapes
        tra_props = (declarations["tra_quy_che"].model_dump(mode="json").get("parameters") or {}).get("properties", {})
        assert "query" in tra_props and "category" in tra_props

        doc_props = (declarations["doc_file_sinh_vien"].model_dump(mode="json").get("parameters") or {}).get("properties", {})
        assert "query" in doc_props and "doc_id" in doc_props

        word_props = (declarations["xuat_file_word"].model_dump(mode="json").get("parameters") or {}).get("properties", {})
        assert "title" in word_props and "content_markdown" in word_props

        gpa_props = (declarations["tra_cuu_cau_hinh_gpa"].model_dump(mode="json").get("parameters") or {}).get("properties", {})
        assert gpa_props == {}


# ==============================================================================
# 2. dispatch_tool Functional Tests (Isolated Test DB & tmp_path)
# ==============================================================================


class TestDispatchToolFunctional:
    async def test_tra_quy_che_rules_and_dlib_scoped_official(
        self,
        test_db: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """tra_quy_che retrieves official rules and dlib chunks cleanly."""
        _disable_external_ai_calls(monkeypatch)
        ctx = ToolContext(student_id="STU_RULES_01", session_id="sess_rules_01", request_id="req_rules")

        res_rules = await dispatch_tool("tra_quy_che", {"query": "học bổng", "category": "rules"}, ctx)
        assert res_rules["ok"] is True
        assert res_rules["error"] is None
        assert res_rules["data"]["category"] == "rules"
        rules_items = res_rules["data"]["results"]
        assert isinstance(rules_items, list) and len(rules_items) >= 1
        assert all(item.get("category") in ("rules", "general", None, "") for item in rules_items)
        assert any("học bổng" in (item.get("content") or "").lower() for item in rules_items)

        res_dlib = await dispatch_tool("tra_quy_che", {"query": "thư viện số", "category": "dlib"}, ctx)
        assert res_dlib["ok"] is True
        assert res_dlib["error"] is None
        assert res_dlib["data"]["category"] == "dlib"
        dlib_items = res_dlib["data"]["results"]
        assert isinstance(dlib_items, list) and len(dlib_items) >= 1
        assert all(item.get("category") == "dlib" for item in dlib_items)
        combined_dlib = " ".join((item.get("content") or "").lower() for item in dlib_items)
        assert "thư viện" in combined_dlib or "dlib" in combined_dlib

    async def test_doc_file_sinh_vien_strict_multi_tenant_isolation(
        self,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """doc_file_sinh_vien strictly enforces ctx.student_id and blocks cross-tenant IDOR."""
        _disable_external_ai_calls(monkeypatch)

        doc_a = _upload_student_txt(
            client,
            student_id="STU_TOOL_A",
            title="Bảng điểm học kỳ A",
            content=(
                "Sinh viên Nguyễn Văn A. MSSV: STU_TOOL_A. "
                "Điểm GPA tích lũy: 3.65. Điểm rèn luyện: 92. Mã riêng A: ALPHA_ONLY_A."
            ),
            filename="bang_diem_tool_a.txt",
        )
        doc_b = _upload_student_txt(
            client,
            student_id="STU_TOOL_B",
            title="Bảng điểm bảo mật B",
            content=(
                "Sinh viên Trần Thị B. MSSV: STU_TOOL_B. "
                "Điểm GPA tích lũy: 3.92. Điểm rèn luyện: 96. Mã bí mật B: SECRET_ONLY_B_XYZ."
            ),
            filename="bang_diem_tool_b.txt",
        )

        ctx_a = ToolContext(student_id="STU_TOOL_A", session_id="sess_a")

        # 1. Student A queries own documents
        res_a = await dispatch_tool("doc_file_sinh_vien", {"query": "bảng điểm GPA"}, ctx_a)
        assert res_a["ok"] is True
        assert res_a["data"]["total"] >= 1
        joined_a = "\n".join(c.get("content", "") for c in res_a["data"]["chunks"])
        assert "ALPHA_ONLY_A" in joined_a
        assert "SECRET_ONLY_B_XYZ" not in joined_a
        assert "STU_TOOL_B" not in joined_a

        # 2. Student A explicitly passes B's doc_id -> strictly rejected with ok=False
        res_cross_doc = await dispatch_tool(
            "doc_file_sinh_vien",
            {"query": "bảng điểm", "doc_id": doc_b},
            ctx_a,
        )
        assert res_cross_doc["ok"] is False
        assert res_cross_doc["data"] is None
        assert "quyền" in (res_cross_doc["error"] or "").lower()

        # 3. Student A passes own doc_id -> succeeds cleanly
        res_own_doc = await dispatch_tool(
            "doc_file_sinh_vien",
            {"query": "bảng điểm", "doc_id": doc_a},
            ctx_a,
        )
        assert res_own_doc["ok"] is True
        assert res_own_doc["data"]["total"] >= 1
        assert "ALPHA_ONLY_A" in "\n".join(c.get("content", "") for c in res_own_doc["data"]["chunks"])

        # 4. Student A tries forged student_id in args -> server ctx.student_id wins
        res_forged = await dispatch_tool(
            "doc_file_sinh_vien",
            {"query": "bảng điểm", "student_id": "STU_TOOL_B"},
            ctx_a,
        )
        assert res_forged["ok"] is True
        joined_forged = "\n".join(c.get("content", "") for c in res_forged["data"]["chunks"])
        assert "ALPHA_ONLY_A" in joined_forged
        assert "SECRET_ONLY_B_XYZ" not in joined_forged

        # 5. Missing/blank ctx.student_id -> rejected with Thiếu thông tin sinh viên
        for empty_ctx in (ToolContext(student_id=None), ToolContext(student_id="   ")):
            res_missing = await dispatch_tool("doc_file_sinh_vien", {"query": "bảng điểm"}, empty_ctx)
            assert res_missing["ok"] is False
            assert res_missing["data"] is None
            assert "Thiếu thông tin sinh viên" in (res_missing["error"] or "")

    async def test_xuat_file_word_creates_valid_vietnamese_docx(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """xuat_file_word writes a readable .docx with Vietnamese headings, bullets, and table."""
        monkeypatch.setattr(settings, "DATA_STORAGE_DIR", tmp_path)
        ctx = ToolContext(student_id="STU_WORD_01", session_id="sess_word_01")

        res = await dispatch_tool(
            "xuat_file_word",
            {
                "title": "Báo cáo Đối chiếu Học bổng KKHT",
                "content_markdown": (
                    "# Tổng quan hồ sơ\n\n"
                    "Sinh viên đủ điều kiện xét học bổng.\n\n"
                    "## Chi tiết đánh giá\n\n"
                    "- **GPA học kỳ:** 3.65 / 4.00\n"
                    "- **Điểm rèn luyện:** 92 điểm\n\n"
                    "| Tiêu chí | Kết quả |\n"
                    "|---|---|\n"
                    "| GPA học kỳ | Đạt |\n"
                    "| Điểm rèn luyện | Đạt |\n"
                ),
            },
            ctx,
        )
        assert res["ok"] is True
        assert res["error"] is None
        data = res["data"]
        assert data["filename"].endswith(".docx")
        assert data["size_bytes"] > 0
        assert data["download_url"].startswith("/api/v1/documents/")
        assert data["download_url"].endswith("/file")

        out_path = Path(data["file_path"])
        assert out_path.exists()
        assert out_path.resolve().parent == tmp_path.resolve()

        # Verify JSON serializability
        json.dumps(res, ensure_ascii=False)

        # Read back with python-docx and verify Vietnamese text & table cells
        parsed_doc = docx.Document(str(out_path))
        paragraph_text = "\n".join(p.text for p in parsed_doc.paragraphs)
        assert "Báo cáo Đối chiếu Học bổng KKHT" in paragraph_text
        assert "Tổng quan hồ sơ" in paragraph_text
        assert "Chi tiết đánh giá" in paragraph_text
        assert "GPA học kỳ: 3.65 / 4.00" in paragraph_text

        assert len(parsed_doc.tables) >= 1
        table_cells = [cell.text.strip() for row in parsed_doc.tables[0].rows for cell in row.cells]
        assert "Tiêu chí" in table_cells
        assert "Kết quả" in table_cells
        assert "GPA học kỳ" in table_cells
        assert "Đạt" in table_cells

    async def test_tra_cuu_cau_hinh_gpa_returns_json_serializable_config(
        self,
        test_db: Any,
    ) -> None:
        """tra_cuu_cau_hinh_gpa returns isolated test DB GPA weights and grade scale."""
        ctx = ToolContext(student_id="STU_GPA_01")
        res = await dispatch_tool("tra_cuu_cau_hinh_gpa", {}, ctx)

        assert res["ok"] is True
        assert res["error"] is None
        data = res["data"]
        assert data["process_weight"] == 40
        assert data["final_weight"] == 60
        assert len(data["grade_scale"]) >= 8

        serialized = json.dumps(res, ensure_ascii=False)
        assert "grade_scale" in serialized


# ==============================================================================
# 3. dispatch_tool Edge Cases & Error Safety
# ==============================================================================


class TestDispatchToolEdgeCasesAndSafety:
    async def test_unknown_tool_and_invalid_inputs_return_ok_false_without_raising(self) -> None:
        """Unknown tool, missing fields, blank strings, bad category, and non-dict args return ok=False."""
        ctx = ToolContext(student_id="STU_EDGE_01")

        # Unknown tool name
        res_unknown = await dispatch_tool("tool_khong_ton_tai", {"query": "test"}, ctx)
        assert res_unknown["ok"] is False
        assert res_unknown["data"] is None
        assert res_unknown["error"]

        # Missing required field & blank query
        res_missing = await dispatch_tool("tra_quy_che", {}, ctx)
        assert res_missing["ok"] is False

        res_blank = await dispatch_tool("tra_quy_che", {"query": "   "}, ctx)
        assert res_blank["ok"] is False

        res_missing_md = await dispatch_tool("xuat_file_word", {"title": "Báo cáo"}, ctx)
        assert res_missing_md["ok"] is False

        # Invalid category
        res_bad_cat = await dispatch_tool("tra_quy_che", {"query": "học bổng", "category": "unknown_cat"}, ctx)
        assert res_bad_cat["ok"] is False

        # Non-dict args
        res_str_args = await dispatch_tool("tra_quy_che", "bad_args", ctx)  # type: ignore[arg-type]
        assert res_str_args["ok"] is False

        res_list_args = await dispatch_tool("tra_cuu_cau_hinh_gpa", ["bad"], ctx)  # type: ignore[arg-type]
        assert res_list_args["ok"] is False

    async def test_simulated_repository_exception_caught_and_logged_as_tool_call_error(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Unexpected repository exceptions are safely caught and emit stage='tool_call' error logs."""

        async def _gpa_boom(self: Any) -> Any:
            raise RuntimeError("DB boom")

        monkeypatch.setattr(ChatRepository, "get_gpa_config", _gpa_boom)
        ctx = ToolContext(student_id="STU_ERR_01", request_id="req_boom_1")

        caplog.clear()
        with caplog.at_level(logging.INFO):
            res_gpa = await dispatch_tool("tra_cuu_cau_hinh_gpa", {}, ctx)

        assert res_gpa["ok"] is False
        assert res_gpa["data"] is None
        assert "DB boom" in (res_gpa["error"] or "")

        tool_err_records = [
            rec
            for rec in caplog.records
            if getattr(rec, "stage", None) == "tool_call"
            and (rec.levelno >= logging.ERROR or getattr(rec, "status", None) == "error" or rec.exc_info)
        ]
        assert len(tool_err_records) >= 1

        # Also verify vector_repo exception inside tra_quy_che
        _disable_external_ai_calls(monkeypatch)

        async def _vec_boom(self: Any, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("DB boom")

        monkeypatch.setattr(VectorRepository, "search_similar_chunks", _vec_boom)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            res_vec = await dispatch_tool("tra_quy_che", {"query": "học bổng", "category": "rules"}, ctx)

        assert res_vec["ok"] is False
        assert "DB boom" in (res_vec["error"] or "")
        vec_err_records = [
            rec
            for rec in caplog.records
            if getattr(rec, "stage", None) == "tool_call"
            and (rec.levelno >= logging.ERROR or getattr(rec, "status", None) == "error" or rec.exc_info)
        ]
        assert len(vec_err_records) >= 1


# ==============================================================================
# 4. Mocked Gemini Function Calling Tests for GeminiLLM
# ==============================================================================


class TestGeminiLLMFunctionCalling:
    @pytest.mark.parametrize("stream_mode", [False, True], ids=["generate_answer", "generate_stream"])
    async def test_gemini_llm_zero_tool_calls_returns_plain_text(
        self,
        stream_mode: bool,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """When Gemini returns plain text directly, dispatch_tool is never called."""
        expected_text = "Chào bạn! Theo Quy chế NTU, điểm A tương đương 4.0 theo thang điểm 4 nhé."
        dispatch_log: List[Dict[str, Any]] = []
        _spy_dispatch_tool(monkeypatch, dispatch_log)

        async def _answer(idx: int, kwargs: Dict[str, Any]) -> types.GenerateContentResponse:
            return _make_text_response(expected_text)

        async def _stream(idx: int, kwargs: Dict[str, Any]) -> List[types.GenerateContentResponse]:
            return [
                _make_text_response("Chào bạn! Theo Quy chế NTU, "),
                _make_text_response("điểm A tương đương 4.0 theo thang điểm 4 nhé."),
            ]

        _setup_fake_gemini(
            monkeypatch,
            keys=["AIza_FAKE_TEST_ZERO_01"],
            answer_handler=_answer,
            stream_handler=_stream,
        )

        llm = GeminiLLM(model="gemini-2.5-flash")
        ctx = ToolContext(student_id="STU_ZERO_01", session_id="sess_zero_01")

        caplog.clear()
        with caplog.at_level(logging.INFO):
            output = await _invoke_llm(
                llm,
                stream_mode=stream_mode,
                prompt="Điểm A quy đổi sang hệ 4 là bao nhiêu?",
                context="Điều 9. Điểm A tương đương 4.0.",
                tool_context=ctx,
            )

        assert output == expected_text
        assert dispatch_log == []

        llm_records = [r for r in caplog.records if getattr(r, "stage", None) == "llm"]
        assert len(llm_records) >= 1
        meta = getattr(llm_records[-1], "meta", {})
        assert meta.get("tool_calls_count") == 0
        assert meta.get("tools_used") == []
        assert meta.get("fallback") is False

    @pytest.mark.parametrize("stream_mode", [False, True], ids=["generate_answer", "generate_stream"])
    async def test_gemini_llm_sequential_tool_calls_with_server_ctx_and_logs(
        self,
        stream_mode: bool,
        test_db: Any,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """GeminiLLM executes 2 sequential FunctionCalls, forwards FunctionResponse, preserves server ctx, and logs."""
        _patch_offline_tool_dependencies(monkeypatch)
        dispatch_log: List[Dict[str, Any]] = []
        _spy_dispatch_tool(monkeypatch, dispatch_log)

        final_text = (
            "Theo cấu hình GPA (40% quá trình, 60% cuối kỳ) và Điều 12 Quy chế NTU, "
            "bạn cần GPA từ 3.20 để đạt học bổng Giỏi."
        )

        async def _answer(idx: int, kwargs: Dict[str, Any]) -> types.GenerateContentResponse:
            if idx == 0:
                return _make_function_call_response([("tra_cuu_cau_hinh_gpa", {})])
            if idx == 1:
                return _make_function_call_response(
                    [("tra_quy_che", {"query": "học bổng", "category": "rules"})]
                )
            return _make_text_response(final_text)

        async def _stream(idx: int, kwargs: Dict[str, Any]) -> List[types.GenerateContentResponse]:
            if idx == 0:
                return [_make_function_call_response([("tra_cuu_cau_hinh_gpa", {})])]
            if idx == 1:
                return [
                    _make_function_call_response(
                        [("tra_quy_che", {"query": "học bổng", "category": "rules"})]
                    )
                ]
            return [
                _make_text_response("Theo cấu hình GPA (40% quá trình, 60% cuối kỳ) "),
                _make_text_response("và Điều 12 Quy chế NTU, bạn cần GPA từ 3.20 để đạt học bổng Giỏi."),
            ]

        gemini_calls = _setup_fake_gemini(
            monkeypatch,
            keys=["AIza_FAKE_TEST_SEQ_01"],
            answer_handler=_answer,
            stream_handler=_stream,
        )

        server_ctx = ToolContext(
            student_id="STU_SERVER_99",
            session_id="sess_srv_99",
            is_admin=False,
            request_id="req_srv_99",
        )
        llm = GeminiLLM(model="gemini-2.5-flash")

        caplog.clear()
        with caplog.at_level(logging.INFO):
            output = await _invoke_llm(
                llm,
                stream_mode=stream_mode,
                prompt="Cách tính GPA và điều kiện học bổng Giỏi của trường là gì?",
                context="Thông tin quy chế học vụ NTU.",
                tool_context=server_ctx,
                max_tool_steps=3,
            )

        assert output == final_text
        assert len(dispatch_log) == 2
        assert [c["name"] for c in dispatch_log] == ["tra_cuu_cau_hinh_gpa", "tra_quy_che"]
        assert all(c["ctx"] == server_ctx for c in dispatch_log)
        assert dispatch_log[0]["result"]["ok"] is True
        assert dispatch_log[1]["result"]["ok"] is True

        assert len(gemini_calls) == 3
        assert getattr(gemini_calls[0]["config"], "tools", None)

        step1_responses = _extract_function_responses(gemini_calls[1]["contents"])
        assert any(name == "tra_cuu_cau_hinh_gpa" and resp.get("ok") is True for name, resp in step1_responses)

        step2_responses = _extract_function_responses(gemini_calls[2]["contents"])
        assert any(name == "tra_cuu_cau_hinh_gpa" and resp.get("ok") is True for name, resp in step2_responses)
        assert any(name == "tra_quy_che" and resp.get("ok") is True for name, resp in step2_responses)

        tool_records = [r for r in caplog.records if getattr(r, "stage", None) == "tool_call"]
        assert len(tool_records) >= 2

        llm_records = [r for r in caplog.records if getattr(r, "stage", None) == "llm"]
        assert len(llm_records) >= 1
        meta = getattr(llm_records[-1], "meta", {})
        assert meta.get("tool_calls_count") == 2
        assert set(meta.get("tools_used") or []) == {"tra_cuu_cau_hinh_gpa", "tra_quy_che"}
        assert meta.get("fallback") is False

    @pytest.mark.parametrize("stream_mode", [False, True], ids=["generate_answer", "generate_stream"])
    async def test_gemini_llm_max_tool_steps_prevents_infinite_loop(
        self,
        stream_mode: bool,
        test_db: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Continuous FunctionCalls stop at max_tool_steps and terminate cleanly with fallback text."""
        dispatch_log: List[Dict[str, Any]] = []
        _spy_dispatch_tool(monkeypatch, dispatch_log)

        async def _always_tool_answer(idx: int, kwargs: Dict[str, Any]) -> types.GenerateContentResponse:
            return _make_function_call_response([("tra_cuu_cau_hinh_gpa", {})])

        async def _always_tool_stream(idx: int, kwargs: Dict[str, Any]) -> List[types.GenerateContentResponse]:
            return [_make_function_call_response([("tra_cuu_cau_hinh_gpa", {})])]

        gemini_calls = _setup_fake_gemini(
            monkeypatch,
            keys=["AIza_FAKE_TEST_LOOP_01"],
            answer_handler=_always_tool_answer,
            stream_handler=_always_tool_stream,
        )

        llm = GeminiLLM(model="gemini-2.5-flash")
        ctx = ToolContext(student_id="STU_LOOP_01", session_id="sess_loop_01")

        output = await asyncio.wait_for(
            _invoke_llm(
                llm,
                stream_mode=stream_mode,
                prompt="Điều kiện học bổng là gì?",
                context="Điều 12. Sinh viên đạt GPA từ 3.20 được xét học bổng loại Giỏi.",
                tool_context=ctx,
                max_tool_steps=2,
            ),
            timeout=5.0,
        )

        assert 1 <= len(dispatch_log) <= 2
        assert len(gemini_calls) <= 5
        assert isinstance(output, str) and len(output.strip()) > 0

    @pytest.mark.parametrize("stream_mode", [False, True], ids=["generate_answer", "generate_stream"])
    @pytest.mark.parametrize("error_kind", ["429", "timeout"], ids=["quota_429", "timeout_error"])
    async def test_gemini_llm_error_triggers_key_manager_and_smart_offline_fallback(
        self,
        stream_mode: bool,
        error_kind: str,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """429 quota errors and timeouts trigger key_manager error handling and Smart Offline Fallback."""
        test_key = f"AIza_FAKE_FAILOVER_{error_kind}_{'S' if stream_mode else 'A'}"
        error_calls: List[Tuple[str, Exception]] = []
        real_handle_error = key_manager.handle_api_error

        def _spy_handle_error(api_key: str, exc: Exception, cooldown_seconds: Optional[float] = None) -> str:
            error_calls.append((api_key, exc))
            return real_handle_error(api_key, exc, cooldown_seconds=cooldown_seconds)

        monkeypatch.setattr(key_manager, "handle_api_error", _spy_handle_error)

        async def _raise_err(idx: int, kwargs: Dict[str, Any]) -> Any:
            if error_kind == "429":
                raise RuntimeError("429 RESOURCE_EXHAUSTED")
            raise asyncio.TimeoutError("Gemini request timed out")

        _setup_fake_gemini(
            monkeypatch,
            keys=[test_key],
            answer_handler=_raise_err,
            stream_handler=_raise_err,
        )

        llm = GeminiLLM(model="gemini-2.5-flash")
        ctx = ToolContext(student_id="STU_FALLBACK_01", session_id="sess_fb_01")
        context_text = "Điều 12. Sinh viên có ĐTBCHK từ 3.20 trở lên được xét học bổng loại Giỏi."

        caplog.clear()
        with caplog.at_level(logging.INFO):
            output = await _invoke_llm(
                llm,
                stream_mode=stream_mode,
                prompt="Điều kiện học bổng loại Giỏi là gì?",
                context=context_text,
                tool_context=ctx,
            )

        assert len(error_calls) >= 1
        assert error_calls[0][0] == test_key
        if error_kind == "429":
            assert key_manager.is_in_cooldown(test_key) is True
        else:
            assert key_manager._error_counts.get(test_key, 0) >= 1

        assert "Điều 12" in output and "3.20" in output

        llm_records = [r for r in caplog.records if getattr(r, "stage", None) == "llm"]
        assert len(llm_records) >= 1
        meta = getattr(llm_records[-1], "meta", {})
        assert meta.get("fallback") is True

    async def test_gemini_llm_without_tool_context_remains_backward_compatible(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Calling generate_answer and generate_stream without tool_context remains backward-compatible."""
        expected_text = "Chào bạn! Quy chế đào tạo NTU áp dụng hệ thống tín chỉ."

        async def _answer(idx: int, kwargs: Dict[str, Any]) -> types.GenerateContentResponse:
            return _make_text_response(expected_text)

        async def _stream(idx: int, kwargs: Dict[str, Any]) -> List[types.GenerateContentResponse]:
            return [_make_text_response(expected_text)]

        _setup_fake_gemini(
            monkeypatch,
            keys=["AIza_FAKE_COMPAT_01"],
            answer_handler=_answer,
            stream_handler=_stream,
        )

        llm = GeminiLLM(model="gemini-2.5-flash")
        ans = await llm.generate_answer(prompt="Giới thiệu quy chế?", context="Điều 1. Hệ thống tín chỉ.")
        assert ans == expected_text

        stream_chunks: List[str] = []
        async for chunk in llm.generate_stream(prompt="Giới thiệu quy chế?", context="Điều 1. Hệ thống tín chỉ."):
            stream_chunks.append(chunk)
        assert "".join(stream_chunks) == expected_text
