"""Regression tests for local performance patch (offloading PBKDF2, OCR, Pillow, file I/O, and read-only list_sessions)."""
from __future__ import annotations

import asyncio
import inspect
import io
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from PIL import Image

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.core.security import hash_student_pin, verify_student_pin  # noqa: E402
from app.db.repositories.chat_repo import chat_repo  # noqa: E402
from app.services.ocr_service import ocr_service  # noqa: E402
from app.services.rag.embedding import embedding_service  # noqa: E402
from app.utils.file_handler import save_temp_file  # noqa: E402
from conftest import TEST_DB_NAME, TEST_STUDENT_DEFAULT_PIN, make_student_headers  # noqa: E402

ALLOWED_COLLECTIONS = {
    "document_chunks",
    "student_chunks",
    "chat_histories",
    "chat_sessions",
    "students",
    "system_configs",
}


# ==============================================================================
# 1. list_sessions() Read-Only Guarantee & Scoped cleanup_duplicate_generic_sessions
# ==============================================================================


class TestListSessionsReadOnlyAndScopedCleanup:
    async def test_list_sessions_is_strictly_readonly_and_does_not_call_cleanup(
        self,
        client: TestClient,
        test_db: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        sv_a = "PERF_SV_A"
        sv_b = "PERF_SV_B"
        sess_a = "sess_perf_generic_a"
        sess_b = "sess_perf_generic_b"
        now = datetime.now(timezone.utc)

        test_db["chat_sessions"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})
        test_db["chat_histories"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})

        try:
            test_db["chat_sessions"].insert_many(
                [
                    {
                        "session_id": sess_a,
                        "student_id": sv_a,
                        "title": "Trong tài liệu quy chế này",
                        "is_pinned": False,
                        "is_deleted": False,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "session_id": sess_b,
                        "student_id": sv_b,
                        "title": "Tài liệu trên có điểm chuẩn bao nhiêu",
                        "is_pinned": False,
                        "is_deleted": False,
                        "created_at": now,
                        "updated_at": now,
                    },
                ]
            )

            async def _forbid_cleanup(*args: Any, **kwargs: Any) -> int:
                raise AssertionError("cleanup_duplicate_generic_sessions must NOT be called inside list_sessions()")

            monkeypatch.setattr(chat_repo, "cleanup_duplicate_generic_sessions", _forbid_cleanup)

            # 1a. Direct repository read must not trigger cleanup or mutate documents
            sessions_a = await chat_repo.list_sessions(student_id=sv_a, status="active")
            assert any(s.session_id == sess_a for s in sessions_a)

            # 1b. HTTP GET /api/v1/chat/sessions must succeed strictly read-only
            client.cookies.clear()
            resp = client.get(
                "/api/v1/chat/sessions?status=active",
                headers=make_student_headers(sv_a),
            )
            assert resp.status_code == 200, resp.text
            returned_ids = [item["session_id"] for item in resp.json().get("sessions", [])]
            assert sess_a in returned_ids

            # Verify zero write/delete side-effects in MongoDB
            db_a = test_db["chat_sessions"].find_one({"session_id": sess_a})
            db_b = test_db["chat_sessions"].find_one({"session_id": sess_b})
            assert db_a is not None and db_a.get("is_deleted") is False
            assert db_b is not None and db_b.get("is_deleted") is False
        finally:
            test_db["chat_sessions"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})
            test_db["chat_histories"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})

    async def test_cleanup_duplicate_generic_sessions_scopes_by_student_id(
        self,
        test_db: Any,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        sv_a = "PERF_SCOPE_A"
        sv_b = "PERF_SCOPE_B"
        sess_a = "sess_scope_generic_a"
        sess_b = "sess_scope_generic_b"
        now = datetime.now(timezone.utc)

        test_db["chat_sessions"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})
        test_db["chat_histories"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})

        try:
            test_db["chat_sessions"].insert_many(
                [
                    {
                        "session_id": sess_a,
                        "student_id": sv_a,
                        "title": "Trong tài liệu đào tạo",
                        "is_pinned": False,
                        "is_deleted": False,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "session_id": sess_b,
                        "student_id": sv_b,
                        "title": "Tài liệu trên ghi gì",
                        "is_pinned": False,
                        "is_deleted": False,
                        "created_at": now,
                        "updated_at": now,
                    },
                ]
            )

            # Scoped cleanup for sv_a must only touch sv_a's generic orphan session
            moved_a = await chat_repo.cleanup_duplicate_generic_sessions(student_id=sv_a)
            assert moved_a == 1

            db_a = test_db["chat_sessions"].find_one({"session_id": sess_a})
            db_b = test_db["chat_sessions"].find_one({"session_id": sess_b})
            assert db_a is not None and db_a.get("is_deleted") is True
            assert db_b is not None and db_b.get("is_deleted") is False

            # Zero-arg cleanup remains compatible with app startup hook
            moved_rest = await chat_repo.cleanup_duplicate_generic_sessions()
            assert moved_rest >= 1
            db_b_after = test_db["chat_sessions"].find_one({"session_id": sess_b})
            assert db_b_after is not None and db_b_after.get("is_deleted") is True
        finally:
            test_db["chat_sessions"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})
            test_db["chat_histories"].delete_many({"session_id": {"$in": [sess_a, sess_b]}})


