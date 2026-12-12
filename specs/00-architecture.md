# 00 — Kiến trúc Tổng thể, Hạ tầng & Cơ sở dữ liệu (NTU-EduBot)

> **Trạng thái tài liệu:** `v1.0 — Đã chốt (Approved)`
> **Phạm vi tài liệu:** Đặc tả hiện trạng ("as-is"), các điểm đang rối, **Đặc tả đích đã chốt ("to-be")** và **Lộ trình triển khai 3 giai đoạn** của NTU-EduBot (`backend/`, `frontend/`, `scripts/`, `run*.bat`, `.agent/rules/constitution.md`). Không chứa thông tin bí mật thực tế (API key/URI).

---

## 1. Tổng quan Hệ thống & Ràng buộc Constitution

**NTU-EduBot** là hệ thống trợ lý học vụ AI phục vụ sinh viên và cán bộ giáo vụ Trường Đại học Nguyễn Trãi (NTU), hỗ trợ hỏi đáp quy chế đào tạo theo cơ chế RAG (Retrieval-Augmented Generation), đối chiếu chéo 3 trụ cột (tài liệu sinh viên tải lên vs. quy chế chính thức vs. công thức GPA), nhận diện giọng nói (STT/TTS) và quét/OCR tài liệu đa phương thức.

### Tech Stack bắt buộc (`.agent/rules/constitution.md`)
- **Backend:** Python, FastAPI + Uvicorn (ASGI), MongoDB (Motor async driver), Google Gemini API (`google-genai`), Local Hybrid Reranker (thuần Python: Cosine + Keyword boost). Không tự ý thêm thư viện nặng vào `backend/requirements.txt`.
- **Frontend:** Vanilla HTML, CSS, JavaScript (`frontend/index.html`, `admin.html`, `css/style.css`, `js/api.js`, `js/main.js`, `js/voice.js`, `js/admin.js`). Cấm chuyển sang React/Vue/Tailwind hoặc bundler (Webpack/Vite). Mọi lời gọi `fetch` phải tập trung qua `frontend/js/api.js`.
- **Quy trình Spec-Driven Development:** Spec trước, Code sau; tác vụ chạm >= 2 file phải được duyệt kế hoạch; hoàn thành nhiệm vụ gắn với bộ test (`test_ai_services.py`, `test_api_layer.py`, `test_rag_e2e.py`), sạch console UI và chạy `python scripts/update_map_and_allcode.py`.

### Sơ đồ Kiến trúc Tổng thể

```mermaid
flowchart TD
    User["Sinh viên / Cán bộ Giáo vụ (Browser)"]
    FE_Chat["Student Portal (GET / -> index.html, main.js, voice.js)"]
    FE_Admin["Admin Portal (GET /admin -> admin.html, admin.js)"]
    API_JS["API Client (frontend/js/api.js)"]

    FastAPI["FastAPI Monolith (backend/app/main.py :8000)"]
    Router["API v1 Router (/api/v1)"]
    ChatAPI["chat.py (/api/v1/chat/*)"]
    DocAPI["document.py (/api/v1/documents/*)"]
    VoiceAPI["voice.py (/api/v1/voice/*)"]

    RAG["RAG Pipeline & 3-Pillar Cross-Check"]
    OCR["3-Tier OCR + OCR.space"]
    KeyMgr["GeminiKeyManager (Round-Robin + Cooldown)"]

    Mongo["MongoDB (ntu_edubot_db - 7 Collections)"]
    Disk["Local Disk (data_storage/ & backend/data_temp/)"]
    ExtAI["External APIs (Gemini API, api.ocr.space)"]

    User --> FE_Chat
    User --> FE_Admin
    FE_Chat --> API_JS
    FE_Admin --> API_JS
    API_JS -->|"REST JSON / SSE / Multipart"| FastAPI
    FastAPI --> Router
    Router --> ChatAPI
    Router --> DocAPI
    Router --> VoiceAPI
    ChatAPI --> RAG
    DocAPI --> OCR
    VoiceAPI --> KeyMgr
    RAG --> KeyMgr
    OCR --> KeyMgr
    RAG --> Mongo
    DocAPI --> Mongo
    DocAPI --> Disk
    KeyMgr --> ExtAI
    RAG --> ExtAI
    OCR --> ExtAI
```

---

## 2. Runtime Topology & Startup Scripts

### 2.1 FastAPI Monolithic ASGI (`backend/app/main.py`)
- Ứng dụng chạy đơn tiến trình qua Uvicorn tại `0.0.0.0:8000` (`main.py:49-56`), cung cấp OpenAPI tại `/docs` và `/redoc` (`main.py:53-54`).
- **Tích hợp API & Static Frontend (`main.py:24-25, 61-138`):**
  - `BASE_DIR` trỏ về gốc repo (`e:\NTU-Edubot`), `FRONTEND_DIR = BASE_DIR / "frontend"`.
  - Mount router API tại `/api/v1` (`backend/app/api/router.py:5-10`): `/api/v1/chat`, `/api/v1/documents`, `/api/v1/voice`.
  - Mount thư mục tĩnh qua `StaticFiles`: `/assets`, `/css`, `/js` (`main.py:65-75`).
  - Phục vụ HTML trực tiếp bằng `HTMLResponse` kèm header chống cache `Cache-Control: no-store, no-cache, must-revalidate, max-age=0`:
    - `GET /` -> `frontend/index.html` (`main.py:78-99`)
    - `GET /admin` -> `frontend/admin.html` (`main.py:102-128`)
    - `GET /favicon.ico` -> `frontend/assets/favicon.ico` hoặc `204 No Content` (`main.py:131-137`)
    - `GET /health` -> kiểm tra `ping` MongoDB (timeout 1.5s) + `key_manager.total_keys` (`main.py:140-192`)
