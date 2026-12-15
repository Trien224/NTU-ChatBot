"""Phase 1 P0 Security, Git Hygiene, Auth PIN, Multi-Tenant IDOR, GPA & RAG Tests."""
import importlib.util
import io
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.mongodb import get_database
from app.db.repositories.chat_repo import ChatRepository
from app.db.repositories.vector_repo import vector_repo
from app.models.chat_model import ChatRequest
from app.services.rag.embedding import generate_pseudo_embedding
from app.services.llm.llm import llm_service
from app.services.rag.rag_pipeline import rag_pipeline
from app.services.ocr_service import ocr_service
from conftest import TEST_ADMIN_PIN, TEST_STUDENT_DEFAULT_PIN, make_student_headers

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = PROJECT_ROOT / "backend"


def _load_sync_module():
    script_path = PROJECT_ROOT / "scripts" / "dev" / "update_map_and_allcode.py"
    spec = importlib.util.spec_from_file_location("update_map_and_allcode", script_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _upload_student_txt(
    client: TestClient,
    student_id: str,
    title: str,
    content: str,
    filename: str = "bang_diem.txt",
) -> str:
    resp = client.post(
        "/api/v1/documents/upload",
        headers=make_student_headers(student_id),
        files={"file": (filename, io.BytesIO(content.encode("utf-8")), "text/plain")},
        data={"title": title, "student_id": student_id, "scope": "student"},
    )
    assert resp.status_code == 200, f"Student upload failed: {resp.status_code} {resp.text}"
    return resp.json()["doc_id"]


# ==============================================================================
# 1. GIT HYGIENE, .ENV PROTECTION & CONFIG STANDARDIZATION
# ==============================================================================


class TestGitAndSyncSecurity:
    def test_gitignore_blocks_allcode_map_and_env(self) -> None:
        gitignore_text = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
        lines = {line.strip() for line in gitignore_text.splitlines() if line.strip() and not line.strip().startswith("#")}
        assert "allcode.txt" in lines, ".gitignore must ignore allcode.txt (not only codeall.txt)"
        assert "map.txt" in lines, ".gitignore must ignore map.txt"
        assert ".env" in lines, ".gitignore must block .env"

    def test_sync_script_excludes_backend_env_and_dotenv_variants(self) -> None:
        sync_mod = _load_sync_module()
        collected = sync_mod.collect_project_files()
        assert "backend/.env" not in collected, "backend/.env must NEVER be included in allcode/map"
        assert ".env" not in collected
        assert all(
            not (Path(p).name == ".env" or (Path(p).name.startswith(".env.") and Path(p).name != ".env.example"))
            for p in collected
        ), "No .env or .env.* secret file may be collected"
        assert "backend/.env.example" in collected, ".env.example should remain documented"

    def test_config_and_env_example_standardized(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.core.config import Settings

        for env_key in ("LLM_MODEL", "LLM_FAST_MODEL", "LLM_STRONG_MODEL", "EMBEDDING_MODEL"):
            monkeypatch.delenv(env_key, raising=False)
        default_settings = Settings(_env_file=None)

        assert default_settings.LLM_MODEL == "gemini-3.8-flash"
        assert default_settings.LLM_STRONG_MODEL == "gemini-3.8-flash"
        assert default_settings.LLM_FAST_MODEL == "gemini-3.5-flash-lite"
        assert default_settings.EMBEDDING_MODEL == "gemini-embedding-001"
        assert settings.EMBEDDING_MODEL == "gemini-embedding-001"
        assert hasattr(settings, "ADMIN_PIN")
        assert hasattr(settings, "ADMIN_TOKEN_SECRET")
        assert hasattr(settings, "ADMIN_TOKEN_EXPIRE_HOURS")

        env_example = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8")
        for key in (
            "ADMIN_PIN",
            "ADMIN_TOKEN_SECRET",
            "ADMIN_TOKEN_EXPIRE_HOURS",
            "STUDENT_VECTOR_COLLECTION",
            "UPLOAD_DIR",
            "DATA_STORAGE_DIR",
            "DEBUG",
        ):
            assert key in env_example, f"{key} missing from backend/.env.example"
        assert "text-embedding-004" not in env_example
        assert "gemini-embedding-001" in env_example
        assert "gemini-3.8-flash" in env_example
        assert "gemini-3.5-flash-lite" in env_example


# ==============================================================================
# 2. ADMIN PIN AUTHENTICATION, RBAC & PROTECTED SEED DOCUMENTS
# ==============================================================================


class TestAdminPinAuthAndRBAC:
    def test_admin_login_rejects_when_pin_not_configured_503(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(settings, "ADMIN_PIN", "", raising=False)
        resp = client.post("/api/v1/auth/admin-login", json={"pin": ""})
        assert resp.status_code == 503

    def test_admin_login_wrong_pin_returns_401(self, client: TestClient) -> None:
        resp = client.post("/api/v1/auth/admin-login", json={"pin": "WRONG_PIN_999"})
        assert resp.status_code == 401

    def test_admin_login_bearer_cookie_tampered_and_logout(self, client: TestClient) -> None:
        login_resp = client.post("/api/v1/auth/admin-login", json={"pin": TEST_ADMIN_PIN})
        assert login_resp.status_code == 200
        body = login_resp.json()
        assert body["authenticated"] is True
        token = body["access_token"]
        assert token
        assert "ntu_admin_token" in login_resp.cookies

        # Bearer token works
        me_bearer = client.get("/api/v1/auth/admin-me", headers={"Authorization": f"Bearer {token}"})
        assert me_bearer.status_code == 200
        assert me_bearer.json()["role"] == "admin"

        # Cookie works without Bearer header
        me_cookie = client.get("/api/v1/auth/admin-me")
        assert me_cookie.status_code == 200

        # Tampered token rejected
        tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
        me_tampered = client.get("/api/v1/auth/admin-me", headers={"Authorization": f"Bearer {tampered}"})
        assert me_tampered.status_code == 401

        # Logout clears cookie
        logout_resp = client.post("/api/v1/auth/admin-logout")
        assert logout_resp.status_code == 200
        me_after_logout = client.get("/api/v1/auth/admin-me")
        assert me_after_logout.status_code == 401

    @pytest.mark.parametrize(
        "method,url,kwargs",
        [
            ("GET", "/api/v1/chat/admin-stats", {}),
            ("GET", "/api/v1/chat/admin-overview-details", {}),
            ("PUT", "/api/v1/chat/gpa-config", {"json": {"process_weight": 40, "final_weight": 60, "grade_scale": [{"grade": "A", "min_score10": 8.5, "max_score10": 10.0, "gpa4": 4.0, "label": "Giỏi"}]}}),
            ("POST", "/api/v1/chat/gpa-config/reset", {}),
            ("POST", "/api/v1/documents/restore-seed", {}),
            ("POST", "/api/v1/documents/upload", {"files": {"file": ("off.txt", io.BytesIO(b"Quy che chinh thuc"), "text/plain")}, "data": {"scope": "official"}}),
            ("PATCH", "/api/v1/documents/ntu_quy_che_2026", {"json": {"title": "Hijacked Title"}}),
            ("DELETE", "/api/v1/documents/ntu_quy_che_2026", {}),
            ("GET", "/api/v1/auth/admin-me", {}),
        ],
    )
    def test_admin_endpoints_reject_unauthenticated_401(
        self, client: TestClient, method: str, url: str, kwargs: Dict[str, Any]
    ) -> None:
        client.cookies.clear()
        resp = client.request(method, url, **kwargs)
        assert resp.status_code == 401, f"Expected 401 for {method} {url}, got {resp.status_code}: {resp.text}"

    def test_student_login_forces_student_role_against_privilege_escalation(
        self, client: TestClient, test_db: Any
    ) -> None:
        client.cookies.clear()
        resp = client.post(
            "/api/v1/auth/student/login",
            json={
                "student_id": "admin",
                "pin": TEST_STUDENT_DEFAULT_PIN,
                "full_name": "Kẻ thử leo thang",
                "faculty": "CNTT",
                "role": "admin",
            },
        )
        client.cookies.clear()
        assert resp.status_code == 200
        data = resp.json()
        assert data["role"] == "student"
        assert data["student"]["role"] == "student"

        db_student = test_db["students"].find_one({"student_id": "admin"})
        assert db_student is not None and db_student["role"] == "student"

    @pytest.mark.parametrize("seed_doc_id", ["ntu_quy_che_2026", "ntu_datn_2026", "ntu_dlib_guide_2026"])
    def test_protected_seed_documents_cannot_be_deleted_even_by_admin(
        self, client: TestClient, admin_headers: Dict[str, str], test_db: Any, test_storage_dir: Path, seed_doc_id: str
    ) -> None:
        resp = client.delete(f"/api/v1/documents/{seed_doc_id}", headers=admin_headers)
        assert resp.status_code == 403
        assert test_db[settings.VECTOR_COLLECTION].count_documents({"metadata.doc_id": seed_doc_id}) > 0
        assert (test_storage_dir / f"{seed_doc_id}.txt").exists()


# ==============================================================================
# 3. MULTI-TENANT ISOLATION & IDOR PROTECTION
# ==============================================================================


class TestMultiTenantIsolationAndIDOR:
    async def test_student_chunks_never_leak_across_students_or_anonymous(
        self, client: TestClient
    ) -> None:
        doc_b = _upload_student_txt(
            client,
            student_id="STU_B_SECRET",
            title="Bảng điểm riêng của B",
            content="Họ tên: Trần Văn B. Điểm GPA: 3.95. Bảo mật cá nhân của B.",
        )
        assert doc_b

        # Student A without docs must get empty list (never B's file)
        chunks_a = await vector_repo.get_student_uploaded_context(student_id="STU_A_CLEAN", active_doc_ids=None)
        assert chunks_a == []

        # Anonymous user must get empty list
        chunks_anon = await vector_repo.get_student_uploaded_context(student_id=None, active_doc_ids=None)
        assert chunks_anon == []

    async def test_active_doc_ids_idor_blocked(self, client: TestClient) -> None:
        doc_b = _upload_student_txt(
            client,
            student_id="STU_B_OWNER",
            title="Hồ sơ B",
            content="Tài liệu riêng tư của sinh viên B.",
        )
        # Student A tries to reference B's doc_id
        leaked = await vector_repo.get_student_uploaded_context(
            student_id="STU_A_ATTACKER",
            active_doc_ids=[doc_b],
        )
        assert leaked == []

        # Anonymous tries to reference B's doc_id
        leaked_anon = await vector_repo.get_student_uploaded_context(
            student_id=None,
            active_doc_ids=[doc_b],
        )
        assert leaked_anon == []

    def test_session_hijacking_and_anonymous_inheritance_blocked(
        self, client: TestClient, test_db: Any
    ) -> None:
        sid = "sess_idor_owner_a"
        client.cookies.clear()
        resp_a = client.post(
            "/api/v1/chat/message",
            headers=make_student_headers("STU_OWNER_A"),
            json={
                "session_id": sid,
                "question": "Điều kiện xét học bổng khuyến khích học tập là gì?",
                "student_id": "STU_OWNER_A",
            },
        )
        assert resp_a.status_code == 200

        # Anonymous user reuses A's session_id -> must NOT inherit STU_OWNER_A or save
        resp_anon = client.post(
            "/api/v1/chat/message",
            json={
                "session_id": sid,
                "question": "Tôi là ai?",
                "student_id": None,
            },
        )
        assert resp_anon.status_code in (200, 403)
        if resp_anon.status_code == 200:
            assert "STU_OWNER_A" not in resp_anon.json()["answer"]

        # Student B (signed as B) tries to hijack A's session_id -> must be rejected 403
        resp_b = client.post(
            "/api/v1/chat/message",
            headers=make_student_headers("STU_ATTACKER_B"),
            json={
                "session_id": sid,
                "question": "Tóm tắt cuộc trò chuyện trước",
                "student_id": "STU_ATTACKER_B",
            },
        )
        assert resp_b.status_code == 403

    def test_session_crud_idor_403_and_nonexistent_404(
        self, client: TestClient, test_db: Any
    ) -> None:
        sid = "sess_crud_owner_a"
        headers_a = make_student_headers("STU_CRUD_A")
        headers_b = make_student_headers("STU_CRUD_B")
        client.cookies.clear()

        client.post(
            "/api/v1/chat/message",
            headers=headers_a,
            json={
                "session_id": sid,
                "question": "Quy chế đào tạo tín chỉ NTU quy định thế nào?",
                "student_id": "STU_CRUD_A",
            },
        )

        # Unauthenticated calls must return 401
        assert client.get(f"/api/v1/chat/history/{sid}").status_code == 401
        assert client.patch(f"/api/v1/chat/sessions/{sid}", json={"title": "Hacked"}).status_code == 401
        assert client.get(f"/api/v1/chat/sessions/{sid}/export-word").status_code == 401
        assert client.delete(f"/api/v1/chat/sessions/{sid}").status_code == 401
        assert client.post(f"/api/v1/chat/sessions/{sid}/restore").status_code == 401
        assert client.delete(f"/api/v1/chat/sessions/{sid}/permanent").status_code == 401

        # Authenticated Student B must receive 403 across all session routes for Student A's session
        for params in ({"student_id": "STU_CRUD_B"}, {}):
            assert client.get(f"/api/v1/chat/history/{sid}", params=params, headers=headers_b).status_code == 403
            assert client.patch(f"/api/v1/chat/sessions/{sid}", params=params, headers=headers_b, json={"title": "Hacked"}).status_code == 403
            assert client.get(f"/api/v1/chat/sessions/{sid}/export-word", params=params, headers=headers_b).status_code == 403
            assert client.delete(f"/api/v1/chat/sessions/{sid}", params=params, headers=headers_b).status_code == 403
            assert client.post(f"/api/v1/chat/sessions/{sid}/restore", params=params, headers=headers_b).status_code == 403
            assert client.delete(f"/api/v1/chat/sessions/{sid}/permanent", params=params, headers=headers_b).status_code == 403

        # Non-existent session must return 404 (no fake stub inserted in chat_sessions)
        missing_sid = "sess_does_not_exist_999"
        assert client.patch(f"/api/v1/chat/sessions/{missing_sid}", params={"student_id": "STU_CRUD_A"}, headers=headers_a, json={"title": "X"}).status_code == 404
        assert client.delete(f"/api/v1/chat/sessions/{missing_sid}", params={"student_id": "STU_CRUD_A"}, headers=headers_a).status_code == 404
        assert client.post(f"/api/v1/chat/sessions/{missing_sid}/restore", params={"student_id": "STU_CRUD_A"}, headers=headers_a).status_code == 404
        assert client.delete(f"/api/v1/chat/sessions/{missing_sid}/permanent", params={"student_id": "STU_CRUD_A"}, headers=headers_a).status_code == 404
        assert client.get(f"/api/v1/chat/sessions/{missing_sid}/export-word", params={"student_id": "STU_CRUD_A"}, headers=headers_a).status_code == 404
        assert test_db["chat_sessions"].find_one({"session_id": missing_sid}) is None

    def test_clear_all_empty_trash_export_and_import_isolation(
        self, client: TestClient, admin_headers: Dict[str, str], test_db: Any
    ) -> None:
        headers_iso_a = make_student_headers("ISO_A")
        headers_iso_b = make_student_headers("ISO_B")
        client.cookies.clear()

        client.post("/api/v1/chat/message", headers=headers_iso_a, json={"session_id": "sess_iso_a", "question": "Học bổng NTU", "student_id": "ISO_A"})
        client.post("/api/v1/chat/message", headers=headers_iso_b, json={"session_id": "sess_iso_b", "question": "Học bổng NTU", "student_id": "ISO_B"})

        # Unauthenticated clear-all / empty-trash must return 401
        assert client.delete("/api/v1/chat/sessions/all").status_code == 401
        assert client.delete("/api/v1/chat/sessions/trash/empty").status_code == 401

        # Clear all for ISO_A must NOT delete ISO_B's session
        res_clear_a = client.delete("/api/v1/chat/sessions/all", params={"student_id": "ISO_A"}, headers=headers_iso_a)
        assert res_clear_a.status_code == 200
        sess_b = test_db["chat_sessions"].find_one({"session_id": "sess_iso_b"})
        assert sess_b is not None and sess_b.get("is_deleted") is not True

        # export-json?student_id=all rejected 403 for signed student, allowed for admin
        assert client.get("/api/v1/chat/sessions/export-json?student_id=all", headers=headers_iso_a).status_code == 403
        exp_admin = client.get("/api/v1/chat/sessions/export-json?student_id=all", headers=admin_headers)
        assert exp_admin.status_code == 200
        assert exp_admin.json()["total_sessions"] >= 1

        # import-json rejects JSON list
        imp_list = client.post("/api/v1/chat/sessions/import-json?student_id=ISO_A", headers=headers_iso_a, json=[{"session_id": "x"}])
        assert imp_list.status_code == 400

    def test_student_document_idor_and_upload_validation(
        self, client: TestClient, admin_headers: Dict[str, str]
    ) -> None:
        doc_a = _upload_student_txt(client, "STU_DOC_A", "Phiếu điểm A", "Điểm GPA: 3.50")
        headers_a = make_student_headers("STU_DOC_A")
        headers_b = make_student_headers("STU_DOC_B")
        client.cookies.clear()

        # Uploading scope=student without token must fail 401; admin without student_id fails 400
        no_tok = client.post(
            "/api/v1/documents/upload",
            files={"file": ("test.txt", io.BytesIO(b"hello"), "text/plain")},
            data={"scope": "student"},
        )
        assert no_tok.status_code == 401

        admin_no_sid = client.post(
            "/api/v1/documents/upload",
            headers=admin_headers,
            files={"file": ("test.txt", io.BytesIO(b"hello"), "text/plain")},
            data={"scope": "student"},
        )
        assert admin_no_sid.status_code == 400

        # Unauthenticated calls on student doc must fail 401
        assert client.get(f"/api/v1/documents/{doc_a}/detail").status_code == 401
        assert client.get(f"/api/v1/documents/{doc_a}/file").status_code == 401
        assert client.patch(f"/api/v1/documents/{doc_a}", json={"title": "Hacked"}).status_code == 401
        assert client.delete(f"/api/v1/documents/{doc_a}").status_code == 401

        # Authenticated Student B cannot access/modify/delete A's student doc (403)
        for params in ({"student_id": "STU_DOC_B"}, {}):
            assert client.get(f"/api/v1/documents/{doc_a}/detail", params=params, headers=headers_b).status_code == 403
            assert client.get(f"/api/v1/documents/{doc_a}/file", params=params, headers=headers_b).status_code == 403
            assert client.patch(f"/api/v1/documents/{doc_a}", params=params, headers=headers_b, json={"title": "Hacked"}).status_code == 403
            assert client.delete(f"/api/v1/documents/{doc_a}", params=params, headers=headers_b).status_code == 403

        # Owner A succeeds
        assert client.get(f"/api/v1/documents/{doc_a}/detail", params={"student_id": "STU_DOC_A"}, headers=headers_a).status_code == 200

        # Content-Disposition sanitization prevents header injection
        exp_resp = client.get("/api/v1/chat/sessions/export-json", params={"student_id": 'STU"bad\r\nid'}, headers=admin_headers)
        assert exp_resp.status_code == 200
        disp = exp_resp.headers.get("content-disposition", "")
        assert "\r" not in disp and "\n" not in disp

    async def test_upload_size_limit_50mb_rejects_413(self, tmp_path: Path) -> None:
        from fastapi import HTTPException, UploadFile
        from app.utils.file_handler import save_temp_file

        oversized = UploadFile(
            filename="huge.txt",
            file=io.BytesIO(b"A" * 2048),
        )
        # Verify save_temp_file / validator enforces max_bytes with 413 when exceeded
        with pytest.raises(HTTPException) as exc_info:
            await save_temp_file(oversized, max_bytes=1024)
        assert exc_info.value.status_code == 413


# ==============================================================================
# 4. GPA CONFIG, ROUTE SHADOWING, STATUS SHADOWING & SSE ERROR
# ==============================================================================


class TestGpaRoutesShadowingAndSseFixes:
    def test_gpa_config_get_put_validate_and_reset(
        self, client: TestClient, admin_headers: Dict[str, str]
    ) -> None:
        get_resp = client.get("/api/v1/chat/gpa-config")
        assert get_resp.status_code == 200
        cfg = get_resp.json()
        assert cfg["process_weight"] == 40 and cfg["final_weight"] == 60
        assert len(cfg["grade_scale"]) >= 8

        # Invalid sum != 100
        bad_weight = dict(cfg)
        bad_weight["process_weight"] = 50
        bad_weight["final_weight"] = 40
        assert client.put("/api/v1/chat/gpa-config", json=bad_weight, headers=admin_headers).status_code == 400

        # Empty grade_scale rejected
        empty_scale = dict(cfg)
        empty_scale["grade_scale"] = []
        assert client.put("/api/v1/chat/gpa-config", json=empty_scale, headers=admin_headers).status_code == 400

        # Valid update
        updated_cfg = dict(cfg)
        updated_cfg["process_weight"] = 30
        updated_cfg["final_weight"] = 70
        put_resp = client.put("/api/v1/chat/gpa-config", json=updated_cfg, headers=admin_headers)
        assert put_resp.status_code == 200
        assert put_resp.json()["process_weight"] == 30

        # Reset restores 40/60
        reset_resp = client.post("/api/v1/chat/gpa-config/reset", headers=admin_headers)
        assert reset_resp.status_code == 200
        assert reset_resp.json()["process_weight"] == 40 and reset_resp.json()["final_weight"] == 60

    def test_delete_sessions_all_not_shadowed_by_session_id(
        self, client: TestClient, test_db: Any
    ) -> None:
        headers = make_student_headers("STU_ALL_TEST")
        client.post(
            "/api/v1/chat/message",
            headers=headers,
            json={"session_id": "sess_all_1", "question": "Học bổng", "student_id": "STU_ALL_TEST"},
        )
        resp = client.delete("/api/v1/chat/sessions/all", params={"student_id": "STU_ALL_TEST"}, headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert "deleted_count" in data
        assert test_db["chat_sessions"].find_one({"session_id": "all"}) is None

    def test_list_sessions_exception_no_status_shadowing(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("Simulated DB error")

        monkeypatch.setattr(ChatRepository, "list_sessions", _boom)
        resp = client.get("/api/v1/chat/sessions?student_id=22110001", headers=make_student_headers("22110001"))
        assert resp.status_code == 500

    def test_sse_stream_emits_error_event_on_pipeline_exception(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("Simulated RAG crash")

        monkeypatch.setattr(rag_pipeline, "_retrieve_and_rerank", _boom)
        resp = client.post(
            "/api/v1/chat/stream",
            json={
                "session_id": "temp_sse_err",
                "question": "Điều kiện xét học bổng khuyến khích học tập?",
            },
        )
        assert resp.status_code == 200
        assert "event: error" in resp.text

    async def test_llm_stream_does_not_duplicate_output_after_first_chunk_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.key_manager import key_manager

        class _PartialStream:
            def __init__(self) -> None:
                self._step = 0

            def __aiter__(self):
                return self

            async def __anext__(self):
                self._step += 1
                if self._step == 1:
                    return type("Chunk", (), {"text": "Phần đầu "})()
                raise RuntimeError("Mid-stream disconnect")

        class _FakeModels:
            async def generate_content_stream(self, **kwargs: Any):
                return _PartialStream()

        fake_client = type("FakeClient", (), {"aio": type("Aio", (), {"models": _FakeModels()})()})()
        monkeypatch.setattr(key_manager, "_keys", ["AIza_FAKE_KEY_FOR_STREAM_TEST"])
        monkeypatch.setattr(key_manager, "get_next_key", lambda: "AIza_FAKE_KEY_FOR_STREAM_TEST")
        monkeypatch.setattr(key_manager, "get_client", lambda api_key=None: fake_client)

        collected: List[str] = []
        with pytest.raises(RuntimeError):
            async for tok in llm_service.generate_stream(prompt="Test?", context="Điều 1"):
                collected.append(tok)

        assert collected == ["Phần đầu "]


# ==============================================================================
# 5. OCR (NO OCR.SPACE), SEED RESTORE, AUTO-REPAIR, SEARCH_MODE & VOICE
# ==============================================================================


class TestOcrModelSearchModeAndAutoRepair:
    def test_ocr_service_removed_ocr_space_completely(self) -> None:
        assert not hasattr(ocr_service, "_tier_ocr_space_fallback")
        ocr_source = (BACKEND_DIR / "app" / "services" / "ocr_service.py").read_text(encoding="utf-8")
        assert "ocr.space" not in ocr_source
        assert "helloworld" not in ocr_source

    def test_restore_seed_restores_all_three_official_docs_and_disk_files(
        self, client: TestClient, admin_headers: Dict[str, str], test_db: Any, test_storage_dir: Path
    ) -> None:
        # Simulate wiping official collection and storage files
        test_db[settings.VECTOR_COLLECTION].delete_many({})
        for f in test_storage_dir.glob("ntu_*.txt"):
            f.unlink()

        resp = client.post("/api/v1/documents/restore-seed", headers=admin_headers)
        assert resp.status_code == 200
        for doc_id, expected_cat in (
            ("ntu_quy_che_2026", "rules"),
            ("ntu_datn_2026", "datn"),
            ("ntu_dlib_guide_2026", "dlib"),
        ):
            chunk = test_db[settings.VECTOR_COLLECTION].find_one({"metadata.doc_id": doc_id})
            assert chunk is not None, f"{doc_id} missing after restore-seed"
            assert chunk["metadata"].get("category") == expected_cat
            assert (test_storage_dir / f"{doc_id}.txt").exists()

    def test_auto_repair_preserves_scope_and_embeddings_without_wiping(
        self, client: TestClient, test_db: Any, test_storage_dir: Path
    ) -> None:
        doc_id = "doc_repair_stu_01"
        stu_id = "STU_REPAIR_01"
        raw_file = test_storage_dir / f"{doc_id}.txt"
        raw_file.write_text("Điều 1. Nội dung thực tế sau khi sửa lỗi OCR của sinh viên.", encoding="utf-8")

        test_db[settings.STUDENT_VECTOR_COLLECTION].insert_one(
            {
                "chunk_id": f"{doc_id}_chunk_0001",
                "text": "[Tài liệu Hình ảnh đã tải lên nhưng chưa OCR được]",
                "embedding": generate_pseudo_embedding("placeholder"),
                "metadata": {
                    "doc_id": doc_id,
                    "filename": f"{doc_id}.txt",
                    "title": "Tài liệu sửa lỗi",
                    "scope": "student",
                    "student_id": stu_id,
                    "chunk_index": 0,
                },
            }
        )

        resp = client.get(f"/api/v1/documents/{doc_id}/detail", params={"student_id": stu_id}, headers=make_student_headers(stu_id))
        assert resp.status_code == 200
        repaired_chunks = list(test_db[settings.STUDENT_VECTOR_COLLECTION].find({"metadata.doc_id": doc_id}))
        assert len(repaired_chunks) >= 1
        assert repaired_chunks[0]["metadata"]["scope"] == "student"
        assert repaired_chunks[0]["metadata"]["student_id"] == stu_id
        assert isinstance(repaired_chunks[0].get("embedding"), list) and len(repaired_chunks[0]["embedding"]) == 768

    async def test_rag_search_mode_filters_official_categories_and_student_docs(
        self, client: TestClient
    ) -> None:
        req = ChatRequest(session_id="temp_mode", question="Thư viện số", search_mode="dlib")
        assert req.search_mode == "dlib"

        bad_resp = client.post(
            "/api/v1/chat/message",
            json={"session_id": "temp_bad_mode", "question": "Học bổng", "search_mode": "invalid_tab"},
        )
        assert bad_resp.status_code == 422

        qvec = generate_pseudo_embedding("Thư viện số mượn tài liệu điện tử")
        res_dlib = await vector_repo.search_similar_chunks(
            query_vector=qvec,
            top_k=5,
            query_text="Thư viện số mượn tài liệu điện tử",
            scope="official",
            categories=["dlib"],
        )
        assert res_dlib and all(r.get("metadata", {}).get("category") == "dlib" for r in res_dlib)

    def test_voice_removed_endpoints_return_404_and_config_200(self, client: TestClient) -> None:
        cfg = client.get("/api/v1/voice/config")
        assert cfg.status_code == 200
        assert cfg.json()["lang"] == "vi-VN"

        assert client.post("/api/v1/voice/synthesize", json={"text": "Xin chào"}).status_code == 404
        assert client.post("/api/v1/voice/normalize", json={"text": "Xin chào"}).status_code == 404


# ==============================================================================
# 6. DATABASE ISOLATION & 6 OFFICIAL COLLECTIONS VERIFICATION
# ==============================================================================


class TestDbIsolationAndSixCollections:
    def test_db_is_isolated_and_no_academic_records(self, test_db: Any) -> None:
        assert test_db.name == "ntu_edubot_test_db"
        assert get_database().name == "ntu_edubot_test_db"
        colls = set(test_db.list_collection_names())
        assert "academic_records" not in colls
        for expected in (
            settings.VECTOR_COLLECTION,
            settings.STUDENT_VECTOR_COLLECTION,
            settings.CHAT_COLLECTION,
            "chat_sessions",
            "students",
            "system_configs",
        ):
            assert expected in colls

        setup_src = (PROJECT_ROOT / "scripts" / "db" / "setup_local_mongo.py").read_text(encoding="utf-8")
        seed_src = (PROJECT_ROOT / "scripts" / "db" / "seed_ntu_data.py").read_text(encoding="utf-8")
        assert "academic_records" not in setup_src
        assert "academic_records" not in seed_src
        assert '"$nin": official_doc_ids' not in setup_src
