"""NTU EduBot - Bộ Kiểm Thử E2E Backend & Portal Routes.

Chạy hoàn toàn trên DB test cô lập (`ntu_edubot_test_db`) và storage tạm của `conftest.py`.
Bao phủ Health Check, Student/Admin HTML Portals, Auth/RBAC Giáo vụ, RAG Pipeline, SSE và Multimodal.
"""
import io
import sys
from pathlib import Path
from typing import Dict

import pytest
from fastapi.testclient import TestClient
from pymongo.database import Database

# Ensure backend directory is in sys.path when executed directly
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import app
from app.utils.file_handler import ALLOWED_EXTENSIONS
from conftest import SEED_SPECS, TEST_ADMIN_PIN, TEST_DB_NAME, TEST_STUDENT_DEFAULT_PIN, make_student_headers


# =============================================================================
# 1. HEALTH & 6 OFFICIAL COLLECTIONS ISOLATION
# =============================================================================


def test_e2e_1_health_and_six_collections(client: TestClient, test_db: Database) -> None:
    """Verify /health and strict separation across the 6 official MongoDB collections."""
    assert test_db.name == TEST_DB_NAME and test_db.name != "ntu_edubot_db"

    res_health = client.get("/health")
    assert res_health.status_code == 200, res_health.text
    health = res_health.json()
    assert health.get("status") == "healthy"
    assert health.get("database") == "connected"

    existing_colls = set(test_db.list_collection_names())
    required_colls = {
        "document_chunks",
        "student_chunks",
        "chat_sessions",
        "chat_histories",
        "students",
        "system_configs",
    }
    assert required_colls.issubset(existing_colls), f"Missing collections: {required_colls - existing_colls}"
    assert "academic_records" not in existing_colls, "Dead collection academic_records must not exist"

    official_coll = test_db["document_chunks"]
    assert official_coll.count_documents({}) > 0
    assert official_coll.count_documents({"metadata.scope": {"$ne": "official"}}) == 0
    assert official_coll.count_documents({"metadata.student_id": {"$nin": [None, ""]}}) == 0

    student_coll = test_db["student_chunks"]
    assert student_coll.count_documents({"metadata.scope": "official"}) == 0


# =============================================================================
# 2. STUDENT/ADMIN PORTAL HTML ROUTES, STATIC ASSETS & API STATUS
# =============================================================================


def test_e2e_2_portal_routes_and_api_status(client: TestClient) -> None:
    """Verify / and /admin serve HTML with no-store cache headers, /api/v1/status returns JSON, and static files load."""
    res_root = client.get("/")
    assert res_root.status_code == 200
    assert "text/html" in res_root.headers.get("content-type", "")
    assert "no-store" in res_root.headers.get("cache-control", "")
    assert "NTU EduBot" in res_root.text

    res_admin = client.get("/admin")
    assert res_admin.status_code == 200
    assert "text/html" in res_admin.headers.get("content-type", "")
    assert "no-store" in res_admin.headers.get("cache-control", "")
    assert "Quản trị Quy chế" in res_admin.text

    res_status = client.get("/api/v1/status")
    assert res_status.status_code == 200
    assert "application/json" in res_status.headers.get("content-type", "")
    payload = res_status.json()
    assert payload.get("status") == "online"
    assert payload.get("docs_url") == "/docs"
    assert payload.get("api_v1") == "/api/v1"
    assert payload.get("app_name")

    assert client.get("/css/style.css").status_code == 200
    assert client.get("/js/api.js").status_code == 200
    assert client.get("/js/motion.js").status_code == 200
    assert client.get("/js/main.js").status_code == 200
    assert client.get("/js/admin.js").status_code == 200
    assert client.get("/favicon.ico").status_code == 204
    assert client.get("/docs").status_code == 200


# =============================================================================
# 4. ADMIN WORKFLOWS E2E: PIN AUTH, STATS, OVERVIEW, REPO CRUD, GPA & SEED
# =============================================================================