- **Lifespan Hooks (`main.py:28-46`):**
  - Startup: gọi `await connect_to_mongo()`, sau đó gọi `await chat_repo.cleanup_duplicate_generic_sessions()`. Nếu kết nối MongoDB thất bại, hệ thống chỉ ghi warning và tiếp tục khởi động ở trạng thái degraded.
  - Shutdown: gọi `await close_mongo_connection()`.

### 2.2 So sánh Startup Scripts (`run.bat` vs `run_edubot.bat`)
Cả hai script đặt tại thư mục gốc và có logic gần như trùng lặp hoàn toàn:
- Tự tạo/kích hoạt `.venv`, cài `backend/requirements.txt`, cấu hình `PYTHONPATH`, `cd` vào `backend/`, kiểm tra `ntu_quy_che_2026` trong MongoDB (nếu thiếu thì chạy `seed_ntu_data.py`), lấy LAN IPv4 qua UDP socket tới `8.8.8.8:80`, mở trình duyệt `http://localhost:8000` sau 3 giây và khởi chạy `uvicorn app.main:app --reload --host 0.0.0.0 --port 8000`.
- **Điểm khác biệt:** `run.bat:74` in thêm URL `/admin`, trong khi `run_edubot.bat:63-70` không in URL này. `README.md:195,204` và `scripts/update_map_and_allcode.py:182` chỉ nhắc tới `run_edubot.bat`; `run.bat` không có tài liệu hướng dẫn dù vẫn được track trên Git.
- **Lỗi dùng chung ở cả 2 script:**
  - Hardcode `MongoClient('mongodb://localhost:27017')` và `db['ntu_edubot_db']` (`run.bat:54`, `run_edubot.bat:46`), bỏ qua cấu hình trong `.env`.
  - Không chạy `setup_local_mongo.py` để tạo index (mâu thuẫn với `README.md:208`).
  - Khai báo biến thừa `UVICORN_EXE` (`run.bat:13`, `run_edubot.bat:11`) không dùng tới.

---

## 3. Storage Layout (Lưu trữ tệp cục bộ)

| Thư mục | Nguồn cấu hình | Vai trò | Hiện trạng thực tế |
|---|---|---|---|
| `data_storage/` | `settings.DATA_STORAGE_DIR` (`config.py:77-80`); bị hardcode độc lập ở `document.py:35`, `seed_ntu_data.py:24` | Kho lưu tệp gốc phục vụ xem trước trực tiếp trên trình duyệt (`GET /api/v1/documents/{doc_id}/file`) | Chứa `.gitkeep`, 3 file seed (`ntu_quy_che_2026.txt`, `ntu_dlib_guide_2026.txt`, `ntu_datn_2026.txt`) và **48 file tải lên `doc_<hex>.*`** tích tụ (`.txt`, `.docx`, `.jpg`, `.png`). Git ignore trừ `.gitkeep` (`.gitignore:58-60`). |
| `backend/data_temp/` | `settings.UPLOAD_DIR` (`config.py:73-76`) | Bộ đệm tạm trong lúc OCR/chunking (`save_temp_file` gắn tiền tố `{uuid8}_{sanitized_name}`) | Hiện chỉ có `.gitkeep`. Git ignore trừ `.gitkeep` (`.gitignore:54-56`). |
| `backend/data_sample/` | Đường dẫn tĩnh | Dữ liệu quy chế gốc NTU dùng để seed & restore | 3 file UTF-8: `quy_che_dao_tao_ntu.txt` (24,304 B), `quy_dinh_dlib_ntu.txt` (7,199 B), `quy_dinh_datn_hoc_thuat_ntu.txt` (7,079 B). |

---

## 4. Lược đồ MongoDB & Cơ chế Tìm kiếm Vector

Cơ sở dữ liệu mặc định: `ntu_edubot_db`. **Lưu ý:** các index chỉ được tạo khi chạy thủ công `backend/setup_local_mongo.py`; FastAPI app không tự đảm bảo index lúc startup.

### 4.1 Chi tiết 7 Collections

