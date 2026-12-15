"""Regression tests for local security hardening patch and repo hygiene (isolated test DB)."""
from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request as StarletteRequest

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.v1.voice import MAX_VOICE_FILE_SIZE_BYTES, VOICE_RATE_LIMIT_MAX_REQUESTS  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.security import (  # noqa: E402
    ADMIN_COOKIE_NAME,
    STUDENT_COOKIE_NAME,
    create_admin_token,
    create_student_token,
    get_client_ip,
    resolve_student_or_admin,
    safe_error_detail,
)
from app.db.repositories.chat_repo import chat_repo  # noqa: E402
from app.db.repositories.vector_repo import vector_repo  # noqa: E402
from app.services.voice_service import voice_service  # noqa: E402
from conftest import TEST_DB_NAME, make_student_headers  # noqa: E402


def _make_starlette_request(
    headers: list[tuple[bytes, bytes]] | None = None,
    client_host: str = "192.0.2.50",
) -> StarletteRequest:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/test",
        "headers": headers or [],
        "client": (client_host, 54321),
    }
    return StarletteRequest(scope)


# ==============================================================================
# 1. Session Naming Anti-IDOR in save_message()
# ==============================================================================


class TestSaveMessageSessionNamingIDOR:
    async def test_save_message_never_leaks_foreign_student_doc_title(self, test_db: Any) -> None:
        assert test_db.name == TEST_DB_NAME
        owner_b = "SV_SESSION_TITLE_B"
        attacker_a = "SV_SESSION_TITLE_A"
        secret_doc_id = "doc_secret_title_idor_b"
        sess_a = "sess_title_idor_a"
        sess_b = "sess_title_idor_b"

        test_db["student_chunks"].delete_many({"metadata.doc_id": secret_doc_id})
        test_db["chat_sessions"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})
        test_db["chat_histories"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})

        try:
            test_db["student_chunks"].insert_one(
                {
                    "chunk_id": f"{secret_doc_id}_chunk_0",
                    "text": "Bảng điểm mật của B.",
                    "metadata": {
                        "doc_id": secret_doc_id,
                        "title": "BiMat_BangDiem_RiengTu_B",
                        "filename": "bimat_b.pdf",
                        "scope": "student",
                        "student_id": owner_b,
                        "chunk_index": 0,
                    },
                }
            )

            # None or empty student_id skips student_chunks completely
            assert await chat_repo._resolve_active_doc_title([secret_doc_id], None) is None
            assert await chat_repo._resolve_active_doc_title([secret_doc_id], "   ") is None

            # Student A passing Student B's doc_id to save_message must NOT leak B's doc title into session title
            ok_a = await chat_repo.save_message(
                session_id=sess_a,
                role="user",
                content="Tóm tắt tài liệu này giúp mình",
                student_id=attacker_a,
                active_doc_ids=[secret_doc_id],
            )
            assert ok_a is True
            saved_sess_a = test_db["chat_sessions"].find_one({"session_id": sess_a})
            assert saved_sess_a is not None
            assert "BiMat_BangDiem_RiengTu_B" not in saved_sess_a["title"]
            assert "bimat_b" not in saved_sess_a["title"].lower()

            # Owning Student B resolves their own doc title normally
            ok_b = await chat_repo.save_message(
                session_id=sess_b,
                role="user",
                content="Tóm tắt tài liệu này giúp mình",
                student_id=owner_b,
                active_doc_ids=[secret_doc_id],
            )
            assert ok_b is True
            saved_sess_b = test_db["chat_sessions"].find_one({"session_id": sess_b})
            assert saved_sess_b is not None
            assert "BiMat_BangDiem_RiengTu_B" in saved_sess_b["title"]
        finally:
            test_db["student_chunks"].delete_many({"metadata.doc_id": secret_doc_id})
            test_db["chat_sessions"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})
            test_db["chat_histories"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})


# ==============================================================================
# 2. Fail-Closed resolve_student_or_admin() & TRUST_PROXY_HEADERS
# ==============================================================================