def test_e2e_4_admin_auth_repo_gpa_and_seed_workflows_e2e(
    client: TestClient,
    admin_headers: Dict[str, str],
    test_db: Database,
) -> None:
    """End-to-end verification of Admin Auth Gate, Repo CRUD + categories, GPA config, and restore-seed."""
    assert test_db.name == TEST_DB_NAME

    # 4.1 Isolated TestClient for login/logout cookie lifecycle (avoids polluting shared session client)
    with TestClient(app) as anon_client:
        assert anon_client.get("/api/v1/auth/admin-me").status_code == 401
        assert anon_client.get("/api/v1/chat/admin-stats").status_code == 401

        wrong_login = anon_client.post("/api/v1/auth/admin-login", json={"pin": "WRONG_PIN_999"})
        assert wrong_login.status_code == 401

        ok_login = anon_client.post("/api/v1/auth/admin-login", json={"pin": TEST_ADMIN_PIN})
        assert ok_login.status_code == 200
        login_payload = ok_login.json()
        assert login_payload.get("authenticated") is True
        assert login_payload.get("access_token")

        assert anon_client.get("/api/v1/auth/admin-me").status_code == 200
        assert anon_client.post("/api/v1/auth/admin-logout").status_code == 200
        assert anon_client.get("/api/v1/auth/admin-me").status_code == 401

    # 4.2 Admin Stats & Overview Details (faculty + last_active)
    stu_id = "e2e_stu_admin_01"
    client.cookies.clear()
    login_stu = client.post(
        "/api/v1/auth/student/login",
        json={
            "student_id": stu_id,
            "pin": TEST_STUDENT_DEFAULT_PIN,
            "full_name": "Trần Thị B",
            "faculty": "Kinh tế",
        },
    )
    client.cookies.clear()
    assert login_stu.status_code == 200

    res_stats = client.get("/api/v1/chat/admin-stats", headers=admin_headers)
    assert res_stats.status_code == 200
    stats = res_stats.json()
    res_official = client.get("/api/v1/documents/list", params={"scope": "official"})
    assert res_official.status_code == 200
    official_docs = res_official.json()
    assert stats["total_documents"] == len(official_docs)
    assert stats["total_chunks"] > 0 and stats["total_students"] >= 1

    res_overview = client.get("/api/v1/chat/admin-overview-details", params={"limit": 50}, headers=admin_headers)
    assert res_overview.status_code == 200
    overview = res_overview.json()
    matched_students = [s for s in overview.get("students", []) if s.get("student_id") == stu_id]
    assert matched_students, "Expected newly logged-in student in admin-overview-details"
    assert matched_students[0].get("faculty") == "Kinh tế"
    assert matched_students[0].get("last_active")

    # 4.3 Official Document Upload (category='datn') -> List -> Detail -> File -> Rename -> Delete
    sample_bytes = "Điều 1. Quy định Đồ án tốt nghiệp E2E\nSinh viên cần hoàn thành đủ 85% tín chỉ tích lũy.".encode("utf-8")
    res_up = client.post(
        "/api/v1/documents/upload",
        headers=admin_headers,
        data={"title": "Quy định ĐATN E2E Test", "scope": "official", "category": "datn"},
        files={"file": ("e2e_datn_rule.txt", io.BytesIO(sample_bytes), "text/plain")},
    )
    assert res_up.status_code == 200, res_up.text
    uploaded_doc_id = res_up.json()["doc_id"]

    official_after_up = client.get("/api/v1/documents/list", params={"scope": "official"}).json()
    uploaded_entry = next((d for d in official_after_up if d.get("doc_id") == uploaded_doc_id), None)
    assert uploaded_entry is not None
    assert uploaded_entry.get("category") == "datn"
    assert uploaded_entry.get("created_at") is not None
    assert uploaded_entry.get("is_protected_seed") is False

    res_detail = client.get(f"/api/v1/documents/{uploaded_doc_id}/detail")
    assert res_detail.status_code == 200
    assert res_detail.json().get("has_file") is True
    assert client.get(f"/api/v1/documents/{uploaded_doc_id}/file").status_code == 200

    res_rename = client.patch(
        f"/api/v1/documents/{uploaded_doc_id}",
        headers=admin_headers,
        json={"title": "Quy định ĐATN E2E (Đã đổi tên)"},
    )
    assert res_rename.status_code == 200
    assert client.delete(f"/api/v1/documents/{uploaded_doc_id}", headers=admin_headers).status_code == 200

    # 4.4 Protected 3 Seed Docs cannot be deleted (403 even with admin_headers)
    for spec in SEED_SPECS:
        del_seed = client.delete(f"/api/v1/documents/{spec['doc_id']}", headers=admin_headers)
        assert del_seed.status_code == 403, f"Expected 403 deleting seed {spec['doc_id']}, got {del_seed.status_code}"

    # 4.5 GPA Config GET -> PUT (full grade_scale + 13 scholarship/warning rules) -> RESET
    res_gpa = client.get("/api/v1/chat/gpa-config")
    assert res_gpa.status_code == 200
    gpa_cfg = res_gpa.json()
    assert len(gpa_cfg.get("grade_scale", [])) == 8

    gpa_cfg["process_weight"] = 30
    gpa_cfg["final_weight"] = 70
    gpa_cfg["scholarship_rules"]["min_credits"] = 16
    res_put_gpa = client.put("/api/v1/chat/gpa-config", headers=admin_headers, json=gpa_cfg)
    assert res_put_gpa.status_code == 200
    assert res_put_gpa.json()["process_weight"] == 30

    res_reset_gpa = client.post("/api/v1/chat/gpa-config/reset", headers=admin_headers)
    assert res_reset_gpa.status_code == 200
    assert res_reset_gpa.json()["process_weight"] == 40
    assert res_reset_gpa.json()["final_weight"] == 60

    # 4.6 Restore all 3 official seed docs
    res_restore = client.post("/api/v1/documents/restore-seed", headers=admin_headers)
    assert res_restore.status_code == 200

    test_db["students"].delete_one({"student_id": stu_id})


