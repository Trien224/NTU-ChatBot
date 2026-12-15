"""Regression tests for backward-compatible modular split of chat.py, main.js, and style.css."""
from __future__ import annotations

from datetime import datetime, timezone
import re
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.v1 import chat, chat_sessions, chat_student, document  # noqa: E402
from app.db.repositories import admin_repo as admin_repo_mod  # noqa: E402
from app.db.repositories import chat_repo as chat_repo_mod  # noqa: E402
from app.db.repositories import vector_repo as vector_repo_mod  # noqa: E402
from app.main import app  # noqa: E402
from app.services import ingestion_service as ingestion_service_mod  # noqa: E402
from conftest import TEST_DB_NAME  # noqa: E402

ALLOWED_COLLECTIONS = {
    "document_chunks",
    "student_chunks",
    "chat_histories",
    "chat_sessions",
    "students",
    "system_configs",
}


class TestBackendChatModularSplit:
    def test_chat_reexports_and_router_preservation(self) -> None:
        assert chat_sessions.router is not None
        assert chat_student.router is not None

        # Verify critical symbols remain re-exported directly on app.api.v1.chat
        reexported = [
            "ALLOWED_IMPORT_ROLES",
            "MAX_IMPORT_JSON_BYTES",
            "MAX_IMPORT_MESSAGE_CONTENT_LEN",
            "MAX_IMPORT_MESSAGES",
            "_HITL_ACTION_LABELS",
            "_IMPORT_MESSAGE_KEYS",
            "_IMPORT_SESSION_KEYS",
            "_today_vn",
            "_validate_and_sanitize_import_payload",
            "_verify_authenticated_student_idor",
            "_verify_session_access",
            "ack_proactive_notifications_endpoint",
            "clear_all_chat_sessions",
            "clear_chat_history",
            "clear_student_memory_endpoint",
            "empty_trash_sessions",
            "export_session_word",
            "export_sessions_json",
            "get_chat_history",
            "get_proactive_notifications_endpoint",
            "get_student_memory_endpoint",
            "import_sessions_json",
            "list_chat_sessions",
            "permanent_delete_chat_session",
            "restore_chat_session",
            "update_chat_session",
        ]
        for sym in reexported:
            assert hasattr(chat, sym), f"Missing re-exported symbol on app.api.v1.chat: {sym}"

        # Verify all expected /api/v1/chat/* route paths and methods remain mounted
        openapi_paths = app.openapi().get("paths", {})
        route_methods = {
            path: {method.upper() for method in ops.keys()}
            for path, ops in openapi_paths.items()
            if path.startswith("/api/v1/chat")
        }

        expected_routes = {
            "/api/v1/chat": {"POST"},
            "/api/v1/chat/message": {"POST"},
            "/api/v1/chat/stream": {"POST"},
            "/api/v1/chat/admin-stats": {"GET"},
            "/api/v1/chat/admin-overview-details": {"GET"},
            "/api/v1/chat/gpa-config": {"GET", "PUT"},
            "/api/v1/chat/gpa-config/reset": {"POST"},
            "/api/v1/chat/sessions/export-json": {"GET"},
            "/api/v1/chat/sessions/import-json": {"POST"},
            "/api/v1/chat/sessions": {"GET"},
            "/api/v1/chat/sessions/all": {"DELETE"},
            "/api/v1/chat/sessions/trash/empty": {"DELETE"},
            "/api/v1/chat/sessions/{session_id}": {"PATCH", "DELETE"},
            "/api/v1/chat/sessions/{session_id}/export-word": {"GET"},
            "/api/v1/chat/sessions/{session_id}/restore": {"POST"},
            "/api/v1/chat/sessions/{session_id}/permanent": {"DELETE"},
            "/api/v1/chat/history/{session_id}": {"GET", "DELETE"},
            "/api/v1/chat/memory": {"GET", "DELETE"},
            "/api/v1/chat/notifications": {"GET"},
            "/api/v1/chat/notifications/ack": {"POST"},
        }
        for path, methods in expected_routes.items():
            assert path in route_methods, f"Missing mounted route: {path}"
            assert methods.issubset(route_methods[path]), f"Missing methods {methods} for {path}"

    def test_static_session_paths_are_not_shadowed_by_session_id_param(
        self,
        client: TestClient,
        admin_headers: dict[str, str],
        test_db: Any,
    ) -> None:
        assert test_db.name == TEST_DB_NAME
        client.cookies.clear()
        # Hitting static subpaths without session_id lookup must resolve to dedicated handlers (401/200, never 404 from {session_id})
        assert client.delete("/api/v1/chat/sessions/all").status_code == 401
        assert client.delete("/api/v1/chat/sessions/trash/empty").status_code == 401
        resp_export = client.get("/api/v1/chat/sessions/export-json?student_id=all", headers=admin_headers)
        assert resp_export.status_code == 200
        assert "application/json" in resp_export.headers.get("content-type", "")