| # | Collection | Cấu hình / Vị trí | Trường dữ liệu (Tên & Kiểu chính xác) | Indexes (`setup_local_mongo.py`) | Trạng thái sử dụng thực tế |
|---|---|---|---|---|---|
| 1 | `document_chunks` | `settings.VECTOR_COLLECTION` (`vector_repo.py:149`, `doc_model.py:7-35`) | `chunk_id` (`str`, vd `{doc_id}_chunk_0001`), `text` (`str`), `embedding` (`List[float]`, 768D), `metadata`: `{doc_id, filename, title, article, clause, page_number, scope ("official"), student_id (None/unset), section_path, chunk_index (int), created_at (datetime UTC)}` | `idx_metadata_doc_id` (`metadata.doc_id` ASC), `idx_chunk_id` (`chunk_id` ASC, unique), `idx_metadata_scope` (`metadata.scope` ASC) (`L64-66`) | Chứa chunks quy chế chính thức NTU (`scope="official"`). |
| 2 | `student_chunks` | `settings.STUDENT_VECTOR_COLLECTION` (`vector_repo.py:155`, `doc_model.py:7-35`) | Giống `document_chunks`, với `metadata.scope = "student"` và `metadata.student_id = <MSSV>` | `idx_stu_metadata_doc_id`, `idx_stu_chunk_id` (unique), `idx_stu_metadata_student_id`, `idx_stu_metadata_scope` (`L77-80`) | Chứa tài liệu cá nhân của sinh viên. Thiếu index trên `metadata.created_at` và `metadata.chunk_index` dù `vector_repo.py:499,518,526,533,541` sort theo 2 trường này. |
| 3 | `chat_histories` | `settings.CHAT_COLLECTION` (`chat_repo.py:77,177-185`) | `session_id` (`str`), `student_id` (`str`), `role` (`"user"`\|`"assistant"`), `content` (`str`), `sources` (`List[Dict]`), `timestamp` (`datetime UTC`) | `idx_session_id` (`session_id` ASC — dư thừa), `idx_session_timestamp` (`session_id` ASC, `timestamp` ASC) (`L177-181`) | Mỗi tin nhắn là 1 document. Tin nhắn phiên tạm (`temp_*`) hoặc chưa có `student_id` không được lưu (`chat_repo.py:171`). |
| 4 | `chat_sessions` | Hardcode `"chat_sessions"` (`chat_repo.py:83,126-136,241-251`) | `session_id` (`str`), `title` (`str`), `is_pinned` (`bool`), `created_at` (`datetime UTC`), `updated_at` (`datetime UTC`), `message_count` (`int`), `student_id` (`Optional[str]`), `is_deleted` (`bool`), `deleted_at` (`Optional[datetime UTC]`). (`days_remaining` tính lúc đọc ở `L361`.) | `idx_sessions_id` (unique), `idx_sessions_is_deleted`, `idx_sessions_student_id`, `idx_sessions_pinned_updated` (`is_pinned` DESC, `updated_at` DESC) (`L192-198`) | Quản lý metadata phiên chat, ghim và thùng rác. Nhánh upsert của `update_session` (`L406-415`) thiếu `student_id`. |
| 5 | `students` | Hardcode `"students"` (`chat_repo.py:89,607-614`, `chat_model.py:147-161`) | `student_id` (`str`), `full_name` (`str`), `faculty` (`str`, mặc định `"Công nghệ Thông tin"`), `role` (`"student"`\|`"admin"`), `created_at` (`datetime UTC`), `last_active` (`datetime UTC`) | `idx_students_student_id` (unique), `idx_students_role`, `idx_students_last_active` (`L209-211`) | Hồ sơ sinh viên/admin đăng nhập và thống kê Admin. |
| 6 | `system_configs` | Hardcode `"system_configs"` (`chat_repo.py:95`, `chat_model.py:196-236`, `setup_local_mongo.py:228-260`) | `config_id` (`"ntu_gpa_config"`), `process_weight` (`int`, 40), `final_weight` (`int`, 60), `grade_scale` (`List[{grade, min_score10, max_score10, gpa4, label}]`), `scholarship_rules` (`{min_credits, xuat_sac_gpa, ...}`), `updated_at` (`datetime UTC`) | `idx_configs_config_id` (`config_id` ASC, unique) (`L222`) | **HỎNG LÚC RUNTIME:** được seed bởi `setup_local_mongo.py:226-261` và có property `system_configs_collection` (`chat_repo.py:92-95`), nhưng `ChatRepository` **thiếu hoàn toàn** `get_gpa_config()`, `update_gpa_config()`, `reset_gpa_config()`. |
| 7 | `academic_records` | Hardcode `"academic_records"` (`setup_local_mongo.py:32,265-275`, `seed_ntu_data.py:71`, `test_rag_e2e.py:98`) | **Chưa định nghĩa schema trong mã nguồn.** | `idx_acad_student_id`, `idx_acad_semester` (`L273-274`) | **Dead/Chưa triển khai:** chỉ tạo collection và index, chưa từng được `backend/app/` đọc hoặc ghi. |

### 4.2 Vector Search vs Local Hybrid Fallback (`vector_repo.py`)
- **Luồng chính (`vector_repo.py:212-339`):** Chạy MongoDB Atlas `$vectorSearch` (`index=settings.VECTOR_INDEX_NAME`, `path="embedding"`, `numCandidates=max(top_k*10, 50)`) song song trên `document_chunks` (`limit=top_k*2`) và `student_chunks` (`limit=top_k`). Không có script nào tạo Atlas Vector Search index trong repo; trên MongoDB Local bước này thất bại và chuyển sang fallback.
- **Luồng Fallback (`vector_repo.py:354-469`):** `_local_vector_search_fallback` tải tối đa **5.000** chunks từ `document_chunks` + **2.000** chunks từ `student_chunks` (bao gồm mảng 768D `embedding`) vào RAM Python để tính `cosine_similarity` (`L39-51`) kết hợp `calculate_vietnamese_keyword_score` (`L60-139`: khớp `Điều N` +0.50, `Khoản N` +0.25, 26 `DOMAIN_PHRASES` tối đa +0.40, trùng từ tối đa +0.35).
- **Trộn điểm Hybrid (`vector_repo.py:324-335, 440-455`):** Loại mọi chunk có `kw_score < 0.22` (hoặc `< 0.15` với `scope == "student"`), tính `combined = 0.20 * vector_or_cos + 0.80 * kw_score`, rồi kéo tuyến tính vào `[0.72, 0.98]` qua `0.72 + 0.26 * min(combined, 1.0)`.

