"""Comprehensive tests for Student Signed Token (HMAC-SHA256) auth, anti-IDOR, and HITL approvals."""
from __future__ import annotations

import io
import json
import logging
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from google.genai import types

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.core.key_manager import key_manager  # noqa: E402
from app.core.security import (  # noqa: E402
    ADMIN_COOKIE_NAME,
    STUDENT_COOKIE_NAME,
    SlidingWindowRateLimiter,
    create_admin_token,
    create_student_token,
    get_admin_token_secret,
    get_cors_allowed_origins,
    get_student_token_secret,
    resolve_student_or_admin,
    verify_admin_token,
    verify_student_pin,
    verify_student_token,
)
from app.api.v1.auth import (  # noqa: E402
    LOGIN_RATE_LIMIT_MAX_FAILURES,
    login_rate_limiter,
    reset_login_rate_limiter,
)
from app.db.repositories.chat_repo import chat_repo  # noqa: E402
from app.services.agent.tools import ToolContext, dispatch_tool, get_gemini_tools  # noqa: E402
from app.services.llm.llm import GeminiLLM  # noqa: E402
from conftest import TEST_ADMIN_PIN, TEST_DB_NAME, TEST_STUDENT_DEFAULT_PIN, make_student_headers  # noqa: E402


def _flip_last_char(token: str) -> str:
    """Return a tampered copy of token with 1 character altered in the signature."""
    last = token[-1]
    replacement = "A" if last != "A" else "B"
    return token[:-1] + replacement


def _upload_student_doc(
    client: TestClient,
    student_id: str,
    title: str = "Bảng điểm cá nhân",
    content: str = "MSSV mẫu. GPA: 3.45.",
) -> str:
    """Upload a student-scoped text document with a valid signed Bearer token."""
    client.cookies.clear()
    resp = client.post(
        "/api/v1/documents/upload",
        headers=make_student_headers(student_id),
        files={"file": (f"{student_id}.txt", io.BytesIO(content.encode("utf-8")), "text/plain")},
        data={"title": title, "student_id": student_id, "scope": "student"},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["doc_id"])


# ==============================================================================
# 1. Student Login, PBKDF2 PIN Hashing, Token Tampering & Expiry Tests
# ==============================================================================


