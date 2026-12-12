# Bộ Sơ đồ UML Chuẩn Học thuật — Dự án NTU-EduBot

Thư mục `docs/diagrams/` lưu trữ toàn bộ **13 sơ đồ UML** ở định dạng PlantUML chuẩn (`.puml`, mã hóa UTF-8 không BOM) phục vụ trực tiếp cho báo cáo đồ án tốt nghiệp và quy trình import sang **Visual Paradigm (`.vpp`)**. Toàn bộ tên lớp, hàm, endpoint API, collection MongoDB/Qdrant và luồng xử lý đều bám sát mã nguồn thực tế của hệ thống **NTU-EduBot**.

---

## 1. Danh mục Bộ Sơ đồ (13 files)

| STT | Tên tệp `.puml` | Loại sơ đồ UML | Nội dung chính |
|---|---|---|---|
| 1 | `01_usecase_tong_quat.puml` | Use Case Tổng quát | Toàn cảnh 14 Use Case chính, phân rõ Actor Sinh viên, Quản trị viên (Phòng Giáo vụ) và 4 Hệ thống ngoài (Google Gemini API, Qdrant Vector DB, Langfuse/OTLP Collector, MCP Client). |
| 2 | `02_usecase_chitiet_tra_cuu_chat_ai.puml` | Use Case Chi tiết | Phân rã luồng hỏi đáp RAG/SSE, chọn 4 tab, Guardrails 3 tầng, định tuyến Sub-Agent, Cross-Check 3 trụ cột, 5 AI Tools, Smart Offline Fallback, Voice STT/TTS, quản lý phiên & FastMCP. |
| 3 | `02_usecase_chitiet_quan_ly_tai_lieu.puml` | Use Case Chi tiết | Phân rã tải lên đa phương thức (<= 50MB), Camera OCR, trích xuất PyPDF/python-docx/RapidOCR/Vision, tách đoạn Điều/Khoản, Embedding 768D, lưu kép MongoDB/Qdrant, Fail-Closed file download, khôi phục 3 quy chế gốc & cấu hình GPA. |
| 4 | `02_usecase_chitiet_tai_khoan_phan_quyen.puml` | Use Case Chi tiết | Phân rã đăng nhập Sinh viên (MSSV + PIN), Giáo vụ (PIN), Rate Limiter 10 lần/300s, PBKDF2-SHA256 & HMAC-SHA256, kiểm soát RBAC/Anti-IDOR, xem thống kê/OTEL Traces và quy trình phê duyệt HITL. |
| 5 | `03_activity_tra_cuu_chat_ai.puml` | Activity (Swimlane) | Luồng chính và rẽ nhánh lỗi (403 ownership, chặn Guardrails, ngoài phạm vi, 429/404 Fallback) khi hỏi đáp qua `POST /api/v1/chat/stream`. |
| 6 | `03_activity_nap_tai_lieu_ocr.puml` | Activity (Swimlane) | Luồng tải tệp / quét Camera OCR, kiểm tra định dạng (400), phân quyền (401/403), giới hạn 50MB (413), trích xuất rỗng (422), lưu kép MongoDB/Qdrant và dọn tệp tạm. |
| 7 | `03_activity_xac_thuc_phan_quyen.puml` | Activity (Swimlane) | Luồng đăng nhập Sinh viên & Giáo vụ, kiểm tra `SlidingWindowLoginRateLimiter` (429), PBKDF2/HMAC token và kiểm soát truy cập Anti-IDOR (401/403). |
| 8 | `03_activity_phe_duyet_hitl.puml` | Activity (Swimlane) | Luồng Human-in-the-Loop (HITL) từ khi Sinh viên gửi yêu cầu qua tool `gui_yeu_cau_giao_vu` (`pending_approval`) đến khi Giáo vụ xét duyệt bất biến (404/409/200). |
| 9 | `04_sequence_chat_rag_stream.puml` | Sequence Diagram | Trình tự gọi hàm chi tiết từ `main.js`/`api.js` -> `chat.py` -> `AgentOrchestrator` -> `guardrails.py`/`router.py` -> `sub_agents.py`/`rag_pipeline.py` -> `GeminiLLM`/`dispatch_tool` -> `vector_repo.py`/`chat_repo.py` -> Gemini API. |
| 10 | `04_sequence_upload_ocr_document.puml` | Sequence Diagram | Trình tự xử lý nạp tài liệu & quét Camera từ `main.js`/`admin.js` -> `document.py` -> `file_handler.py` -> `ocr_service.py` -> `text_splitter.py` -> `embedding.py` -> `vector_repo.py`/`qdrant_repo.py` & `Local Disk`. |
| 11 | `04_sequence_auth_login.puml` | Sequence Diagram | Trình tự xác thực cho cả `/api/v1/auth/student/login` và `/api/v1/auth/admin-login` kèm Rate Limiter, PBKDF2-HMAC-SHA256, `HttpOnly cookie` và `sessionStorage`. |
| 12 | `04_sequence_admin_hitl_approval.puml` | Sequence Diagram | Trình tự 3 giai đoạn lập phiếu HITL (`gui_yeu_cau_giao_vu`), tra cứu `/api/v1/admin/approvals` và chốt quyết định `/decision`. |
| 13 | `05_class_diagram.puml` | Class Diagram | Mô hình hướng đối tượng gồm 4 package: `app.models`, `app.db`, `app.services.agent`, `app.services & core` với đầy đủ thuộc tính, phương thức và quan hệ (`<|--`, `<|..`, `*--`, `o--`, `-->`, `..>`). |