### 4.3 Cơ chế Soft-Delete 30 ngày (`chat_repo.py`)
- **Không sử dụng MongoDB TTL Index** trên `chat_sessions.deleted_at`.
- `soft_delete_session` (`chat_repo.py:423-452`) gán `is_deleted=True, deleted_at=now, updated_at=now`, giữ nguyên tin nhắn trong `chat_histories`.
- **Dọn dẹp lười (Lazy Purge):** Chỉ chạy khi gọi `list_sessions(status="trash", student_id=...)` (`chat_repo.py:325-339`), xóa tối đa 200 phiên có `deleted_at < now - 30 ngày` cùng `chat_histories` tương ứng. Sinh viên không mở Thùng rác sẽ không bao giờ bị xóa phiên cũ.

---

## 5. Cấu hình Môi trường, Key Rotation & Bảo mật

### 5.1 Đối chiếu `config.py`, `.env.example` và `.env`
`Settings` (`backend/app/core/config.py:19-142`) đọc `env_file=(str(BACKEND_DIR / ".env"), ".env", "backend/.env")` với `extra="ignore"`.

| Biến trong `config.py` | Alias hỗ trợ | Mặc định (`config.py`) | Có trong `.env.example`? | Có tên biến trong `backend/.env`? | Sai lệch / Ghi chú |
|---|---|---|---|---|---|
| `APP_NAME` | `APP_NAME` | `"NTU EduBot API"` | Có | Có | Khớp |
| `DEBUG` | `DEBUG` | `False` | **Không** | **Không** | Chưa khai báo mẫu trong `.env.example` |
| `MONGODB_URI` | `MONGODB_URI`, `MONGO_URI` | `"mongodb://localhost:27017"` | Có (`MONGO_URI`) | Có (`MONGO_URI`) | Lệch tên chính vs alias |
| `DB_NAME` | `DB_NAME`, `MONGO_DB_NAME` | `"ntu_edubot_db"` | Có (`MONGO_DB_NAME`) | Có (`MONGO_DB_NAME`) | Lệch tên chính vs alias |
| `VECTOR_COLLECTION` | `VECTOR_COLLECTION` | `"document_chunks"` | Có | Có | Khớp |
| `STUDENT_VECTOR_COLLECTION` | `STUDENT_VECTOR_COLLECTION` | `"student_chunks"` | **Không** | **Không** | Thiếu trong `.env.example`; `chat_repo.py:197` hardcode chuỗi `"student_chunks"` |
| `CHAT_COLLECTION` | `CHAT_COLLECTION` | `"chat_histories"` | Có | Có | Khớp |
| `VECTOR_INDEX_NAME` | `VECTOR_INDEX_NAME` | `"vector_index"` | Có | Có | Khớp |
| `GEMINI_API_KEYS` | `GEMINI_API_KEYS` | `[]` | Có (CSV) | Có | Nhận CSV hoặc JSON array (`config.py:96-114`) |
| `UPLOAD_DIR` | `UPLOAD_DIR` | `backend/data_temp` | **Không** | **Không** | Validator tự tạo thư mục lúc import (`config.py:116-122`) |
| `DATA_STORAGE_DIR` | `DATA_STORAGE_DIR` | `<repo_root>/data_storage` | **Không** | **Không** | Bị `document.py:35` & `seed_ntu_data.py:24` bỏ qua |
| `EMBEDDING_MODEL` | `EMBEDDING_MODEL` | **`"gemini-embedding-001"`** | **`"text-embedding-004"`** | Có | **Lệch:** `embedding.py:12` ép 768D; `gemini-embedding-001` mặc định 3072D bị cắt cụt không re-normalize |
| `LLM_MODEL` | `LLM_MODEL` | **`"gemini-3.8-flash"`** | **`"gemini-2.5-flash"`** | Có | **Mặc định sai:** model `gemini-3.8-flash` không tồn tại |

### 5.2 Key Rotation (`backend/app/core/key_manager.py`)
- Singleton `GeminiKeyManager` đồng bộ luồng bằng `threading.RLock` (`key_manager.py:15-320`).
- Chọn key theo vòng tròn (`get_next_key`, `L128-164`) trong các key không bị cooldown; nếu toàn bộ đang cooldown thì chọn key hết hạn sớm nhất.
- Phát hiện lỗi `429` / `resource_exhausted` / `quota` (`L195-218`) để đánh dấu cooldown mặc định 60 giây (`mark_cooldown`, `L89-114`).
- Lưu cache `google.genai.Client` theo từng key (`_clients`, `L247-262`). Thuộc tính `valid_aiza_keys` (`L281-289`) lọc key bắt đầu bằng `"AIza"`; nếu không có key hợp lệ, các dịch vụ AI chuyển thẳng sang Smart Offline Fallback.