class TestBackendRepositoryAndIngestionSplit:
    def test_document_api_encapsulates_queries_and_delegates_to_ingestion_service(self) -> None:
        doc_source = (BACKEND_DIR / "app" / "api" / "v1" / "document.py").read_text(encoding="utf-8")
        assert ".collection.aggregate(" not in doc_source
        assert ".student_collection.aggregate(" not in doc_source
        assert "vector_repo.collection" not in doc_source
        assert "vector_repo.student_collection" not in doc_source

        for method_name in (
            "list_official_documents",
            "list_student_documents",
            "list_documents",
            "get_document_chunks",
            "find_document_scope_and_owner",
            "update_document_title",
            "delete_document_by_scope",
            "replace_document_chunks",
        ):
            assert hasattr(vector_repo_mod.VectorRepository, method_name)
            assert hasattr(vector_repo_mod.vector_repo, method_name)

        for sym in (
            "NTU_PROTECTED_DOC_ID",
            "PROTECTED_SEED_DOC_IDS",
            "SEED_DOCUMENTS",
            "_preprocess_camera_image",
            "clean_document_text_for_reader",
            "ingestion_service",
            "save_temp_file",
            "self_extract_textual_data",
            "self_extract_xlsx",
            "text_splitter",
        ):
            assert hasattr(document, sym), f"Missing document compatibility symbol: {sym}"

        assert hasattr(ingestion_service_mod, "DocumentIngestionService")
        assert hasattr(ingestion_service_mod, "ingestion_service")

    def test_admin_repo_extracted_and_chat_repo_delegates_compatibly(self) -> None:
        assert hasattr(admin_repo_mod, "AdminRepository")
        assert hasattr(admin_repo_mod, "admin_repo")
        assert chat_repo_mod.get_default_gpa_config is admin_repo_mod.get_default_gpa_config

        for method_name in (
            "get_admin_stats",
            "get_admin_overview_details",
            "get_gpa_config",
            "update_gpa_config",
            "reset_gpa_config",
            "get_proactive_config",
            "create_hitl_request",
            "get_hitl_request",
            "list_hitl_requests",
            "decide_hitl_request",
            "list_unnotified_resolved_hitl",
            "ack_student_hitl_notifications",
        ):
            assert hasattr(admin_repo_mod.AdminRepository, method_name)
            assert hasattr(chat_repo_mod.chat_repo, method_name)

    async def test_vector_repo_grouped_aggregation_and_document_crud_with_tenant_isolation(
        self,
        client: TestClient,
        test_db: Any,
    ) -> None:
        assert client is not None and test_db.name == TEST_DB_NAME
        doc_a = "doc_vrepo_split_a"
        doc_b = "doc_vrepo_split_b"
        sv_a = "SV_VREPO_A"
        sv_b = "SV_VREPO_B"
        now = datetime.now(timezone.utc)

        test_db["student_chunks"].delete_many({"metadata.doc_id": {"$in": [doc_a, doc_b]}})
        try:
            test_db["student_chunks"].insert_many(
                [
                    {
                        "chunk_id": f"{doc_a}_c1",
                        "text": "Đoạn 1 tài liệu A.",
                        "embedding": [0.01] * 768,
                        "metadata": {
                            "doc_id": doc_a,
                            "filename": "tai_lieu_a.pdf",
                            "title": "Tài liệu A",
                            "scope": "student",
                            "student_id": sv_a,
                            "chunk_index": 1,
                            "created_at": now,
                        },
                    },
                    {
                        "chunk_id": f"{doc_a}_c0",
                        "text": "Đoạn 0 tài liệu A.",
                        "embedding": [0.01] * 768,
                        "metadata": {
                            "doc_id": doc_a,
                            "filename": "tai_lieu_a.pdf",
                            "title": "Tài liệu A",
                            "scope": "student",
                            "student_id": sv_a,
                            "chunk_index": 0,
                            "created_at": now,
                        },
                    },
                    {
                        "chunk_id": f"{doc_b}_c0",
                        "text": "Đoạn 0 tài liệu B.",
                        "embedding": [0.01] * 768,
                        "metadata": {
                            "doc_id": doc_b,
                            "filename": "tai_lieu_b.pdf",
                            "title": "Tài liệu B",
                            "scope": "student",
                            "student_id": sv_b,
                            "chunk_index": 0,
                            "created_at": now,
                        },
                    },
                ]
            )

            repo = vector_repo_mod.vector_repo

            official_docs = await repo.list_official_documents(limit=50)
            official_by_id = {d["doc_id"]: d for d in official_docs}
            for seed_id in ("ntu_quy_che_2026", "ntu_datn_2026", "ntu_dlib_guide_2026"):
                assert seed_id in official_by_id
                assert official_by_id[seed_id]["total_chunks"] >= 1
                assert official_by_id[seed_id]["scope"] == "official"
            assert doc_a not in official_by_id and doc_b not in official_by_id

            sv_a_docs = await repo.list_student_documents(student_id=sv_a, limit=50)
            sv_a_by_id = {d["doc_id"]: d for d in sv_a_docs}
            assert set(sv_a_by_id.keys()) == {doc_a}
            assert sv_a_by_id[doc_a]["total_chunks"] == 2
            assert sv_a_by_id[doc_a]["student_id"] == sv_a
            assert sv_a_by_id[doc_a]["filename"] == "tai_lieu_a.pdf"

            all_stu_docs = await repo.list_student_documents(student_id=None, limit=200)
            all_stu_ids = {d["doc_id"] for d in all_stu_docs}
            assert doc_a in all_stu_ids and doc_b in all_stu_ids

            list_off = await repo.list_documents(scope="official", limit=50)
            assert all(d.get("scope") != "student" for d in list_off)
            list_stu = await repo.list_documents(scope="student", student_id=sv_a, limit=50)
            assert [d["doc_id"] for d in list_stu] == [doc_a]
            list_all = await repo.list_documents(scope="all", student_id=sv_a, limit=200)
            list_all_ids = {d["doc_id"] for d in list_all}
            assert "ntu_quy_che_2026" in list_all_ids and doc_a in list_all_ids and doc_b not in list_all_ids

            assert await repo.find_document_scope_and_owner(doc_a) == ("student", sv_a)
            assert await repo.find_document_scope_and_owner("ntu_quy_che_2026") == ("official", None)

            scope_a, chunks_a = await repo.get_document_chunks(doc_a)
            assert scope_a == "student"
            assert [c["metadata"]["chunk_index"] for c in chunks_a] == [0, 1]

            modified = await repo.update_document_title(doc_a, "Tiêu đề mới VRepo", scope="student")
            assert modified == 2
            updated_list = await repo.list_student_documents(student_id=sv_a, limit=50)
            assert updated_list[0]["title"] == "Tiêu đề mới VRepo"

            inserted = await repo.replace_document_chunks(
                doc_a,
                [
                    {
                        "chunk_id": f"{doc_a}_rep_0",
                        "text": "Nội dung thay thế VRepo.",
                        "embedding": [0.02] * 768,
                        "metadata": {
                            "doc_id": doc_a,
                            "filename": "tai_lieu_a.pdf",
                            "title": "Tiêu đề mới VRepo",
                            "scope": "student",
                            "student_id": sv_a,
                            "chunk_index": 0,
                            "created_at": now,
                        },
                    }
                ],
                scope="student",
            )
            assert inserted == 1
            _, rep_chunks = await repo.get_document_chunks(doc_a, scope="student")
            assert len(rep_chunks) == 1 and rep_chunks[0]["text"] == "Nội dung thay thế VRepo."

            deleted = await repo.delete_document_by_scope(doc_a, scope="student")
            assert deleted == 1
            assert await repo.find_document_scope_and_owner(doc_a) == (None, None)
            assert set(test_db.list_collection_names()).issubset(ALLOWED_COLLECTIONS)
        finally:
            test_db["student_chunks"].delete_many({"metadata.doc_id": {"$in": [doc_a, doc_b]}})