class TestFailClosedAuthAndProxyIP:
    def test_invalid_bearer_or_student_cookie_never_falls_back_to_admin_cookie(self) -> None:
        admin_tok, _ = create_admin_token()
        expired_stu = create_student_token("SV_FAIL_CLOSED", expire_hours=-1)
        tampered_bearer = "tampered.token.sig"

        # 1. Invalid Bearer + valid admin cookie -> 401
        req_bad_bearer = _make_starlette_request(
            headers=[
                (b"authorization", f"Bearer {tampered_bearer}".encode("latin-1")),
                (b"cookie", f"{ADMIN_COOKIE_NAME}={admin_tok}".encode("latin-1")),
            ]
        )
        with pytest.raises(Exception) as exc1:
            resolve_student_or_admin(req_bad_bearer, require_auth=False)
        assert getattr(exc1.value, "status_code", None) == 401

        # 2. Empty Bearer scheme + valid admin cookie -> 401
        req_empty_bearer = _make_starlette_request(
            headers=[
                (b"authorization", b"Bearer "),
                (b"cookie", f"{ADMIN_COOKIE_NAME}={admin_tok}".encode("latin-1")),
            ]
        )
        with pytest.raises(Exception) as exc_empty:
            resolve_student_or_admin(req_empty_bearer, require_auth=True)
        assert getattr(exc_empty.value, "status_code", None) == 401

        # 3. Expired/invalid student cookie + valid admin cookie -> 401
        req_bad_stu_cookie = _make_starlette_request(
            headers=[
                (
                    b"cookie",
                    f"{STUDENT_COOKIE_NAME}={expired_stu}; {ADMIN_COOKIE_NAME}={admin_tok}".encode("latin-1"),
                )
            ]
        )
        with pytest.raises(Exception) as exc2:
            resolve_student_or_admin(req_bad_stu_cookie, require_auth=False)
        assert getattr(exc2.value, "status_code", None) == 401

        # 4. Valid admin cookie alone (no Bearer, no student cookie) -> Admin allowed
        req_admin_only = _make_starlette_request(
            headers=[(b"cookie", f"{ADMIN_COOKIE_NAME}={admin_tok}".encode("latin-1"))]
        )
        sid, is_admin = resolve_student_or_admin(req_admin_only, require_auth=True)
        assert sid is None and is_admin is True

    def test_get_client_ip_respects_trust_proxy_headers_flag(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        req = _make_starlette_request(
            headers=[
                (b"x-forwarded-for", b"198.51.100.77, 10.0.0.1"),
                (b"x-real-ip", b"198.51.100.88"),
            ],
            client_host="127.0.0.10",
        )
        monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", False, raising=False)
        assert get_client_ip(req) == "127.0.0.10"

        monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True, raising=False)
        assert get_client_ip(req) == "198.51.100.77"


# ==============================================================================
# 3. /api/v1/voice/transcribe Auth, 15MB Limit & Rate Limit
# ==============================================================================