### 5.3 Tư thế Bảo mật, CORS & Xác thực (`backend/app/core/security.py`)
- **CORS (`security.py:26-42`):** Cấu hình `allow_origins=["*"]` kết hợp `allow_credentials=True`, `allow_methods=["*"]`, `allow_headers=["*"]`, `expose_headers=["*"]`.
- **Xác thực / Phân quyền (Auth/RBAC):** **HOÀN TOÀN KHÔNG CÓ.** Không tồn tại JWT, OAuth, cookie phiên hay `Depends` kiểm tra quyền trên bất kỳ route nào. `POST /api/v1/chat/student-login` (`chat.py:35-55`) nhận trực tiếp `role` từ client (`"student"` hoặc `"admin"`) không cần mật khẩu (`chat_repo.py:602-625`). Toàn bộ route `/admin` và dữ liệu các sinh viên khác đều mở công khai (IDOR).
- **Dead validation code (`security.py:50-273`):** 9 hàm (`validate_upload_file`, `validate_file_size`, `validate_session_id`, `validate_student_id`, `validate_chat_query`, `sanitize_text`, `get_client_ip`, `is_allowed_file_extension`, `sanitize_filename`) **chưa từng được import/gọi** ở bất kỳ endpoint nào (chỉ có `setup_cors` được `main.py:13` dùng).

---

## 6. Dependencies & Hiện trạng Kiểm thử

### 6.1 `backend/requirements.txt` vs Imports thực tế
- **Đầy đủ & đang dùng:** `fastapi>=0.115.0`, `uvicorn[standard]>=0.30.0`, `motor>=3.6.0`, `pymongo>=4.9.0`, `google-genai>=1.0.0`, `pydantic>=2.9.0`, `pydantic-settings>=2.5.0`, `pypdf>=5.0.0`, `python-multipart>=0.0.12`, `httpx>=0.27.2`, `Pillow>=10.4.0`, `python-docx>=1.1.2`.
- **Dư thừa:** `python-dotenv>=1.0.1` (`requirements.txt:9`) không được import ở đâu (`pydantic-settings` tự đọc `.env`).
- **Thiếu khai báo (optional runtime imports):**
  - `openpyxl` (dùng trong `document.py:61`, có fallback `zipfile` + XML).
  - `rapidocr-onnxruntime` (dùng cho Tier-2 offline OCR trong `ocr_service.py:43`).

### 6.2 Hiện trạng Bộ Test (`test_ai_services.py`, `test_api_layer.py`, `test_rag_e2e.py`)
- **Không cô lập môi trường test:** Cả 3 file đều là script chạy trực tiếp vào **MongoDB thật (`ntu_edubot_db`)** và API bên ngoài thật, không có fixture `pytest` hay DB test tách biệt.
- **Tác dụng phụ phá dữ liệu:** `test_rag_e2e.py:209-213` sửa tiêu đề `ntu_quy_che_2026` qua `PATCH` trong DB thật và **không hoàn trả lại**.
- **Khoảng trống kiểm thử & Drift:**
  - `test_api_layer.py` không test `/gpa-config*` (nên bỏ sót lỗi thiếu 3 method ở `ChatRepository`), `/student-login`, `/admin-overview-details`, `/sessions/export-json`, `/sessions/import-json`, `/sessions/trash/empty`, `/documents/scan-camera`, `PATCH /documents/{id}`, `/voice/transcribe`.
  - Chưa có unit test cho `key_manager.py`, `security.py`, `file_handler.py`, `text_splitter.py`, `vector_repo.py`, `chat_repo.py`, cô lập đa người dùng hay hết hạn thùng rác 30 ngày.
  - `test_rag_e2e.py:3` ghi "4 hạng mục" nhưng cài 6; `L92-99` kiểm tra `academic_records` (collection chết) nhưng bỏ sót `system_configs`; `L139-227, 491-534` kiểm tra bằng substring trên file CSS/HTML/JS rất dễ gãy.
  - `test_api_layer.py:15, 205-207` khởi tạo `TestClient(app)` mức module rồi gán lại `global client` trong `main()`, gây lỗi nếu chạy trực tiếp bằng `pytest`.

---

## 7. Tổng hợp Các điểm đang rối & Rủi ro

### Mức độ P0 — Khẩn cấp (Lộ bí mật, Lỗi bảo mật nghiêm trọng, Crash/Mất dữ liệu)
1. **Rò rỉ `backend/.env` nguyên văn trong `allcode.txt` và đang bị Git track:**
   - `scripts/update_map_and_allcode.py:30-36, 65, 87-91` chỉ bỏ qua thư mục ẩn (`d.startswith(".")`), không bỏ qua file `.env` trong `IGNORED_FILES`. Kết quả là `allcode.txt:514-540` (`FILE 3/58: backend/.env`) chứa toàn bộ API key và URI thật.
   - `.gitignore:29-30` ghi nhầm `codeall.txt` thay vì `allcode.txt`, khiến `allcode.txt` và `map.txt` nằm trong danh sách theo dõi Git (`git ls-files`).