# =============================================================================
# 6. STUDENT CHAT 4 MODES, TEMPORARY CHAT & SESSION LIFECYCLE E2E
# =============================================================================


def test_e2e_6_student_chat_4modes_and_session_lifecycle_e2e(client: TestClient, test_db: Database) -> None:
    """Verify casual chat, 3 official search_modes, temp chat isolation, SSE stream, and session IDOR lifecycle."""
    assert test_db.name == TEST_DB_NAME
    stu_id = "e2e_stu_chat_01"
    other_stu_id = "e2e_stu_other_99"
    sess_id = "e2e_chat_sess_001"
    stream_sid = "e2e_chat_stream_002"
    temp_sid = "e2e_chat_temp_003"

    test_db["chat_histories"].delete_many({"session_id": {"$regex": "^e2e_"}})
    test_db["chat_sessions"].delete_many({"session_id": {"$regex": "^e2e_"}})

    try:
        # 6.1 Casual query -> empty sources
        res_casual = client.post(
            "/api/v1/chat/message",
            json={"session_id": f"{temp_sid}_age", "question": "Bạn bao nhiêu tuổi rồi", "student_id": None},
        )
        assert res_casual.status_code == 200
        assert res_casual.json().get("sources") == []

        # 6.2 Student login forces role='student' even if role='admin' sent
        client.cookies.clear()
        res_login = client.post(
            "/api/v1/auth/student/login",
            json={
                "student_id": stu_id,
                "pin": TEST_STUDENT_DEFAULT_PIN,
                "full_name": "Nguyễn Văn A",
                "faculty": "CNTT",
                "role": "admin",
            },
        )
        client.cookies.clear()
        assert res_login.status_code == 200
        assert res_login.json()["role"] == "student"
        assert res_login.json()["student"]["role"] == "student"

        # 6.3 Search modes across official categories (signed student token required for student_id)
        stu_headers = make_student_headers(stu_id)
        other_headers = make_student_headers(other_stu_id)
        for mode, query in (
            ("rules", "Điều kiện xét học bổng khuyến khích học tập là gì?"),
            ("datn", "Điều kiện nhận đồ án tốt nghiệp và tỷ lệ trùng lặp đạo văn?"),
            ("dlib", "Cách đăng nhập và khai thác thư viện số DLib NTU?"),
        ):
            res_mode = client.post(
                "/api/v1/chat/message",
                headers=stu_headers,
                json={
                    "session_id": sess_id,
                    "question": query,
                    "top_k": 3,
                    "student_id": stu_id,
                    "search_mode": mode,
                },
            )
            assert res_mode.status_code == 200, f"Mode {mode} failed: {res_mode.text}"
            data = res_mode.json()
            assert len(data.get("answer", "")) > 20
            assert len(data.get("sources", [])) > 0

        # 6.4 Temporary chat (student_id=None) must NOT persist to MongoDB
        client.cookies.clear()
        res_temp = client.post(
            "/api/v1/chat/message",
            json={"session_id": temp_sid, "question": "Quy chế đào tạo tín chỉ NTU có mấy học kỳ?", "student_id": None},
        )
        assert res_temp.status_code == 200
        assert test_db["chat_histories"].find_one({"session_id": temp_sid}) is None
        assert test_db["chat_sessions"].find_one({"session_id": temp_sid}) is None

        # 6.5 SSE Streaming
        res_stream = client.post(
            "/api/v1/chat/stream",
            headers=stu_headers,
            json={"session_id": stream_sid, "question": "Quy định đăng ký học lại khi bị điểm F?", "student_id": stu_id, "search_mode": "rules"},
        )
        assert res_stream.status_code == 200
        assert "event: sources" in res_stream.text
        assert "event: message" in res_stream.text
        assert "event: done" in res_stream.text

        # 6.6 Session CRUD + IDOR enforcement
        assert client.patch(
            f"/api/v1/chat/sessions/{sess_id}",
            headers=other_headers,
            params={"student_id": other_stu_id},
            json={"is_pinned": True},
        ).status_code == 403

        pin_res = client.patch(
            f"/api/v1/chat/sessions/{sess_id}",
            headers=stu_headers,
            params={"student_id": stu_id},
            json={"is_pinned": True, "title": "Học bổng KKHT E2E"},
        )
        assert pin_res.status_code == 200 and pin_res.json().get("is_pinned") is True

        assert client.delete(f"/api/v1/chat/sessions/{sess_id}", headers=stu_headers, params={"student_id": stu_id}).status_code == 200
        assert client.post(f"/api/v1/chat/sessions/{sess_id}/restore", headers=stu_headers, params={"student_id": stu_id}).status_code == 200

        word_res = client.get(f"/api/v1/chat/sessions/{sess_id}/export-word", headers=stu_headers, params={"student_id": stu_id})
        assert word_res.status_code == 200 and "application/msword" in word_res.headers.get("content-type", "")

        export_res = client.get("/api/v1/chat/sessions/export-json", headers=stu_headers, params={"student_id": stu_id})
        assert export_res.status_code == 200 and "sessions" in export_res.json()
    finally:
        test_db["chat_histories"].delete_many({"session_id": {"$regex": "^e2e_"}})
        test_db["chat_sessions"].delete_many({"session_id": {"$regex": "^e2e_"}})
        test_db["students"].delete_many({"student_id": {"$regex": "^e2e_"}})


# =============================================================================
# 7. MULTIMODAL EXTENSIONS CONTRACT
# =============================================================================


def test_e2e_7_multimodal_extensions_contract() -> None:
    """Verify multimodal file extensions remain supported by the backend upload pipeline."""
    multimodal_exts = {".mp4", ".webm", ".mp3", ".wav", ".webp", ".pdf", ".txt", ".png", ".jpg", ".jpeg", ".docx"}
    assert multimodal_exts.issubset(ALLOWED_EXTENSIONS)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