# ==============================================================================
# 2. PBKDF2 PIN Hashing/Verification via asyncio.to_thread
# ==============================================================================


class TestPBKDF2OffloadedToThread:
    def test_security_pin_helpers_stay_sync_and_login_offloads_to_thread(
        self,
        client: TestClient,
        test_db: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        # Signature compatibility: security helpers remain synchronous functions
        assert inspect.iscoroutinefunction(hash_student_pin) is False
        assert inspect.iscoroutinefunction(verify_student_pin) is False
        hashed = hash_student_pin("123456")
        assert hashed.startswith("pbkdf2_sha256$")
        assert verify_student_pin("123456", hashed) is True
        assert verify_student_pin("000000", hashed) is False

        sid = "PERF_AUTH_01"
        test_db["students"].delete_many({"student_id": sid})

        called_funcs: List[str] = []
        orig_to_thread = asyncio.to_thread

        async def _spy_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
            called_funcs.append(getattr(func, "__name__", repr(func)))
            return await orig_to_thread(func, *args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", _spy_to_thread)

        try:
            client.cookies.clear()
            # 1. Auto-provisioning login invokes hash_student_pin inside asyncio.to_thread
            resp_prov = client.post(
                "/api/v1/auth/student/login",
                json={"student_id": sid, "pin": TEST_STUDENT_DEFAULT_PIN},
            )
            assert resp_prov.status_code == 200, resp_prov.text
            assert "hash_student_pin" in called_funcs

            # 2. Subsequent valid login invokes verify_student_pin inside asyncio.to_thread
            called_funcs.clear()
            client.cookies.clear()
            resp_ok = client.post(
                "/api/v1/auth/student/login",
                json={"student_id": sid, "pin": TEST_STUDENT_DEFAULT_PIN},
            )
            assert resp_ok.status_code == 200, resp_ok.text
            assert "verify_student_pin" in called_funcs

            # 3. Invalid PIN login also verifies via asyncio.to_thread and returns 401
            called_funcs.clear()
            client.cookies.clear()
            resp_bad = client.post(
                "/api/v1/auth/student/login",
                json={"student_id": sid, "pin": "999999"},
            )
            assert resp_bad.status_code == 401
            assert "verify_student_pin" in called_funcs
        finally:
            test_db["students"].delete_many({"student_id": sid})


# ==============================================================================
# 3. Document Upload, Camera Scan Pillow/OCR & File I/O via asyncio.to_thread
# ==============================================================================


class TestDocumentOCRAndFileIOOffloadedToThread:
    def test_upload_and_scan_camera_offload_heavy_ops_via_to_thread(
        self,
        client: TestClient,
        test_db: Any,
        test_storage_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        sid = "PERF_DOC_01"
        created_doc_ids: List[str] = []

        async def _fake_embeddings(texts: List[str]) -> List[List[float]]:
            return [[0.01] * settings.EMBEDDING_DIMENSION for _ in texts]

        def fake_extract_text_from_image(image_path: Path) -> str:
            assert image_path.exists()
            return "Điều 12. Sinh viên đạt từ 14 tín chỉ trở lên mỗi học kỳ được xét học bổng khuyến khích."

        monkeypatch.setattr(embedding_service, "get_embeddings", _fake_embeddings)
        monkeypatch.setattr(ocr_service, "extract_text_from_image", fake_extract_text_from_image)

        called_funcs: List[str] = []
        orig_to_thread = asyncio.to_thread

        async def _spy_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
            called_funcs.append(getattr(func, "__name__", repr(func)))
            return await orig_to_thread(func, *args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", _spy_to_thread)

        try:
            headers = make_student_headers(sid)

            # 1. Text upload offloads file I/O, text extraction, splitting, copy, cleanup
            client.cookies.clear()
            txt_content = "Điều 1. Quy định đăng ký học phần cho sinh viên chính quy NTU."
            resp_txt = client.post(
                "/api/v1/documents/upload",
                headers=headers,
                files={"file": ("perf_notes.txt", io.BytesIO(txt_content.encode("utf-8")), "text/plain")},
                data={"title": "Ghi chú đăng ký học phần", "student_id": sid, "scope": "student"},
            )
            assert resp_txt.status_code == 200, resp_txt.text
            doc_id_txt = resp_txt.json()["doc_id"]
            created_doc_ids.append(doc_id_txt)

            assert "ensure_temp_dir" in called_funcs
            assert "self_extract_textual_data" in called_funcs
            assert "split_document" in called_funcs
            assert "copy2" in called_funcs
            assert "delete_file" in called_funcs

            # 2. Camera scan offloads Pillow preprocessing, OCR, splitting, copy, cleanup
            called_funcs.clear()
            img_buf = io.BytesIO()
            Image.new("RGB", (48, 48), color=(245, 245, 245)).save(img_buf, format="PNG")
            img_buf.seek(0)

            client.cookies.clear()
            resp_cam = client.post(
                "/api/v1/documents/scan-camera",
                headers=headers,
                files={"file": ("camera_capture.png", img_buf, "image/png")},
                data={"title": "Ảnh chụp quy chế học bổng", "student_id": sid, "scope": "student"},
            )
            assert resp_cam.status_code == 200, resp_cam.text
            doc_id_cam = resp_cam.json()["doc_id"]
            created_doc_ids.append(doc_id_cam)

            assert "_preprocess_camera_image" in called_funcs
            assert "fake_extract_text_from_image" in called_funcs
            assert "split_document" in called_funcs
            assert "copy2" in called_funcs
            assert "delete_file" in called_funcs

            # Strict constitution check: exactly allowed collections
            assert set(test_db.list_collection_names()).issubset(ALLOWED_COLLECTIONS)
        finally:
            if created_doc_ids:
                test_db["student_chunks"].delete_many({"metadata.doc_id": {"$in": created_doc_ids}})
                for item in test_storage_dir.iterdir():
                    if item.is_file() and item.stem in created_doc_ids:
                        item.unlink(missing_ok=True)

    async def test_save_temp_file_overflow_closes_before_unlink_cleanly(self) -> None:
        upload = UploadFile(
            file=io.BytesIO(b"A" * 2048),
            filename="oversize_test.txt",
        )
        with pytest.raises(HTTPException) as exc_info:
            await save_temp_file(upload, max_bytes=512)
        assert exc_info.value.status_code == 413