class TestStudentSignedTokenAuth:
    def test_student_login_provision_wrong_pin_me_logout_and_no_pin_hash_leak(
        self,
        client: TestClient,
        admin_headers: Dict[str, str],
        test_db: Any,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        sid = "22119001"
        test_db["students"].delete_many({"student_id": sid})
        client.cookies.clear()

        # Wrong PIN on auto-provision must fail 401 and must NOT create account
        bad_resp = client.post(
            "/api/v1/auth/student/login",
            json={"student_id": sid, "pin": "WRONG_PIN"},
        )
        assert bad_resp.status_code == 401
        assert test_db["students"].find_one({"student_id": sid}) is None

        # Valid default demo PIN provisions account, stores PBKDF2 pin_hash, mints cookie + token
        ok_resp = client.post(
            "/api/v1/auth/student/login",
            json={
                "student_id": sid,
                "pin": TEST_STUDENT_DEFAULT_PIN,
                "full_name": "Nguyễn Thị Auth",
                "faculty": "Công nghệ Thông tin",
            },
        )
        assert ok_resp.status_code == 200, ok_resp.text
        body = ok_resp.json()
        assert body["authenticated"] is True
        assert body["student_id"] == sid
        assert body["role"] == "student"
        token = body["access_token"]
        assert token
        assert STUDENT_COOKIE_NAME in ok_resp.cookies
        assert "pin_hash" not in body.get("student", {})
        assert "pin_hash" not in ok_resp.text

        db_student = test_db["students"].find_one({"student_id": sid})
        assert db_student is not None
        assert db_student["role"] == "student"
        assert str(db_student["pin_hash"]).startswith("pbkdf2_sha256$")
        assert verify_student_pin(TEST_STUDENT_DEFAULT_PIN, db_student["pin_hash"]) is True

        # Admin overview details must NEVER expose pin_hash
        overview_resp = client.get("/api/v1/chat/admin-overview-details", headers=admin_headers)
        assert overview_resp.status_code == 200
        assert "pin_hash" not in overview_resp.text

        # Cookie auth works for /student/me without Bearer header
        me_cookie = client.get("/api/v1/auth/student/me")
        assert me_cookie.status_code == 200
        me_data = me_cookie.json()
        assert me_data["authenticated"] is True
        assert me_data["student_id"] == sid
        assert "pin_hash" not in (me_data.get("student") or {})

        # Wrong PIN on existing provisioned account fails 401
        bad_existing = client.post(
            "/api/v1/auth/student/login",
            json={"student_id": sid, "pin": "000000"},
        )
        assert bad_existing.status_code == 401

        # Logout clears HttpOnly cookie
        logout_resp = client.post("/api/v1/auth/student/logout")
        assert logout_resp.status_code == 200
        assert client.get("/api/v1/auth/student/me").status_code == 401

        test_db["students"].delete_many({"student_id": sid})

    def test_tampered_expired_and_wrong_role_tokens_rejected_401(
        self,
        client: TestClient,
    ) -> None:
        token = create_student_token("SV_TAMPER_01")
        decoded = verify_student_token(token)
        assert decoded is not None and decoded["sub"] == "SV_TAMPER_01"

        # 1. Flip 1 char in signature
        tampered_sig = _flip_last_char(token)
        assert verify_student_token(tampered_sig) is None

        # 2. Flip 1 char inside payload before '.'
        payload_part, sig_part = token.split(".")
        tampered_payload = f"{_flip_last_char(payload_part)}.{sig_part}"
        assert verify_student_token(tampered_payload) is None

        # 3. Expired token (-1 hour)
        expired_token = create_student_token("SV_EXPIRED", expire_hours=-1)
        assert verify_student_token(expired_token) is None

        # 4. Admin token rejected when checked as student token
        admin_token, _ = create_admin_token()
        assert verify_student_token(admin_token) is None

        client.cookies.clear()
        for bad_tok in (tampered_sig, tampered_payload, expired_token, "invalid.token"):
            headers = {"Authorization": f"Bearer {bad_tok}"}
            assert client.get("/api/v1/auth/student/me", headers=headers).status_code == 401
            assert client.get("/api/v1/chat/sessions", headers=headers).status_code == 401


# ==============================================================================
# 2. Anti-IDOR Enforcement Across Student Endpoints (401 & 403)
# ==============================================================================


class TestStudentEndpointAntiIDOR:
    def test_unauthenticated_protected_student_endpoints_return_401(
        self,
        client: TestClient,
    ) -> None:
        doc_id = _upload_student_doc(client, student_id="SV_AUTH_CHECK_A")
        client.cookies.clear()

        assert client.get("/api/v1/chat/sessions").status_code == 401
        assert client.get("/api/v1/chat/sessions?student_id=SV_AUTH_CHECK_A").status_code == 401
        assert client.get(f"/api/v1/documents/{doc_id}/detail").status_code == 401
        assert client.get(f"/api/v1/documents/{doc_id}/file").status_code == 401
        assert client.get("/api/v1/documents/student").status_code == 401
        assert client.get("/api/v1/documents/list", params={"scope": "student"}).status_code == 401

        raw_msg = client.post(
            "/api/v1/chat/message",
            json={
                "session_id": "temp_spoof_raw_sid",
                "student_id": "SV_AUTH_CHECK_A",
                "question": "Xin chào",
            },
        )
        assert raw_msg.status_code == 401

        raw_upload = client.post(
            "/api/v1/documents/upload",
            files={"file": ("spoof.txt", io.BytesIO(b"spoof content"), "text/plain")},
            data={"title": "Spoof", "student_id": "SV_AUTH_CHECK_A", "scope": "student"},
        )
        assert raw_upload.status_code == 401

    def test_student_a_spoofing_student_b_mssv_blocked_403(
        self,
        client: TestClient,
        test_db: Any,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(key_manager, "_keys", [])
        doc_a = _upload_student_doc(client, student_id="SV_IDOR_A", content="GPA của A là 3.65.")
        doc_b = _upload_student_doc(client, student_id="SV_IDOR_B", content="Tài liệu mật của B.")

        # Login via real endpoint as Student A
        client.cookies.clear()
        login_a = client.post(
            "/api/v1/auth/student/login",
            json={"student_id": "SV_IDOR_A", "pin": TEST_STUDENT_DEFAULT_PIN},
        )
        assert login_a.status_code == 200
        headers_a = {"Authorization": f"Bearer {login_a.json()['access_token']}"}

        # Spoofing SV_IDOR_B via body, query, or form with Student A's valid token -> 403 everywhere
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert client.post(
                "/api/v1/chat/message",
                headers=headers_a,
                json={"session_id": "temp_spoof_msg", "student_id": "SV_IDOR_B", "question": "Học bổng"},
            ).status_code == 403

            assert client.post(
                "/api/v1/chat/stream",
                headers=headers_a,
                json={"session_id": "temp_spoof_stream", "student_id": "SV_IDOR_B", "question": "Học bổng"},
            ).status_code == 403

            assert client.get(
                "/api/v1/chat/sessions",
                headers=headers_a,
                params={"student_id": "SV_IDOR_B"},
            ).status_code == 403

            assert client.get(
                "/api/v1/documents/student",
                headers=headers_a,
                params={"student_id": "SV_IDOR_B"},
            ).status_code == 403

            assert client.get(
                f"/api/v1/documents/{doc_a}/detail",
                headers=headers_a,
                params={"student_id": "SV_IDOR_B"},
            ).status_code == 403

            assert client.post(
                "/api/v1/documents/upload",
                headers=headers_a,
                files={"file": ("spoof.txt", io.BytesIO(b"hello"), "text/plain")},
                data={"title": "Spoofed B", "student_id": "SV_IDOR_B", "scope": "student"},
            ).status_code == 403

        assert any(getattr(rec, "stage", None) == "authz" for rec in caplog.records)

        # Student A using own token to inspect doc_b directly -> 403 Forbidden
        assert client.get(f"/api/v1/documents/{doc_b}/detail", headers=headers_a).status_code == 403
        assert client.get(f"/api/v1/documents/{doc_b}/file", headers=headers_a).status_code == 403

        # Student A reading own documents succeeds cleanly and only includes A's doc
        own_docs = client.get("/api/v1/documents/student", headers=headers_a)
        assert own_docs.status_code == 200
        returned_ids = {d["doc_id"] for d in own_docs.json()}
        assert doc_a in returned_ids
        assert doc_b not in returned_ids

        # Cleanup
        test_db[settings.STUDENT_VECTOR_COLLECTION].delete_many({"metadata.doc_id": {"$in": [doc_a, doc_b]}})
        test_db["students"].delete_many({"student_id": {"$in": ["SV_IDOR_A", "SV_IDOR_B"]}})


# ==============================================================================
# 3. Human-in-the-Loop (HITL) Approval Workflow & Exact 6 Collections Check
# ==============================================================================


class TestHitlApprovalWorkflow:
    async def test_hitl_agent_tool_creation_rbac_approval_and_six_collections(
        self,
        client: TestClient,
        test_db: Any,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        test_db["system_configs"].delete_many({"kind": "hitl_approval_request"})
        test_db["students"].delete_many({"student_id": "SV_HITL_01"})

        # 1. Verify schema registration hides student_id / is_admin / status / ctx
        declarations = [
            d
            for t in get_gemini_tools()
            for d in (t.function_declarations or [])
            if d.name == "gui_yeu_cau_giao_vu"
        ]
        assert len(declarations) == 1
        schema_json = json.dumps(declarations[0].model_dump(mode="json").get("parameters") or {}, ensure_ascii=False).lower()
        for forbidden in ("student_id", "is_admin", "status", "session_id", "request_id"):
            assert forbidden not in schema_json
        assert not re.search(r"\bctx\b", schema_json)

        # 2. Anonymous context cannot create HITL request
        anon_res = await dispatch_tool(
            "gui_yeu_cau_giao_vu",
            {"action_type": "phuc_khao", "summary": "Phúc khảo môn Toán rời rạc"},
            ToolContext(student_id=None, is_admin=False),
        )
        assert anon_res["ok"] is False

        # 3. Authenticated Student submits two requests via Tool + mocked Gemini Function Calling
        stu_headers = make_student_headers("SV_HITL_01")
        caplog.clear()
        with caplog.at_level(logging.INFO):
            res_1 = await dispatch_tool(
                "gui_yeu_cau_giao_vu",
                {
                    "action_type": "phuc_khao",
                    "summary": "Xin phúc khảo bài thi môn Cấu trúc dữ liệu & Giải thuật",
                    "details": "HK1 2026-2027, mã HP IT203, điểm công bố 5.0.",
                },
                ToolContext(student_id="SV_HITL_01", session_id="sess_hitl_1", is_admin=False),
            )
        assert res_1["ok"] is True
        req_id_1 = res_1["data"]["request_id"]
        assert res_1["data"]["status"] == "pending_approval"
        assert res_1["data"]["student_id"] == "SV_HITL_01"
        assert any(getattr(rec, "stage", None) == "tool_call" for rec in caplog.records)

        # Second HITL insert via GeminiLLM Function Calling confirms unique config_id in system_configs
        async def _fake_generate_content(**kwargs: Any) -> types.GenerateContentResponse:
            contents = kwargs.get("contents") or []
            has_func_resp = any(
                getattr(p, "function_response", None) is not None
                for item in contents
                for p in (getattr(item, "parts", None) or [])
            )
            if not has_func_resp:
                return types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(
                                role="model",
                                parts=[
                                    types.Part.from_function_call(
                                        name="gui_yeu_cau_giao_vu",
                                        args={
                                            "action_type": "cap_bang_diem",
                                            "summary": "Xin cấp 02 bản sao bảng điểm tiếng Việt",
                                            "details": "Bổ sung hồ sơ thực tập.",
                                        },
                                    )
                                ],
                            )
                        )
                    ]
                )
            return types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(
                            role="model",
                            parts=[types.Part.from_text(text="Yêu cầu cấp bảng điểm đã chuyển Giáo vụ chờ duyệt.")],
                        )
                    )
                ]
            )

        fake_client = type(
            "FakeClient",
            (),
            {"aio": type("FakeAio", (), {"models": type("FakeModels", (), {"generate_content": staticmethod(_fake_generate_content)})()})()},
        )()
        monkeypatch.setattr(key_manager, "_keys", ["AIza_FAKE_HITL_KEY"])
        monkeypatch.setattr(key_manager, "_cooldowns", {})
        monkeypatch.setattr(key_manager, "get_client", lambda api_key=None: fake_client)

        llm = GeminiLLM(model="gemini-2.5-flash")
        llm_answer = await llm.generate_answer(
            prompt="Em muốn xin cấp 2 bản sao bảng điểm tiếng Việt gửi Phòng Giáo vụ.",
            context="",
            tool_context=ToolContext(student_id="SV_HITL_01", session_id="sess_hitl_2", is_admin=False),
        )
        assert "duyệt" in llm_answer.lower()

        # Verify exact 6 collections in MongoDB and pending_approval stored inside system_configs
        colls = set(test_db.list_collection_names())
        assert colls == {
            settings.VECTOR_COLLECTION,
            settings.STUDENT_VECTOR_COLLECTION,
            settings.CHAT_COLLECTION,
            "chat_sessions",
            "students",
            "system_configs",
        }
        stored_docs = list(test_db["system_configs"].find({"kind": "hitl_approval_request"}))
        assert len(stored_docs) == 2
        req_id_2 = next(d["request_id"] for d in stored_docs if d["request_id"] != req_id_1)

        # 4. Student cannot list or self-approve HITL requests (401/403)
        client.cookies.clear()
        assert client.get("/api/v1/admin/approvals", headers=stu_headers).status_code in (401, 403)
        assert client.post(
            f"/api/v1/admin/approvals/{req_id_1}/decision",
            headers=stu_headers,
            json={"decision": "approved", "review_note": "Tự duyệt"},
        ).status_code in (401, 403)

        # 5. Admin logs in via PIN and reviews requests
        admin_login_resp = client.post("/api/v1/auth/admin-login", json={"pin": TEST_ADMIN_PIN})
        assert admin_login_resp.status_code == 200
        fresh_admin_headers = {"Authorization": f"Bearer {admin_login_resp.json()['access_token']}"}
        client.cookies.clear()

        list_resp = client.get("/api/v1/admin/approvals", headers=fresh_admin_headers)
        assert list_resp.status_code == 200
        list_body = list_resp.json()
        assert list_body["pending_count"] == 2
        assert {item["request_id"] for item in list_body["items"]} >= {req_id_1, req_id_2}

        # Approve req_id_1
        approve_resp = client.post(
            f"/api/v1/admin/approvals/{req_id_1}/decision",
            headers=fresh_admin_headers,
            json={"decision": "approved", "review_note": "Đủ điều kiện phúc khảo"},
        )
        assert approve_resp.status_code == 200
        approved_item = approve_resp.json()["approval"]
        assert approved_item["status"] == "approved"
        assert approved_item["reviewed_by"] == "ntu_admin"
        assert approved_item["review_note"] == "Đủ điều kiện phúc khảo"
        assert approved_item["reviewed_at"]

        # Finalized request cannot be decided a second time -> 409 Conflict
        re_decide_resp = client.post(
            f"/api/v1/admin/approvals/{req_id_1}/decision",
            headers=fresh_admin_headers,
            json={"decision": "rejected", "review_note": "Đổi ý"},
        )
        assert re_decide_resp.status_code == 409

        # Reject req_id_2
        reject_resp = client.post(
            f"/api/v1/admin/approvals/{req_id_2}/decision",
            headers=fresh_admin_headers,
            json={"decision": "rejected", "review_note": "Thiếu biên lai lệ phí"},
        )
        assert reject_resp.status_code == 200
        assert reject_resp.json()["approval"]["status"] == "rejected"

        # Cleanup
        test_db["system_configs"].delete_many({"kind": "hitl_approval_request"})