---

## 2. Hướng dẫn Import `.puml` vào Visual Paradigm để lưu thành `.vpp`

> **Lưu ý:** Toàn bộ tệp `.puml` đã được thiết kế theo cú pháp chuẩn (không dùng `!theme`/`!include`/`!define`, không gắn mã màu hex vào tên swimlane, `activate`/`deactivate` cân bằng, `package` đơn cấp) để hạn chế tối đa lỗi parser khi import sang Visual Paradigm.

### Cách 1: Import trực tiếp trên Visual Paradigm Desktop (Khuyên dùng)
1. Mở **Visual Paradigm** và tạo hoặc mở dự án báo cáo (`.vpp`).
2. Trên thanh menu, chọn **Tools** -> **Import** -> **PlantUML...** *(hoặc **Project** -> **Import** -> **PlantUML...** tùy phiên bản VP)*.
3. Chọn tệp `.puml` mong muốn (ví dụ `01_usecase_tong_quat.puml`), thiết lập mã hóa **UTF-8** nếu hộp thoại yêu cầu.
4. Nhấn **OK / Import** để Visual Paradigm chuyển đổi thành mô hình UML gốc (Use Case / Activity / Sequence / Class) trong **Model Explorer**.
5. Nếu bố cục tự động còn sát nhau:
   - Chuột phải lên vùng trống sơ đồ -> chọn **Layout** -> **Auto Layout** (hoặc **Hierarchical** / **Orthogonal**).
   - Chọn **File** -> **Save Project As...** để lưu thành tệp `.vpp`.
6. **Xử lý font tiếng Việt (nếu bị ô vuông khi xuất ảnh/PDF):**
   - Vào **Window** -> **Application Options** -> **Diagramming** -> **Shape/Connector Appearance** và đổi font mặc định sang **Arial**, **Segoe UI** hoặc **Times New Roman**.

### Cách 2: Chuyển đổi qua PlantUML Preview / Visual Paradigm Online
1. Cài đặt tiện ích **PlantUML** (by jebbs) trong VS Code để xem trước nhanh bằng tổ hợp phím `Alt + D`.
2. Trên **Visual Paradigm Online** hoặc công cụ **VP PlantUML Editor**, dán nội dung tệp `.puml` -> xuất ra sơ đồ chỉnh sửa được hoặc xuất ảnh vector **SVG / PNG 300 DPI** chèn vào Word/LaTeX.

---

## 3. Bảng Ánh xạ Sơ đồ với Mã nguồn Thực tế