2. **Không có Auth/RBAC & Bảo vệ tài liệu gốc:**
   - Toàn bộ trang `/admin`, các endpoint thống kê/GPA/nạp-xóa tài liệu, và đăng nhập `role="admin"` đều mở tự do không cần mật khẩu/token.
   - `DELETE /api/v1/documents/{doc_id}` (`document.py:915-950`) không kiểm tra `NTU_PROTECTED_DOC_ID = "ntu_quy_che_2026"` dù `document.py:4,31` và `README.md:320` tuyên bố chỉ đọc.
   - `empty_trash(student_id=None)` (`chat_repo.py:514-530`) và `export_student_data(student_id=None)` (`L709-739`) xóa/xuất dữ liệu của **tất cả** sinh viên; `clear_all_sessions` (`L492-497`) xóa lây cả phiên `student_id: None`.
3. **Rò rỉ dữ liệu chéo giữa các sinh viên (`vector_repo.py:529-543`):**
   - Trong `get_student_uploaded_context`, nếu `active_doc_ids` và `student_id` không có kết quả, nhánh fallback truy vấn `student_chunks` chỉ lọc `{"metadata.scope": "student"}` **không lọc `student_id`**, trả về tài liệu cá nhân mới nhất của một sinh viên khác!
4. **Thiếu 3 phương thức GPA trên `ChatRepository` gây HTTP 500 liên tục:**
   - `chat.py:686, 709, 729` và `rag_pipeline.py:630` gọi `get_gpa_config()`, `update_gpa_config()`, `reset_gpa_config()`, nhưng `chat_repo.py` chưa cài đặt bất kỳ hàm nào trong số này (`AttributeError`).
5. **`setup_local_mongo.py:157-159` xóa sạch quy chế do Admin nạp:**
   - Lệnh `chunks_coll.delete_many({"metadata.doc_id": {"$nin": official_doc_ids}})` xóa vĩnh viễn mọi tài liệu chính thức không nằm trong 3 ID hạt giống cứng. Script này cũng hardcode tên file cá nhân developer (`L115-116`) và MSSV `"22110001"` (`L130`).
6. **Upload không giới hạn dung lượng gây DoS RAM (`file_handler.py:109, 179`):**
   - `await file.read()` nạp toàn bộ file vào RAM mà không gọi `validate_upload_file()` (`security.py:105`).

### Mức độ P1 — Cao (Sai lệch logic, Nghẽn hiệu năng, Hỏng dữ liệu)
7. **Mất nội dung & sai trích dẫn trong `text_splitter.py`:**
   - `build_docx_outline_and_sections` (`L99-113`) coi mọi dòng `^\d+\.\s+\S+` là tiêu đề cấp 3 và `continue` mà không đưa vào văn bản đoạn, làm các mục đánh số liên tiếp ghi đè và **biến mất**.
   - `split_document` (`L292`) đẩy mọi `.docx` hoặc file có `#`/bảng vào `_split_docx_with_outline_and_tables` (`L526-527`), gán cứng `article=None, clause=None`, mất trích dẫn `Điều/Khoản`. `RecursiveCharacterTextSplitter._split` (`L178`) thiếu kiểm tra `chunk_overlap < chunk_size`.
8. **Sai lệch model mặc định & cắt vector không chuẩn hóa (`config.py:84-88`, `embedding.py:12,48-50`):**
   - `LLM_MODEL="gemini-3.8-flash"` (không tồn tại) và `EMBEDDING_MODEL="gemini-embedding-001"` (3072D bị cắt về 768D không re-normalize).
9. **Chặn Event Loop bằng Sync Disk/CPU I/O trong `async def`:**
   - `main.py:83,107` (`read_text()`), `file_handler.py:110,143,180,184` (`open().write()`), `document.py:258,288,437,443,860` (`shutil.copy2`, `Image.open`), `vector_repo.py:386-458` (tải tới 7.000 chunk + cosine Python đồng bộ), `embedding.py:58-75` (768 vòng SHA-256).
10. **Truy vấn N+1 & quét Regex mỗi lần mở Sidebar (`chat_repo.py:340-346, 535-573`):**
    - `list_sessions(status="active")` gọi `cleanup_duplicate_generic_sessions()` mỗi lượt tải, quét `$regex` tới 300 phiên rồi truy vấn N+1 vào `chat_histories`.
11. **Lỗi Atlas `$vectorSearch` post-filter & Hybrid score (`vector_repo.py:250-265, 326-329, 442-455`):**
    - Giới hạn `limit: top_k` trên `student_chunks` chạy trước `$match` `student_id`; cơ chế lọc `kw_score < 0.22` loại cả kết quả ngữ nghĩa cao (cosine 0.95) nếu thiếu từ khóa và ép điểm vào `[0.72, 0.98]`.
12. **Rò rỉ MongoClient khi kết nối lỗi (`mongodb.py:45-53`) & Truy vấn dọn rác chết trong `seed_ntu_data.py:97-103`:**
    - `mongodb.py` gán `self.client` trước `ping` và không đóng nếu `ping` lỗi; `seed_ntu_data.py` query `messages.content` trên schema phẳng của `chat_histories` (khớp 0 bản ghi).