class TestVoiceTranscribeHardening:
    def test_voice_transcribe_auth_size_and_rate_limit(
        self,
        client: TestClient,
        admin_headers: Dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _fake_transcribe_audio(audio_bytes: bytes, mime_type: str = "audio/webm") -> str:
            return f"ok:{len(audio_bytes)}"

        monkeypatch.setattr(voice_service, "transcribe_audio", _fake_transcribe_audio)

        client.cookies.clear()
        # 1. Unauthenticated rejected 401 (even if caller tries ?require_auth=false)
        assert (
            client.post(
                "/api/v1/voice/transcribe",
                files={"audio": ("clip.webm", io.BytesIO(b"1234"), "audio/webm")},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/v1/voice/transcribe?require_auth=false",
                files={"audio": ("clip.webm", io.BytesIO(b"1234"), "audio/webm")},
            ).status_code
            == 401
        )

        # 2. Authenticated student and admin succeed
        stu_headers = make_student_headers("SV_VOICE_01")
        r_stu = client.post(
            "/api/v1/voice/transcribe",
            headers=stu_headers,
            files={"audio": ("clip.webm", io.BytesIO(b"audio-bytes-student"), "audio/webm")},
        )
        assert r_stu.status_code == 200
        assert r_stu.json()["text"] == "ok:19"

        r_adm = client.post(
            "/api/v1/voice/transcribe",
            headers=admin_headers,
            files={"audio": ("clip.webm", io.BytesIO(b"audio-bytes-admin"), "audio/webm")},
        )
        assert r_adm.status_code == 200

        # 3. File > 15 MB rejected with 413
        oversized = b"x" * (MAX_VOICE_FILE_SIZE_BYTES + 1)
        r_big = client.post(
            "/api/v1/voice/transcribe",
            headers=stu_headers,
            files={"audio": ("huge.webm", io.BytesIO(oversized), "audio/webm")},
        )
        assert r_big.status_code == 413

        # 4. Rate limit enforced at VOICE_RATE_LIMIT_MAX_REQUESTS + 1 -> 429
        # Already made 3 authenticated calls in this test function from same client_ip
        remaining = VOICE_RATE_LIMIT_MAX_REQUESTS - 3
        for _ in range(remaining):
            resp = client.post(
                "/api/v1/voice/transcribe",
                headers=stu_headers,
                files={"audio": ("clip.webm", io.BytesIO(b"a"), "audio/webm")},
            )
            assert resp.status_code == 200

        blocked = client.post(
            "/api/v1/voice/transcribe",
            headers=stu_headers,
            files={"audio": ("clip.webm", io.BytesIO(b"a"), "audio/webm")},
        )
        assert blocked.status_code == 429
        assert int(blocked.headers.get("retry-after", "0")) >= 1


# ==============================================================================
# 4. Safe 500 Error Masking & Strict import-json Validation
# ==============================================================================


class TestSafeErrorDetailAndImportJsonHardening:
    def test_safe_error_detail_hides_internal_exception_when_debug_false(
        self,
        client: TestClient,
        admin_headers: Dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        secret_err = RuntimeError("internal_secret_db_stack_token_XYZ")

        monkeypatch.setattr(settings, "DEBUG", False, raising=False)
        assert "internal_secret_db_stack_token_XYZ" not in safe_error_detail("Lỗi chung", secret_err)

        monkeypatch.setattr(settings, "DEBUG", True, raising=False)
        assert "internal_secret_db_stack_token_XYZ" in safe_error_detail("Lỗi chung", secret_err)

        # Endpoint checks with DEBUG=False across chat.py, document.py, voice.py
        monkeypatch.setattr(settings, "DEBUG", False, raising=False)

        async def _boom_stats(*args: Any, **kwargs: Any) -> Any:
            raise secret_err

        monkeypatch.setattr(chat_repo, "get_admin_stats", _boom_stats)
        r_chat = client.get("/api/v1/chat/admin-stats", headers=admin_headers)
        assert r_chat.status_code == 503
        assert "internal_secret_db_stack_token_XYZ" not in r_chat.text

        class _BoomColl:
            def aggregate(self, *args: Any, **kwargs: Any) -> Any:
                raise secret_err

        class _BoomVectorRepo:
            collection = _BoomColl()

            async def list_official_documents(self, *args: Any, **kwargs: Any) -> Any:
                raise secret_err

            async def list_documents(self, *args: Any, **kwargs: Any) -> Any:
                raise secret_err

        import app.api.v1.document as doc_api_mod

        monkeypatch.setattr(doc_api_mod, "vector_repo", _BoomVectorRepo())
        r_doc = client.get("/api/v1/documents/list?scope=official")
        assert r_doc.status_code == 500
        assert "internal_secret_db_stack_token_XYZ" not in r_doc.text

        async def _boom_voice(*args: Any, **kwargs: Any) -> Any:
            raise secret_err

        monkeypatch.setattr(voice_service, "synthesize_speech_info", _boom_voice)
        r_voice = client.get("/api/v1/voice/config")
        assert r_voice.status_code == 500
        assert "internal_secret_db_stack_token_XYZ" not in r_voice.text

    def test_import_json_enforces_2mb_limit_schema_and_token_student_id(
        self,
        client: TestClient,
        test_db: Any,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        owner_a = "SV_IMPORT_OWNER_A"
        victim_b = "SV_IMPORT_VICTIM_B"
        headers_a = make_student_headers(owner_a)
        client.cookies.clear()

        # 1. > 2 MB payload rejected 413
        huge_bytes = json.dumps(
            {
                "sessions": [{"session_id": "s1", "title": "x"}],
                "messages": [{"session_id": "s1", "role": "user", "content": "a" * (2 * 1024 * 1024 + 512)}],
            }
        ).encode("utf-8")
        r_413 = client.post(
            "/api/v1/chat/sessions/import-json",
            headers={**headers_a, "Content-Type": "application/json"},
            content=huge_bytes,
        )
        assert r_413.status_code == 413

        # 2. > 500 messages rejected 400
        too_many = {
            "sessions": [{"session_id": "s1", "title": "ok"}],
            "messages": [{"session_id": "s1", "role": "user", "content": "hi"} for _ in range(501)],
        }
        assert client.post("/api/v1/chat/sessions/import-json", headers=headers_a, json=too_many).status_code == 400

        # 3. Invalid role rejected 400
        bad_role = {
            "sessions": [{"session_id": "s1", "title": "ok"}],
            "messages": [{"session_id": "s1", "role": "system", "content": "pwn"}],
        }
        assert client.post("/api/v1/chat/sessions/import-json", headers=headers_a, json=bad_role).status_code == 400

        # 4. Content > 20,000 chars rejected 400
        bad_len = {
            "sessions": [{"session_id": "s1", "title": "ok"}],
            "messages": [{"session_id": "s1", "role": "user", "content": "x" * 20001}],
        }
        assert client.post("/api/v1/chat/sessions/import-json", headers=headers_a, json=bad_len).status_code == 400

        # 5. Spoofed student_id in payload is ignored; persisted under authenticated student_id (owner_a)
        test_sess = "sess_imp_bound_to_token_01"
        test_db["chat_sessions"].delete_many({"session_id": test_sess})
        test_db["chat_histories"].delete_many({"session_id": test_sess})
        try:
            spoof_payload = {
                "student_id": victim_b,
                "sessions": [{"session_id": test_sess, "title": "My Backup", "student_id": victim_b}],
                "messages": [
                    {"session_id": test_sess, "role": "user", "content": "Học phí kỳ này", "student_id": victim_b}
                ],
            }
            r_ok = client.post("/api/v1/chat/sessions/import-json", headers=headers_a, json=spoof_payload)
            assert r_ok.status_code == 200, r_ok.text

            sess_doc = test_db["chat_sessions"].find_one({"session_id": test_sess})
            msg_doc = test_db["chat_histories"].find_one({"session_id": test_sess})
            assert sess_doc is not None and sess_doc["student_id"] == owner_a
            assert msg_doc is not None and msg_doc["student_id"] == owner_a
        finally:
            test_db["chat_sessions"].delete_many({"session_id": test_sess})
            test_db["chat_histories"].delete_many({"session_id": test_sess})


# ==============================================================================
# 5. Sync Script Allowlist Hygiene
# ==============================================================================


class TestRepoSyncAllowlist:
    def test_sync_script_excludes_vpp_bak_and_allows_source_extensions(self) -> None:
        script_path = PROJECT_ROOT / "scripts" / "dev" / "update_map_and_allcode.py"
        spec = importlib.util.spec_from_file_location("update_map_and_allcode", script_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        assert mod.is_allowed_source_file("untitled.vpp") is False
        assert mod.is_allowed_source_file("untitled.vpp.bak_000f") is False
        assert mod.is_allowed_source_file(".env.example") is True
        assert mod.is_allowed_source_file(".gitignore") is True
        assert mod.is_allowed_source_file("main.py") is True

        collected = mod.collect_project_files()
        assert not any(".vpp" in path or ".bak_" in path for path in collected)
        assert ".gitignore" in collected
        assert "backend/.env" not in collected

    def test_compact_export_excludes_tests_samples_diagrams_and_gitkeep(self) -> None:
        gitignore_lines = {
            line.strip()
            for line in (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        assert "allcode_compact.txt" in gitignore_lines
        assert "map_compact.txt" in gitignore_lines

        script_path = PROJECT_ROOT / "scripts" / "dev" / "update_map_and_allcode.py"
        spec = importlib.util.spec_from_file_location("update_map_and_allcode_compact", script_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        assert "map_compact.txt" in mod.IGNORED_FILES
        assert "allcode_compact.txt" in mod.IGNORED_FILES

        full_files = mod.collect_project_files()
        compact_files = mod.collect_project_files(compact=True)

        assert len(compact_files) < len(full_files)
        assert "backend/app/main.py" in compact_files
        assert "README.md" in compact_files
        assert "backend/.env" not in compact_files
        assert "map_compact.txt" not in compact_files
        assert "allcode_compact.txt" not in compact_files
        assert not any(p.startswith("backend/tests/") for p in compact_files)
        assert not any(p.startswith("backend/data_sample/") for p in compact_files)
        assert not any(p.startswith("docs/diagrams/") for p in compact_files)
        assert not any(p.endswith(".gitkeep") for p in compact_files)