| Tệp sơ đồ `.puml` | Backend Routers & Core | Services & Repositories | Frontend & Scripts liên quan |
|---|---|---|---|
| `01_usecase_tong_quat.puml` | `backend/app/main.py`<br>`backend/app/api/router.py`<br>`backend/app/mcp_server.py` | Toàn bộ `backend/app/services/*`<br>và `backend/app/db/repositories/*` | `frontend/index.html`<br>`frontend/admin.html`<br>`frontend/js/api.js` |
| `02_usecase_chitiet_tra_cuu_chat_ai.puml` | `backend/app/api/v1/chat.py`<br>`backend/app/api/v1/voice.py`<br>`backend/app/mcp_server.py` | `services/agent/orchestrator.py`<br>`services/agent/router.py`<br>`services/agent/sub_agents.py`<br>`services/agent/guardrails.py`<br>`services/rag/rag_pipeline.py`<br>`services/llm/llm.py`<br>`services/voice_service.py` | `frontend/js/main.js`<br>`frontend/js/api.js`<br>`frontend/index.html` |
| `02_usecase_chitiet_quan_ly_tai_lieu.puml` | `backend/app/api/v1/document.py`<br>`backend/app/api/v1/chat.py` (`/gpa-config*`) | `services/ocr_service.py`<br>`utils/file_handler.py`<br>`utils/text_splitter.py`<br>`services/rag/embedding.py`<br>`services/agent/prompt_cache.py`<br>`db/repositories/vector_repo.py`<br>`db/repositories/qdrant_repo.py` | `frontend/js/main.js`<br>`frontend/js/admin.js`<br>`frontend/js/api.js` |
| `02_usecase_chitiet_tai_khoan_phan_quyen.puml` | `backend/app/api/v1/auth.py`<br>`backend/app/api/v1/admin.py`<br>`backend/app/core/security.py`<br>`backend/app/core/telemetry.py` | `db/repositories/chat_repo.py`<br>`services/agent/tools/handlers.py` (`gui_yeu_cau_giao_vu`) | `frontend/js/main.js`<br>`frontend/js/admin.js`<br>`frontend/js/api.js` |
| `03_activity_tra_cuu_chat_ai.puml` | `backend/app/api/v1/chat.py` (`chat_stream_endpoint`, `_enforce_chat_session_ownership`) | `orchestrator.py`, `guardrails.py`, `router.py`, `sub_agents.py`, `rag_pipeline.py`, `reranker.py`, `llm.py`, `prompt_cache.py`, `key_manager.py`, `vector_repo.py`, `chat_repo.py` | `frontend/js/main.js` (`handleSendOrStop`)<br>`frontend/js/api.js` (`streamChat`) |
| `03_activity_nap_tai_lieu_ocr.puml` | `backend/app/api/v1/document.py` (`upload_document`, `scan_camera_document`, `_resolve_upload_scope_and_student`) | `file_handler.py` (`save_temp_file`), `ocr_service.py`, `voice_service.py`, `text_splitter.py`, `embedding.py`, `vector_repo.py`, `qdrant_repo.py`, `prompt_cache.py` | `frontend/js/main.js` (`handleFileUpload`)<br>`frontend/js/admin.js` (`handleOfficialUpload`)<br>`frontend/js/api.js` |
| `03_activity_xac_thuc_phan_quyen.puml` | `backend/app/api/v1/auth.py` (`SlidingWindowLoginRateLimiter`, `admin_login`, `student_auth_login`)<br>`backend/app/core/security.py` | `db/repositories/chat_repo.py` (`authenticate_or_provision_student`, `get_student`) | `frontend/js/main.js` (`handleStudentLoginSubmit`)<br>`frontend/js/admin.js` (`handleLoginSubmit`)<br>`frontend/js/api.js` |
| `03_activity_phe_duyet_hitl.puml` | `backend/app/api/v1/admin.py` (`list_admin_approvals`, `decide_admin_approval`)<br>`backend/app/core/security.py` (`require_admin`) | `services/agent/tools/registry.py` (`dispatch_tool`)<br>`services/agent/tools/handlers.py` (`gui_yeu_cau_giao_vu`)<br>`db/repositories/chat_repo.py` (`create_hitl_request`, `list_hitl_requests`, `decide_hitl_request`) | `frontend/js/admin.js` (`loadApprovals`, `handleApprovalListClick`)<br>`frontend/js/api.js` |
| `04_sequence_chat_rag_stream.puml` | `backend/app/api/v1/chat.py` (`POST /api/v1/chat/stream`) | `orchestrator.py`, `guardrails.py`, `router.py`, `sub_agents.py`, `rag_pipeline.py`, `llm.py`, `tools/registry.py`, `vector_repo.py`, `chat_repo.py` | `frontend/js/main.js` (`handleSendOrStop`)<br>`frontend/js/api.js` (`streamChat`) |
| `04_sequence_upload_ocr_document.puml` | `backend/app/api/v1/document.py` (`POST /api/v1/documents/upload`, `/scan-camera`) | `security.py`, `file_handler.py`, `ocr_service.py`, `text_splitter.py`, `embedding.py`, `prompt_cache.py`, `vector_repo.py`, `qdrant_repo.py` | `frontend/js/main.js` (`handleFileUpload`)<br>`frontend/js/admin.js` (`handleOfficialUpload`)<br>`frontend/js/api.js` |
| `04_sequence_auth_login.puml` | `backend/app/api/v1/auth.py` (`POST /api/v1/auth/student/login`, `/admin-login`) | `core/security.py` (`verify_admin_pin`, `create_admin_token`, `verify_student_pin`, `hash_student_pin`, `create_student_token`)<br>`db/repositories/chat_repo.py` | `frontend/js/main.js` (`handleStudentLoginSubmit`)<br>`frontend/js/admin.js` (`handleLoginSubmit`)<br>`frontend/js/api.js` |
| `04_sequence_admin_hitl_approval.puml` | `backend/app/api/v1/admin.py` (`GET /api/v1/admin/approvals`, `POST .../decision`) | `services/llm/llm.py`, `services/agent/tools/registry.py`, `services/agent/tools/handlers.py`, `db/repositories/chat_repo.py` | `frontend/js/admin.js` (`loadApprovals`, `handleApprovalListClick`)<br>`frontend/js/api.js` |
| `05_class_diagram.puml` | `backend/app/models/chat_model.py`<br>`backend/app/models/doc_model.py`<br>`backend/app/core/key_manager.py`<br>`backend/app/core/telemetry.py` | `db/mongodb.py`, `chat_repo.py`, `vector_repo.py`, `qdrant_repo.py`, `orchestrator.py`, `sub_agents.py`, `router.py`, `injection_classifier.py`, `prompt_cache.py`, `rag_pipeline.py`, `embedding.py`, `reranker.py`, `llm.py`, `ocr_service.py`, `voice_service.py`, `text_splitter.py` | `backend/app/api/v1/auth.py` (`SlidingWindowLoginRateLimiter`) |