# ==============================================================================
# 4. Regression Tests for Anti-IDOR Bypass Fixes
# ==============================================================================


class TestAntiIdorBypassFixes:
    async def test_anonymous_guest_cannot_inject_message_or_stream_into_student_session(
        self,
        client: TestClient,
        test_db: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        victim_sid = "SV_BYPASS_B"
        sess_b = "sess_bypass_guest_b_01"

        test_db["chat_histories"].delete_many({"session_id": sess_b})
        test_db["chat_sessions"].delete_many({"session_id": sess_b})

        try:
            ok_seed = await chat_repo.save_message(
                session_id=sess_b,
                role="user",
                content="Câu hỏi riêng tư ban đầu của SV B",
                student_id=victim_sid,
            )
            assert ok_seed is True
            assert test_db["chat_histories"].count_documents({"session_id": sess_b}) == 1

            client.cookies.clear()
            caplog.clear()
            with caplog.at_level(logging.INFO):
                msg_resp = client.post(
                    "/api/v1/chat/message",
                    json={
                        "session_id": sess_b,
                        "student_id": None,
                        "question": "Chèn tin nhắn ẩn danh vào phiên SV B",
                    },
                )
                stream_resp = client.post(
                    "/api/v1/chat/stream",
                    json={
                        "session_id": sess_b,
                        "student_id": None,
                        "question": "Chèn stream ẩn danh vào phiên SV B",
                    },
                )

            assert msg_resp.status_code == 403
            assert stream_resp.status_code == 403
            assert any(
                getattr(rec, "stage", None) == "authz"
                and getattr(rec, "event", None) == "authz_session_hijack_denied"
                for rec in caplog.records
            )
            assert test_db["chat_histories"].count_documents({"session_id": sess_b}) == 1
        finally:
            test_db["chat_histories"].delete_many({"session_id": sess_b})
            test_db["chat_sessions"].delete_many({"session_id": sess_b})

    async def test_save_message_defense_in_depth_rejects_anonymous_and_cross_student(
        self,
        test_db: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        victim_sid = "SV_BYPASS_SAVE_B"
        attacker_sid = "SV_BYPASS_SAVE_A"
        sess_b = "sess_bypass_save_b_01"

        test_db["chat_histories"].delete_many({"session_id": sess_b})
        test_db["chat_sessions"].delete_many({"session_id": sess_b})

        try:
            assert (
                await chat_repo.save_message(
                    session_id=sess_b,
                    role="user",
                    content="Tin nhắn hợp lệ của SV B",
                    student_id=victim_sid,
                )
                is True
            )

            caplog.clear()
            with caplog.at_level(logging.INFO):
                anon_saved = await chat_repo.save_message(
                    session_id=sess_b,
                    role="user",
                    content="Cố ghi tin nhắn ẩn danh",
                    student_id=None,
                )
                cross_saved = await chat_repo.save_message(
                    session_id=sess_b,
                    role="user",
                    content="Cố ghi tin nhắn chéo sinh viên",
                    student_id=attacker_sid,
                )

            assert anon_saved is False
            assert cross_saved is False
            assert any(
                getattr(rec, "stage", None) == "authz"
                and getattr(rec, "event", None) == "authz_save_message_denied"
                for rec in caplog.records
            )
            assert test_db["chat_histories"].count_documents({"session_id": sess_b}) == 1
            sess_doc = test_db["chat_sessions"].find_one({"session_id": sess_b})
            assert sess_doc is not None and sess_doc["student_id"] == victim_sid

            # Owner can still persist cleanly
            assert (
                await chat_repo.save_message(
                    session_id=sess_b,
                    role="assistant",
                    content="Phản hồi hợp lệ cho SV B",
                    student_id=victim_sid,
                )
                is True
            )
            assert test_db["chat_histories"].count_documents({"session_id": sess_b}) == 2
        finally:
            test_db["chat_histories"].delete_many({"session_id": sess_b})
            test_db["chat_sessions"].delete_many({"session_id": sess_b})

    async def test_import_json_cannot_hijack_foreign_session_or_inject_foreign_messages(
        self,
        client: TestClient,
        test_db: Any,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        victim_sid = "SV_IMP_B"
        attacker_sid = "SV_IMP_A"
        sess_b = "sess_imp_victim_b_01"
        sess_b_msg_only = "sess_imp_victim_b_02"

        test_db["chat_histories"].delete_many(
            {"$or": [{"session_id": {"$in": [sess_b, sess_b_msg_only]}}, {"student_id": {"$in": [victim_sid, attacker_sid]}}]}
        )
        test_db["chat_sessions"].delete_many(
            {"$or": [{"session_id": {"$in": [sess_b, sess_b_msg_only]}}, {"student_id": {"$in": [victim_sid, attacker_sid]}}]}
        )

        try:
            assert (
                await chat_repo.save_message(
                    session_id=sess_b,
                    role="user",
                    content="Bí mật học vụ của SV B (phiên 1)",
                    student_id=victim_sid,
                )
                is True
            )
            assert (
                await chat_repo.save_message(
                    session_id=sess_b_msg_only,
                    role="user",
                    content="Bí mật học vụ của SV B (phiên 2)",
                    student_id=victim_sid,
                )
                is True
            )

            headers_a = make_student_headers(attacker_sid)
            client.cookies.clear()
            import_payload = {
                "student_id": attacker_sid,
                "sessions": [
                    {
                        "session_id": sess_b,
                        "title": "Hijacked by A",
                        "student_id": attacker_sid,
                    }
                ],
                "messages": [
                    {
                        "session_id": sess_b,
                        "role": "user",
                        "content": "Tin nhắn import của A",
                        "timestamp": "2026-12-13T10:00:00+00:00",
                    },
                    {
                        "session_id": sess_b_msg_only,
                        "role": "user",
                        "content": "Tin nhắn chèn trái phép vào phiên 2 của B",
                        "timestamp": "2026-12-13T10:05:00+00:00",
                    },
                ],
            }

            caplog.clear()
            with caplog.at_level(logging.INFO):
                imp_resp = client.post(
                    "/api/v1/chat/sessions/import-json",
                    headers=headers_a,
                    json=import_payload,
                )

            assert imp_resp.status_code == 200, imp_resp.text
            imp_body = imp_resp.json()
            assert imp_body["restored_sessions"] == 1
            assert imp_body["remapped_sessions"] == 1
            assert imp_body["restored_messages"] == 1
            assert imp_body["skipped_messages"] == 1
            assert any(getattr(rec, "stage", None) == "authz" for rec in caplog.records)

            # Original victim sessions and messages remain owned by SV_IMP_B and untouched
            orig_sess_1 = test_db["chat_sessions"].find_one({"session_id": sess_b})
            assert orig_sess_1 is not None and orig_sess_1["student_id"] == victim_sid
            assert orig_sess_1["title"] != "Hijacked by A"
            assert test_db["chat_histories"].count_documents({"session_id": sess_b}) == 1
            assert test_db["chat_histories"].count_documents({"session_id": sess_b_msg_only}) == 1

            # SV_IMP_A still gets 403 Forbidden trying to read SV_IMP_B's session history
            hist_resp = client.get(f"/api/v1/chat/history/{sess_b}", headers=headers_a)
            assert hist_resp.status_code == 403
            assert "Bí mật học vụ" not in hist_resp.text

            # Remapped session belongs to SV_IMP_A with only A's imported message
            a_sessions = list(test_db["chat_sessions"].find({"student_id": attacker_sid}))
            assert len(a_sessions) == 1
            remapped_sid = a_sessions[0]["session_id"]
            assert remapped_sid.startswith("imp_") and remapped_sid != sess_b
            a_msgs = list(test_db["chat_histories"].find({"session_id": remapped_sid}))
            assert len(a_msgs) == 1
            assert a_msgs[0]["content"] == "Tin nhắn import của A"
            assert a_msgs[0]["student_id"] == attacker_sid
        finally:
            test_db["chat_histories"].delete_many(
                {"$or": [{"session_id": {"$in": [sess_b, sess_b_msg_only]}}, {"student_id": {"$in": [victim_sid, attacker_sid]}}]}
            )
            test_db["chat_sessions"].delete_many(
                {"$or": [{"session_id": {"$in": [sess_b, sess_b_msg_only]}}, {"student_id": {"$in": [victim_sid, attacker_sid]}}]}
            )

    def test_legacy_student_login_removed_404_and_cannot_overwrite_profile(
        self,
        client: TestClient,
        test_db: Any,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        victim_sid = "SV_LEGACY_VICTIM"
        test_db["students"].delete_many({"student_id": victim_sid})
        client.cookies.clear()

        try:
            create_resp = client.post(
                "/api/v1/auth/student/login",
                json={
                    "student_id": victim_sid,
                    "pin": TEST_STUDENT_DEFAULT_PIN,
                    "full_name": "Nguyễn Văn Gốc",
                    "faculty": "Kinh tế",
                },
            )
            client.cookies.clear()
            assert create_resp.status_code == 200

            legacy_resp = client.post(
                "/api/v1/chat/student-login",
                json={
                    "student_id": victim_sid,
                    "full_name": "Bị Ghi Đè Trái Phép",
                    "faculty": "Khoa Giả Mạo",
                    "role": "admin",
                },
            )
            assert legacy_resp.status_code == 404

            stored = test_db["students"].find_one({"student_id": victim_sid})
            assert stored is not None
            assert stored["full_name"] == "Nguyễn Văn Gốc"
            assert stored["faculty"] == "Kinh tế"
            assert stored["role"] == "student"
        finally:
            test_db["students"].delete_many({"student_id": victim_sid})


# ==============================================================================
# 4. Security Hardening Regression Tests (Orphan File, Cookie Fallback, CORS, Secret, Rate Limit)
# ==============================================================================


class TestSecurityHardeningRegression:
    async def test_orphan_file_blocked_and_xuat_file_word_scoped_to_owner(
        self,
        client: TestClient,
        admin_headers: Dict[str, str],
        test_storage_dir: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        orphan_stem = "orphan_unindexed_secret_2026"
        orphan_path = test_storage_dir / f"{orphan_stem}.txt"
        orphan_path.write_text("Noi dung file mo coi khong duoc lo cong khai", encoding="utf-8")

        export_path: Path | None = None
        export_meta_path: Path | None = None

        try:
            # 1. Official regulation seed file remains publicly accessible
            seed_resp = client.get("/api/v1/documents/ntu_quy_che_2026/file")
            assert seed_resp.status_code == 200

            # 2. Orphan file in DATA_STORAGE_DIR cannot be downloaded by anonymous or student
            client.cookies.clear()
            caplog.clear()
            with caplog.at_level(logging.WARNING):
                anon_orphan = client.get(f"/api/v1/documents/{orphan_stem}/file")
                assert anon_orphan.status_code == 403
                assert "khong duoc lo" not in anon_orphan.text.lower()

                stu_headers = make_student_headers("SV_ORPHAN_TEST")
                stu_orphan = client.get(f"/api/v1/documents/{orphan_stem}/file", headers=stu_headers)
                assert stu_orphan.status_code == 403
            assert any(getattr(rec, "event", None) == "authz_orphan_file_denied" for rec in caplog.records)

            # Admin still allowed to download orphan file if needed
            admin_orphan = client.get(f"/api/v1/documents/{orphan_stem}/file", headers=admin_headers)
            assert admin_orphan.status_code == 200
            assert "Noi dung file mo coi" in admin_orphan.text

            # 3. xuat_file_word output is strictly scoped to owner student (or Admin)
            export_res = await dispatch_tool(
                "xuat_file_word",
                {
                    "title": "Bien ban rieng SV Export A",
                    "content_markdown": "# Ket qua tu van\n\n- GPA dat muc Gioi.",
                },
                ToolContext(student_id="SV_EXPORT_A", session_id="sess_export_a", is_admin=False),
            )
            assert export_res["ok"] is True
            download_url = export_res["data"]["download_url"]
            export_path = Path(export_res["data"]["file_path"])
            export_meta_path = test_storage_dir / ".export_meta" / f"{export_path.stem}.json"
            assert export_meta_path.is_file()

            client.cookies.clear()
            assert client.get(download_url).status_code == 401
            assert client.get(download_url, headers=make_student_headers("SV_EXPORT_B")).status_code == 403
            owner_resp = client.get(download_url, headers=make_student_headers("SV_EXPORT_A"))
            assert owner_resp.status_code == 200
            admin_export_resp = client.get(download_url, headers=admin_headers)
            assert admin_export_resp.status_code == 200
        finally:
            orphan_path.unlink(missing_ok=True)
            if export_path is not None:
                export_path.unlink(missing_ok=True)
            if export_meta_path is not None:
                export_meta_path.unlink(missing_ok=True)

    def test_expired_student_cookie_and_invalid_bearer_fail_closed_despite_admin_cookie(
        self,
        client: TestClient,
    ) -> None:
        doc_owner_sid = "SV_COOKIE_FAILCLOSED"
        doc_id = _upload_student_doc(client, student_id=doc_owner_sid, content="Tai lieu kiem thu fail-closed.")

        try:
            expired_student_tok = create_student_token("SV_EXPIRED_COOKIE", expire_hours=-2)
            admin_tok, _ = create_admin_token()

            from starlette.requests import Request as StarletteRequest

            scope_with_both = {
                "type": "http",
                "method": "GET",
                "path": "/api/v1/documents/test",
                "headers": [
                    (
                        b"cookie",
                        f"{STUDENT_COOKIE_NAME}={expired_student_tok}; {ADMIN_COOKIE_NAME}={admin_tok}".encode("latin-1"),
                    )
                ],
            }
            with pytest.raises(Exception) as exc_info:
                resolve_student_or_admin(StarletteRequest(scope_with_both), require_auth=True)
            assert getattr(exc_info.value, "status_code", None) == 401

            # Expired student cookie + valid admin cookie on endpoint -> 401 fail-closed
            client.cookies.clear()
            client.cookies.set(STUDENT_COOKIE_NAME, expired_student_tok)
            client.cookies.set(ADMIN_COOKIE_NAME, admin_tok)
            assert client.get(f"/api/v1/documents/{doc_id}/detail").status_code == 401

            # Invalid Bearer + valid admin cookie -> 401 fail-closed
            assert (
                client.get(
                    f"/api/v1/documents/{doc_id}/detail",
                    headers={"Authorization": f"Bearer {expired_student_tok}"},
                ).status_code
                == 401
            )

            # Pure valid admin cookie without invalid Bearer/student cookie -> 200
            client.cookies.clear()
            client.cookies.set(ADMIN_COOKIE_NAME, admin_tok)
            assert client.get(f"/api/v1/documents/{doc_id}/detail").status_code == 200
        finally:
            client.cookies.clear()
            client.delete(f"/api/v1/documents/{doc_id}", headers={"Authorization": f"Bearer {create_admin_token()[0]}"})

    def test_cors_no_wildcard_with_credentials_and_separate_student_token_secret(
        self,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # 1. Explicit origin allowed with credentials; wildcard '*' stripped by helper
        assert get_cors_allowed_origins(["*", "https://portal.ntu.edu.vn/"]) == ["https://portal.ntu.edu.vn"]
        assert get_cors_allowed_origins(["*"]) == ["http://localhost:8000", "http://127.0.0.1:8000"]

        allowed_resp = client.get("/api/v1/status", headers={"Origin": "http://localhost:8000"})
        assert allowed_resp.status_code == 200
        assert allowed_resp.headers.get("access-control-allow-origin") == "http://localhost:8000"
        assert allowed_resp.headers.get("access-control-allow-credentials") == "true"

        evil_resp = client.get("/api/v1/status", headers={"Origin": "https://evil.example.com"})
        assert evil_resp.status_code == 200
        assert "access-control-allow-origin" not in evil_resp.headers

        # 2. STUDENT_TOKEN_SECRET falls back when empty, and isolates when configured independently
        monkeypatch.setattr(settings, "STUDENT_TOKEN_SECRET", "", raising=False)
        assert get_student_token_secret() == get_admin_token_secret()
        fallback_tok = create_student_token("SV_SECRET_CHECK")
        assert verify_student_token(fallback_tok) is not None

        monkeypatch.setattr(
            settings,
            "STUDENT_TOKEN_SECRET",
            "separate_student_hmac_secret_64_chars_test_value_1234567890",
            raising=False,
        )
        assert get_student_token_secret() != get_admin_token_secret()
        # Token signed under old/admin secret is rejected once dedicated student secret is active
        assert verify_student_token(fallback_tok) is None

        dedicated_tok = create_student_token("SV_SECRET_CHECK")
        verified = verify_student_token(dedicated_tok)
        assert verified is not None and verified["sub"] == "SV_SECRET_CHECK"

    def test_pin_login_rate_limiter_enforces_429_for_admin_and_student(
        self,
        client: TestClient,
        test_db: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rate_sid = "22119988"
        test_db["students"].delete_many({"student_id": rate_sid})
        reset_login_rate_limiter()

        try:
            # With TRUST_PROXY_HEADERS=False (default), spoofed X-Forwarded-For cannot bypass 429
            monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", False, raising=False)
            for idx in range(LOGIN_RATE_LIMIT_MAX_FAILURES):
                r = client.post(
                    "/api/v1/auth/admin-login",
                    json={"pin": "WRONG_ADMIN"},
                    headers={"X-Forwarded-For": f"198.51.100.{idx + 1}"},
                )
                assert r.status_code == 401

            blocked_spoofed = client.post(
                "/api/v1/auth/admin-login",
                json={"pin": TEST_ADMIN_PIN},
                headers={"X-Forwarded-For": "198.51.100.250"},
            )
            assert blocked_spoofed.status_code == 429
            assert int(blocked_spoofed.headers.get("retry-after", "0")) >= 1

            # Student login is rate-limited independently per endpoint
            reset_login_rate_limiter()
            monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True, raising=False)
            stu_ip_headers = {"X-Forwarded-For": "203.0.113.11"}
            for _ in range(LOGIN_RATE_LIMIT_MAX_FAILURES):
                r = client.post(
                    "/api/v1/auth/student/login",
                    json={"student_id": rate_sid, "pin": "000000"},
                    headers=stu_ip_headers,
                )
                assert r.status_code == 401

            blocked_stu = client.post(
                "/api/v1/auth/student/login",
                json={"student_id": rate_sid, "pin": TEST_STUDENT_DEFAULT_PIN},
                headers=stu_ip_headers,
            )
            assert blocked_stu.status_code == 429
            assert int(blocked_stu.headers.get("retry-after", "0")) >= 1

            # Separate trusted proxy IP is unaffected
            other_ip_resp = client.post(
                "/api/v1/auth/student/login",
                json={"student_id": rate_sid, "pin": TEST_STUDENT_DEFAULT_PIN},
                headers={"X-Forwarded-For": "203.0.113.22"},
            )
            assert other_ip_resp.status_code == 200
            client.cookies.clear()
        finally:
            reset_login_rate_limiter()
            client.cookies.clear()
            test_db["students"].delete_many({"student_id": rate_sid})

    def test_auth_me_optional_query_returns_200_unauthenticated_while_strict_keeps_401(
        self,
        client: TestClient,
        admin_headers: Dict[str, str],
    ) -> None:
        """Boot checks with ?optional=1 return 200 authenticated=false; strict calls keep returning 401."""
        client.cookies.clear()

        strict_student = client.get("/api/v1/auth/student/me")
        assert strict_student.status_code == 401

        opt_student = client.get("/api/v1/auth/student/me?optional=1")
        assert opt_student.status_code == 200
        assert opt_student.json()["authenticated"] is False
        assert opt_student.json()["student_id"] is None

        strict_admin = client.get("/api/v1/auth/admin-me")
        assert strict_admin.status_code == 401

        opt_admin = client.get("/api/v1/auth/admin-me?optional=1")
        assert opt_admin.status_code == 200
        assert opt_admin.json() == {"authenticated": False, "role": None, "sub": None}

        # Valid admin token still reports authenticated=True even with ?optional=1
        opt_admin_authed = client.get("/api/v1/auth/admin-me?optional=1", headers=admin_headers)
        assert opt_admin_authed.status_code == 200
        assert opt_admin_authed.json()["authenticated"] is True
        assert opt_admin_authed.json()["role"] == "admin"

        # Invalid/tampered bearer header also falls back cleanly when ?optional=1 is set
        opt_admin_bad = client.get(
            "/api/v1/auth/admin-me?optional=1",
            headers={"Authorization": "Bearer tampered.invalid.token"},
        )
        assert opt_admin_bad.status_code == 200
        assert opt_admin_bad.json()["authenticated"] is False

        opt_student_bad = client.get(
            "/api/v1/auth/student/me?optional=1",
            headers={"X-Student-Token": "tampered.invalid.token"},
        )
        assert opt_student_bad.status_code == 200
        assert opt_student_bad.json()["authenticated"] is False


class TestAuthRateLimiterAndHmacDeduplication:
    def test_auth_reuses_shared_sliding_window_rate_limiter(self) -> None:
        import app.api.v1.auth as auth_module

        assert isinstance(login_rate_limiter, SlidingWindowRateLimiter)
        assert not hasattr(auth_module, "SlidingWindowLoginRateLimiter")

    def test_shared_hmac_helpers_preserve_separate_secrets_and_role_isolation(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "ADMIN_TOKEN_SECRET", "admin_secret_at_least_32_bytes_key", raising=False)
        monkeypatch.setattr(settings, "STUDENT_TOKEN_SECRET", "student_secret_distinct_32bytes", raising=False)

        admin_tok, ttl = create_admin_token()
        assert ttl >= 60
        student_tok = create_student_token("22110099")

        admin_payload = verify_admin_token(admin_tok)
        assert admin_payload["role"] == "admin" and admin_payload["sub"] == "ntu_admin"
        student_payload = verify_student_token(student_tok)
        assert student_payload is not None and student_payload["sub"] == "22110099"

        # Cross-role and cross-secret rejection remains Fail-Closed
        assert verify_student_token(admin_tok) is None
        with pytest.raises(HTTPException) as exc_info:
            verify_admin_token(student_tok)
        assert exc_info.value.status_code == 401