### Mức độ P2 — Trung bình (Trùng lặp, Dead code, Lệch tài liệu)
13. **Trùng lặp script & helper:** `run.bat` vs `run_edubot.bat`; `file_handler.py` và `security.py` trùng `ALLOWED_EXTENSIONS`/`sanitize_filename`; `document.py:258,437` tự dùng `shutil.copy2` (`{doc_id}{ext}`) bỏ qua các hàm storage chưa dùng của `file_handler.py` (`{doc_id}_{name}`); `mongodb.py:68-109, 171-179` định nghĩa 3 hàm health check bị `main.py` viết lại inline.
14. **KeyManager edge cases (`key_manager.py`):** chia modulo `len(active_keys)` làm nhảy cóc index khi pool thay đổi; lỗi `401/403` không đưa key vào cooldown; tạo `genai.Client` trong `RLock` và không đóng client cũ khi `reload_keys`.
15. **Collection chết & Lệch tài liệu:** `academic_records` không có người dùng; `README.md` ghi "4 Collections" / "6 bảng", trỏ `backend/docs/API_REFERENCE.md` không tồn tại, ghi sai `POST /api/v1/chat/export-word` (thực tế là `GET /api/v1/chat/sessions/{session_id}/export-word`); `main.py` trộn version `1.0.0` và `2.0.0`.

---

## 8. Đặc tả Đích đã chốt (Target Architecture Decisions — v1.0)

Các quyết định kiến trúc dưới đây đã được phê duyệt làm chuẩn bắt buộc khi chỉnh sửa mã nguồn:

### 8.1 Bảo mật Repo, `.env` & Git Hygiene
- **Sửa `.gitignore`:** Đổi `codeall.txt` → `allcode.txt` và bổ sung `map.txt`.
- **Gỡ khỏi Git tracking:** Chạy `git rm --cached allcode.txt map.txt` để không lưu vết mã nguồn nối kèm tệp nhạy cảm trong lịch sử commit mới.
- **Chặn tuyệt đối trong `scripts/update_map_and_allcode.py`:** Đưa `.env` và mọi tệp `.env*` (ngoại trừ `.env.example`) vào `IGNORED_FILES` / bộ lọc tên tệp, không phụ thuộc vào tiền tố thư mục.
- **Xoay vòng API Key:** Chủ dự án sẽ thực hiện xoay vòng (rotate) thủ công toàn bộ API key trong `backend/.env` sau khi chốt spec.

### 8.2 Cơ sở dữ liệu & Chuẩn hóa Model AI
- **MongoDB:** Ưu tiên **MongoDB Local (Hybrid Search)** làm chế độ mặc định, vẫn giữ đầy đủ nhánh tương thích **MongoDB Atlas (`$vectorSearch`)** khi cấu hình `MONGODB_URI` trỏ tới Atlas. Bổ sung index thiếu trên `student_chunks` (`metadata.created_at`, `metadata.chunk_index`) và bảo đảm TTL/hàm dọn dẹp an toàn.
- **Chuẩn hóa mặc định trong `config.py` & `.env.example`:**
  - `LLM_MODEL = "gemini-2.5-flash"`
  - `EMBEDDING_MODEL = "gemini-embedding-001"` cấu hình `output_dimensionality = 768` (chuẩn 768D, tuyệt đối không cắt cụt 3072D mất chuẩn hóa).
- **Đồng bộ `.env.example`:** Khai báo đầy đủ các biến mới và biến còn thiếu gồm `ADMIN_PIN`, `ADMIN_TOKEN_SECRET`, `ADMIN_TOKEN_EXPIRE_HOURS`, `STUDENT_VECTOR_COLLECTION`, `UPLOAD_DIR`, `DATA_STORAGE_DIR`, `DEBUG`.
- **6 Collections chính thức:** Dọn bỏ hoàn toàn collection chết `academic_records` khỏi `setup_local_mongo.py`, `seed_ntu_data.py`, `test_rag_e2e.py`. Hệ thống chuẩn hóa đúng **6 collections**: `document_chunks`, `student_chunks`, `chat_histories`, `chat_sessions`, `students`, `system_configs`.
- **Phân loại tài liệu trên `document_chunks`:** Bổ sung `metadata.category: Literal["rules", "datn", "dlib", "general"] = "rules"` để phục vụ lọc phạm vi RAG theo 4 tab trên giao diện Sinh viên (seed mặc định: `ntu_quy_che_2026` → `"rules"`, `ntu_datn_2026` → `"datn"`, `ntu_dlib_guide_2026` → `"dlib"`).

### 8.3 Xác thực, Phân quyền (Auth/RBAC) & Cô lập dữ liệu
- **Bảo vệ Cổng Giáo vụ (`/admin` & Admin APIs):**
  - Xác thực bằng mã PIN / mật khẩu giáo vụ cấu hình trong `.env` (`ADMIN_PIN`, ký token bằng `ADMIN_TOKEN_SECRET`, thời hạn `ADMIN_TOKEN_EXPIRE_HOURS`).
  - Mọi Admin API (`GET /admin-stats`, `GET /admin-overview-details`, `PUT/POST /gpa-config*`, `POST /documents/upload|scan-camera` với `scope="official"`, `PATCH/DELETE /documents/{doc_id}` đối với tài liệu official, `POST /documents/restore-seed`) bắt buộc đi qua `Depends(require_admin)` kiểm tra `Authorization: Bearer <token>` hoặc `HttpOnly` cookie.
  - Ẩn hoàn toàn nút/link `/admin` khỏi header trang sinh viên `frontend/index.html`.