class TestFrontendModularSplit:
    def test_css_import_cascade_and_subfiles_served(self, client: TestClient) -> None:
        css_res = client.get("/css/style.css")
        assert css_res.status_code == 200
        imports = [line.strip() for line in css_res.text.strip().splitlines() if line.strip()]
        assert imports == [
            '@import url("./tokens.css");',
            '@import url("./layout.css");',
            '@import url("./chat.css");',
            '@import url("./admin.css");',
        ]

        for asset in ("/css/tokens.css", "/css/layout.css", "/css/chat.css", "/css/admin.css"):
            res = client.get(asset)
            assert res.status_code == 200, f"Failed loading {asset}"
            assert len(res.text.strip()) > 0

    def test_classic_defer_scripts_and_split_js_assets_served(
        self,
        client: TestClient,
        test_db: Any,
    ) -> None:
        assert test_db.name == TEST_DB_NAME

        root_html = client.get("/").text
        assert 'type="module"' not in root_html

        expected_student_scripts = [
            '<script src="/js/api.js" defer></script>',
            '<script src="/js/motion.js" defer></script>',
            '<script src="/js/chat/state.js" defer></script>',
            '<script src="/js/chat/sessions.js" defer></script>',
            '<script src="/js/chat/memory_alerts.js" defer></script>',
            '<script src="/js/chat/attachments.js" defer></script>',
            '<script src="/js/main.js" defer></script>',
        ]
        positions = [root_html.index(tag) for tag in expected_student_scripts]
        assert positions == sorted(positions), "Student defer scripts must be ordered before main.js"

        admin_html = client.get("/admin").text
        assert 'type="module"' not in admin_html
        expected_admin_scripts = [
            '<script src="/js/api.js" defer></script>',
            '<script src="/js/motion.js" defer></script>',
            '<script src="/js/admin/state.js" defer></script>',
            '<script src="/js/admin/docs_manager.js" defer></script>',
            '<script src="/js/admin/gpa_editor.js" defer></script>',
            '<script src="/js/admin/traces_viewer.js" defer></script>',
            '<script src="/js/admin/hitl_queue.js" defer></script>',
            '<script src="/js/admin.js" defer></script>',
        ]
        admin_positions = [admin_html.index(tag) for tag in expected_admin_scripts]
        assert admin_positions == sorted(admin_positions), "Admin defer scripts must be ordered before admin.js"

        js_assets = [
            "/js/api.js",
            "/js/motion.js",
            "/js/chat/state.js",
            "/js/chat/sessions.js",
            "/js/chat/memory_alerts.js",
            "/js/chat/attachments.js",
            "/js/main.js",
            "/js/admin/state.js",
            "/js/admin/docs_manager.js",
            "/js/admin/gpa_editor.js",
            "/js/admin/traces_viewer.js",
            "/js/admin/hitl_queue.js",
            "/js/admin.js",
        ]
        for asset in js_assets:
            res = client.get(asset)
            assert res.status_code == 200, f"Failed loading {asset}"
            # Classic defer scripts must not contain ES module top-level import/export statements
            assert not re.search(r"^\s*(?:import|export)\s+", res.text, flags=re.MULTILINE), (
                f"ES module syntax found in classic script {asset}"
            )

        assert set(test_db.list_collection_names()).issubset(ALLOWED_COLLECTIONS)

    def test_uat_css_separation_modal_xl_motion_and_form_hardening(self, client: TestClient) -> None:
        admin_css = client.get("/css/admin.css").text
        chat_css = client.get("/css/chat.css").text
        layout_css = client.get("/css/layout.css").text
        admin_html = client.get("/admin").text
        index_html = client.get("/").text
        motion_js = client.get("/js/motion.js").text
        main_js = client.get("/js/main.js").text

        assert ".chat-header" not in admin_css
        assert "@media (max-width: 1360px)" in chat_css
        assert chat_css.index("@media (max-width: 1360px)") < chat_css.index("@media (max-width: 960px)")

        assert ".modal-dialog-xl" in layout_css
        assert "880px" in layout_css
        assert 'modal-dialog-xl' in admin_html

        assert "killTweensOf(titleEl)" in motion_js
        assert "opacity: 0," not in motion_js[motion_js.index("function swapTitle") : motion_js.index("function animateCounter")]

        assert "dom.btnSendOrStop.disabled = !streaming && !hasText;" in main_js
        assert "gpa-row-${idx}-name" in main_js
        assert "gpa_rows[${idx}][name]" in main_js
        assert "reindexGpaRows()" in main_js
        assert 'id="btn-send-or-stop"' in index_html