- **Sinh viên & Cô lập Multi-Tenant:**
  - Giữ cơ chế đăng nhập bằng MSSV (`POST /api/v1/chat/student-login`), nhưng backend **ép cứng `role = "student"`** (bỏ qua mọi trường `role` do client gửi).
  - Bắt buộc cô lập chặt theo `student_id` trên mọi truy vấn `student_chunks`, `chat_sessions`, `chat_histories`, và `documents/{doc_id}`: xóa bỏ fallback lấy tài liệu sinh viên khác trong `vector_repo.py:529-543`, kiểm tra quyền sở hữu `student_id` cho `active_doc_ids`, xem/sửa/xóa tài liệu cá nhân và thao tác session/export/trash.

### 8.4 OCR & Dọn bỏ Thành phần không sử dụng
- **Tắt hẳn Tier-4 `api.ocr.space`:** Xóa bỏ hoàn toàn HTTP call tới `https://api.ocr.space/parse/image` và key hardcode `"helloworld"` trong `ocr_service.py`. Quy trình OCR ảnh chỉ giữ **2 tầng: RapidOCR (local) → Gemini Vision** (kết hợp PyPDF cho PDF có text).
- **Dọn bỏ Voice dư thừa:** Xóa bỏ cả `/api/v1/voice/synthesize` và `/api/v1/voice/normalize` vì `frontend/js/voice.js` tự chuẩn hóa nội dung TTS tức thời phía client bằng `cleanTextForSpeech()`.
- **Dọn script & validation:** Đưa các hàm `validate_upload_file` (giới hạn 50MB), `sanitize_filename`, `validate_session_id` từ `security.py` vào luồng API thực tế; loại bỏ logic phá dữ liệu trong `setup_local_mongo.py:157-159` (không xóa tài liệu official do Admin đã nạp).

---

## 9. Lộ trình Triển khai Tuần tự (3 Giai đoạn)

Tuân thủ nguyên tắc Spec-Driven Development trong `.agent/rules/constitution.md`, quá trình sửa code sẽ đi tuần tự qua 3 giai đoạn (duyệt kế hoạch trước mỗi giai đoạn):

```mermaid
flowchart LR
    P1["Giai đoạn 1: Bảo mật, Git & P0 Backend + Pytest xanh"] --> P2["Giai đoạn 2: Đồng bộ Student Chat & Voice UI"]
    P2 --> P3["Giai đoạn 3: Hoàn thiện Admin Panel & E2E"]
```

1. **Giai đoạn 1 — Bảo mật Git & Vá triệt để P0 Backend + Test cô lập (`pytest`):**
   - Sửa `.gitignore`, gỡ track `allcode.txt`/`map.txt`, chặn `.env` trong `scripts/update_map_and_allcode.py`.
   - Vá toàn bộ lỗi P0 trong `specs/01-rag-backend.md` (3 hàm GPA trong `ChatRepository`, auth PIN Admin + `require_admin`, cô lập chặt `student_id`, route shadowing `DELETE /sessions/all`, `status` shadowing, auto-repair, bảo vệ 3 văn bản seed, tắt `api.ocr.space`, chuẩn hóa `gemini-2.5-flash` & `gemini-embedding-001` 768D, dọn `academic_records` và 2 endpoint voice thừa).
   - Thiết lập bộ test `pytest` chạy trên DB test cô lập và xác nhận **100% PASS** trước khi chuyển sang Giai đoạn 2.
2. **Giai đoạn 2 — Đồng bộ DOM/CSS/JS cho Student Portal (`specs/02-chat-voice-ui.md`):**
   - Cập nhật `index.html`, `style.css`, `main.js`, `voice.js`, `api.js` theo chuẩn Bento Light (bỏ Dark Mode, bỏ RAG dropdown, ẩn link `/admin`, khôi phục 7 modal thiếu, sửa double-firing click, sửa checkbox GPA, kích hoạt lọc 4 tab top-bar, sửa Voice STT chỉ điền text không tự gửi, vá 3 XSS và dọn dead code).
3. **Giai đoạn 3 — Hoàn thiện Admin Panel (`specs/03-admin-panel.md`) & Kiểm thử E2E:**
   - Hoàn thiện `admin.html`, `admin.js`, `api.js` (cổng đăng nhập PIN Admin, khôi phục bảng Thang điểm + 13 quy tắc GPA, tích hợp `voice.js` dùng chung, sửa bảng Kho Quy Chế + `category` + xem file gốc, khôi phục modal Rename/Inspect/Camera preview, vá XSS và dọn helper trùng lặp).
   - Chạy lại toàn bộ `pytest`, kiểm tra sạch lỗi console trên cả `/` và `/admin`, cuối cùng đồng bộ lại `map.txt` và `allcode.txt` an toàn (không chứa `.env`).
