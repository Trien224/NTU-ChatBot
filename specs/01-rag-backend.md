# 01 — Đặc tả Backend RAG, Ingestion, Voice & API (NTU-EduBot)

> **Trạng thái tài liệu:** `v1.0 — Đã chốt (Approved)`
> **Phạm vi tài liệu:** Đặc tả hiện trạng ("as-is"), các điểm đang rối, và **Đặc tả đích đã chốt ("to-be")** cho API Router, Pydantic Models, AI/RAG Pipeline, OCR và Voice STT/TTS tại `backend/app/`.

---

## 1. Tổng quan Tầng API, Models & Services

- **Mount gốc (`backend/app/api/router.py:5-10`):** Tiền tố `/api/v1` gộp 3 module:
  - `/api/v1/chat` (`backend/app/api/v1/chat.py`, tag `"Chat & RAG"`)
  - `/api/v1/documents` (`backend/app/api/v1/document.py`, tag `"Documents & Ingestion"`)
  - `/api/v1/voice` (`backend/app/api/v1/voice.py`, tag `"Voice STT/TTS"`)
- **Models (`backend/app/models/`):** `chat_model.py`, `doc_model.py` (ngoài ra `TextToSpeechRequest` nằm inline tại `voice.py:13-15`).
- **Services (`backend/app/services/`):** `agent/{router.py, guardrails.py, prompt_cache.py, tools/}`, `rag/{rag_pipeline.py, embedding.py, reranker.py}`, `llm/llm.py`, `ocr_service.py`, `voice_service.py`.

---

## 2. Danh mục Đầy đủ API Endpoints (32 v1 + 4 Root)

### 2.1 Root Endpoints (`backend/app/main.py:78-192`)
| Method & Path | Vị trí | Đầu vào | Đầu ra | Mã trạng thái |
|---|---|---|---|---|
| `GET /` | `main.py:78-99` | — | `frontend/index.html` (`no-store`) hoặc JSON fallback | `200` |
| `GET /admin` | `main.py:102-128` | — | `frontend/admin.html` (`no-store`) hoặc JSON fallback | `200` |
| `GET /favicon.ico` | `main.py:131-137` | — | `frontend/assets/favicon.ico` hoặc empty | `200`, `204` |
| `GET /health` | `main.py:140-192` | — | `{status, database, gemini_keys_available, version}` | `200`, `503` |

### 2.2 Chat, Session, Auth & GPA Config (`/api/v1/chat` — `backend/app/api/v1/chat.py`)
| # | Method & Path | Line | Input (Path / Query / Body / Form) | Response Schema / JSON | Status & Ghi chú lỗi |
|---|---|---|---|---|---|
| 1 | `POST /api/v1/chat/student-login` | 29–55 | Body `StudentLoginRequest` (`student_id`, `full_name?`, `faculty?`, `role?="student"`) | `StudentLoginResponse` (`success`, `message`, `student: StudentModel`) | `200`, `422`, `500`. Không mật khẩu, tin cậy `role` từ client. |
| 2 | `GET /api/v1/chat/admin-stats` | 57–73 | — | `AdminStatsResponse` | `200`, `503` (DB exc) |
| 3 | `GET /api/v1/chat/admin-overview-details` | 75–92 | Query `limit: int = 50` (`1..200`) | Untyped `Dict`: `{total_students, total_sessions, students, sessions, timestamp}` | `200`, `422`, `500` (repo nuốt lỗi tại `chat_repo.py:705-707` và trả rỗng). |
| 4 | `GET /api/v1/chat/sessions/export-json` | 94–123 | Query `student_id: str = "all"` | File download JSON `{version, student_id, exported_at, total_sessions, total_messages, sessions, messages}` | `200`, `500`. **BUG:** mặc định `"all"` lọc `{"student_id": "all"}` -> trả 0 bản ghi. |
| 5 | `POST /api/v1/chat/sessions/import-json` | 125–189 | Raw `Request`: multipart `file` (+ `student_id?`) HOẶC JSON body (`payload`/`backup_data`/raw dict) | Untyped `Dict`: `{status: "success", message, restored_sessions, restored_messages}` | `200`, `400`, `500` (**BUG:** chấp nhận `list` ở L168 nhưng `chat_repo.py:747` gọi `.get()` gây crash). |
| 6 | `GET /api/v1/chat/sessions` | 191–212 | Query `limit=50`, `student_id?`, `status="active"` (`active\|trash\|all`) | `SessionListResponse` (`total_sessions`, `sessions: List[SessionMeta]`) | `200`, `422`, `500` (**BUG:** tham số `status` che khuất `fastapi.status`, crash ở L209 khi catch). |
| 7 | `PATCH /api/v1/chat/sessions/{session_id}` | 214–242 | Path `session_id`; Body `SessionUpdateRequest` (`title?`, `is_pinned?`) | `SessionMetadata` (`SessionMeta`) | `200`, `404` (unreachable do repo upsert), `500` |
| 8 | `GET /api/v1/chat/sessions/{session_id}/export-word` | 244–425 | Path `session_id` | `application/msword` (HTML-as-Word `.doc`) | `200` (kể cả session không tồn tại), `500` |
| 9 | `POST /api/v1/chat/stream` | 430–471 | Body `ChatRequest` (`session_id`, `question`, `top_k=5`, `student_id?`, `active_doc_ids?=[]`) | `StreamingResponse` (`text/event-stream`), SSE `sources`, `message`, `done` | `200`, `422`, `500` (lỗi giữa stream không phát `event: error`). |
| 10 | `POST /api/v1/chat/message` | 473–503 | Body `ChatRequest` | `ChatResponse` (`session_id`, `answer`, `sources`, `timestamp`) | `200`, `422`, `500` |
| 11 | `GET /api/v1/chat/history/{session_id}` | 505–533 | Path `session_id` (hardcode `limit=50`) | `ChatHistoryResponse` (`session_id`, `total_messages`, `messages`) | `200`, `500` (repo nuốt lỗi trả `[]`). |
| 12 | `DELETE /api/v1/chat/sessions/{session_id}` | 535–567 | Path `session_id` | Untyped `Dict`: `{status: "success", message, session_id}` | `200`, `404` (unreachable), `500` (xóa mềm vào thùng rác). |
| 13 | `DELETE /api/v1/chat/history/{session_id}` | 540–567 | Path `session_id` (alias của #12) | Như #12 | Như #12 |
| 14 | `POST /api/v1/chat/sessions/{session_id}/restore` | 569–596 | Path `session_id` | Untyped `Dict`: `{status: "success", message, session: SessionMeta}` | `200`, `404`, `500` |
| 15 | `DELETE /api/v1/chat/sessions/{session_id}/permanent` | 598–625 | Path `session_id` | Untyped `Dict`: `{status: "success", message, session_id}` | `200`, `404` (unreachable), `500` |
| 16 | `DELETE /api/v1/chat/sessions/all` | 627–650 | Query `student_id?` | Untyped `Dict`: `{status, message, deleted_count, student_id}` | **KHÔNG TỚI ĐƯỢC (SHADOWED):** bị #12 chặn với `session_id="all"`. |
| 17 | `DELETE /api/v1/chat/sessions/trash/empty` | 652–675 | Query `student_id?` | Untyped `Dict`: `{status, message, deleted_count, student_id}` | `200`, `500` |
| 18 | `GET /api/v1/chat/gpa-config` | 677–693 | — | `GpaConfigModel` | **HỎNG (500 `AttributeError`):** thiếu `chat_repo.get_gpa_config` |
| 19 | `PUT /api/v1/chat/gpa-config` | 695–718 | Body `GpaConfigModel` (`process_weight + final_weight == 100`) | `GpaConfigModel` | `400`, **HỎNG (500 `AttributeError`)** |
| 20 | `POST /api/v1/chat/gpa-config/reset` | 720–736 | — | `GpaConfigModel` | **HỎNG (500 `AttributeError`)** |

**Định dạng SSE Wire Format thực tế (`rag_pipeline.py:891-908, 943-959, 963-1001`):**
```text
event: sources
data: [{"chunk_id":"...","title":"...","doc_title":"...","article":"...","clause":"...","content":"...","filename":"...","page_number":null,"score":0.95,"source_type":"official"}]

event: message
data: {"token": "Xin "}

event: done
data: {"status": "completed", "session_id": "session_123"}
```

### 2.3 Documents & Ingestion (`/api/v1/documents` — `backend/app/api/v1/document.py`)
| # | Method & Path | Line | Input | Response Schema / JSON | Status & Ghi chú |
|---|---|---|---|---|---|
| 21 | `POST /api/v1/documents/upload` | 208–393 | Multipart: `file` (req), `title?`, `student_id?`, `scope?` (`"student"` nếu có `student_id`, ngược lại `"official"`) | `UploadResponse` (`success`, `message`, `doc_id`, `filename`, `total_chunks`, `extra_info`) | `200`, `400`, `422`, `500` |
| 22 | `POST /api/v1/documents/scan-camera` | 395–535 | Multipart: `file` (`.png/.jpg/.jpeg/.webp`), `title?`, `student_id?`, `scope?` | `UploadResponse` (`extra_info.is_image: true`) | `200`, `400`, `422`, `500` |
| 23 | `GET /api/v1/documents/list` | 537–627 | Query `student_id?`, `scope?` (`"official"\|"student"`) | Untyped `List[Dict]` (cap 200/collection) | `200`, `500` |
| 24 | `GET /api/v1/documents/{doc_id}/detail` | 629–753 | Path `doc_id` | Untyped `Dict`: `{doc_id, title, filename, student_id, total_chunks, chunks, content, char_count, has_file, file_url, file_ext, is_image, is_docx, has_pdf, pdf_url}` | `200`, `404`, `500` (**BUG:** auto-repair xóa chunks rồi crash) |
| 25 | `GET /api/v1/documents/{doc_id}/file` | 755–784 | Path `doc_id` | `FileResponse` (inline disposition) | `200`, `404` |
| 26 | `PATCH /api/v1/documents/{doc_id}` | 786–844 | Path `doc_id`; Body `Dict[str, Any]` (`{"title": "..."}`) | Untyped `Dict`: `{status, message, doc_id, new_title, updated_chunks}` | `200`, `400`, `404`, `500` |
| 27 | `POST /api/v1/documents/restore-seed` | 846–908 | — | Untyped `Dict`: `{success: true, status: "success", message, doc_id, total_chunks}` | `200`, `404`, `500` (chỉ restore `quy_che_dao_tao_ntu.txt`, không chép vào `data_storage/`) |
| 28 | `DELETE /api/v1/documents/{doc_id}` | 910–950 | Path `doc_id` | Untyped `Dict`: `{status, message, doc_id, deleted_chunks}` | `200`, `404`, `500` (không chặn xóa `ntu_quy_che_2026`) |

### 2.4 Voice STT/TTS (`/api/v1/voice` — `backend/app/api/v1/voice.py`)
| # | Method & Path | Line | Input | Response JSON | Status & Ghi chú |
|---|---|---|---|---|---|
| 29 | `POST /api/v1/voice/transcribe` | 18–72 | Multipart `audio: UploadFile` | `{text: str, status: "success"}` | `200`, `400`, `500` |
| 30 | `GET /api/v1/voice/config` | 74–90 | — | `{text: "", raw_text: "", lang: "vi-VN", rate: 1.0, pitch: 1.0, engine: "web_speech_api"}` | `200`, `500` |
| 31 | `POST /api/v1/voice/synthesize` | 92–108 | Body `TextToSpeechRequest` (`text: str`) | Config dict kèm `text = normalize_text_for_tts(raw_text)` | `200`, `422`, `500` (**Chưa được frontend gọi**) |
| 32 | `POST /api/v1/voice/normalize` | 110–129 | Body `TextToSpeechRequest` (`text: str`) | `{normalized_text, raw_text, status: "success"}` | `200`, `422`, `500` (**Chưa được frontend gọi**) |

---

## 3. Luồng Dữ liệu Chi tiết

### 3.1 Document Ingestion Pipeline (`document.py`, `ocr_service.py`, `text_splitter.py`, `embedding.py`)

```mermaid
flowchart LR
    Upload["Upload / Camera Scan"] --> CheckExt["file_handler.is_allowed_file (16 đuôi)"]
    CheckExt --> Temp["Lưu backend/data_temp/{uuid8}_{name}"]
    Temp --> Store["Copy ngay vào data_storage/{doc_id}{ext}"]
    Store --> RouteType{"Loại tệp?"}
    RouteType -->|".pdf"| PDF["PyPDF Tier 1 -> Ảnh trang scan qua Image OCR"]
    RouteType -->|".png/.jpg/.webp"| IMG["Preprocess <= 1MB -> Tier 2 RapidOCR -> Tier 3 Gemini Vision -> Tier 4 OCR.space"]
    RouteType -->|".docx/.doc"| DOCX["python-docx (Heading, Bảng MD, Ảnh nhúng) / regex .doc"]
    RouteType -->|".xlsx/.csv/.txt/.md/.json"| TXT["openpyxl / zipfile XML / utf-8"]
    RouteType -->|".mp4/.webm/.mp3/.wav"| AV["voice_service.transcribe_audio (fallback text giả nếu lỗi)"]
    PDF & IMG & DOCX & TXT & AV --> Split["RegExTextSplitter (size=800, overlap=100)"]
    Split --> Embed["embedding_service.get_embeddings (batch=20, 768D / SHA-256 fallback)"]
    Embed --> DB["vector_repo.insert_chunks (document_chunks / student_chunks)"]
    DB --> Cleanup["finally: xóa backend/data_temp/*"]
```

- **Chi tiết OCR 3 tầng (`ocr_service.py:53-326`):** Tiền xử lý EXIF, nền trắng RGB, resize max 2000px, autocontrast, nén JPEG <= 1MB -> Tier 2 `RapidOCR` (local, nhận nếu `>= 20` ký tự) -> Tier 3 Gemini Vision (tối đa 2 key, timeout 4s qua `ThreadPoolExecutor`) -> Tier 4 bổ sung HTTP POST tới `https://api.ocr.space/parse/image` (API key hardcode `"helloworld"`, `language="vnm"`, timeout 10s).
- **Camera Scan (`document.py:442-455`):** Chạy Pillow EXIF + autocontrast lần 1 lưu `proc_*.jpg`, sau đó gọi `ocr_service.extract_text_from_image()` chạy `preprocess_image_bytes` thêm lần 2.
- **Embedding (`embedding.py:137-205`):** Gọi `client.aio.models.embed_content` (batch 20, timeout 3.0s). Ép độ dài vector về `768` (`ensure_dimension`: cắt hoặc đệm 0). Khi không có key `AIza*` hợp lệ hoặc timeout, tạo vector đơn vị giả định 768D từ SHA-256 + `math.sin()`.

### 3.2 Chat & RAG Query Pipeline (`rag_pipeline.py`, `vector_repo.py`, `reranker.py`, `llm.py`)

```mermaid
sequenceDiagram
    participant Client as Frontend (api.js)
    participant ChatAPI as chat.py (/stream | /message)
    participant RAG as rag_pipeline.py
    participant Vector as vector_repo.py
    participant Rerank as Local Hybrid Reranker
    participant Gemini as Gemini LLM / Offline Fallback
    participant Repo as chat_repo.py

    Client->>ChatAPI: ChatRequest (session_id, question, top_k, student_id, active_doc_ids)
    ChatAPI->>RAG: query_stream() / query()
    RAG->>RAG: Kiem tra Cross-Check (active_doc_ids | 48 tu khoa) vs 8 Intent tinh
    alt Intent tinh & khong phai Cross-Check
        RAG-->>Client: Tra loi mau (whoami/bot_info/greeting/ntu_intro)
    else Cross-Check 3 Tru Cot
        RAG->>Vector: [PHAN A] get_student_uploaded_context(student_id, active_doc_ids, limit=12)
        RAG->>Vector: [PHAN B] _retrieve_and_rerank(expanded_query, student_id=None)
        RAG->>Repo: [PHAN C] get_gpa_config() [HIEN DANG CRASH]
    else Standard RAG
        RAG->>Vector: search_similar_chunks(top_k*2) [Atlas $vectorSearch -> Local Hybrid fallback]
        Vector-->>RAG: Chunks (kw_score >= 0.22 / 0.15)
        RAG->>Rerank: Cosine + Keyword boost (top_n=top_k) + loc out-of-scope
    end
    RAG-->>Client: SSE event: sources (JSON list)
    RAG->>Gemini: generate_stream() [timeout 2.5s] / generate_answer() [3.0s]
    loop Tung token (hoac Offline Fallback theo tu)
        Gemini-->>Client: SSE event: message {"token": "..."}
    end
    RAG->>Repo: Luu user + assistant message & cap nhat chat_sessions (neu khong temp_)
    RAG-->>Client: SSE event: done {"status": "completed", "session_id": "..."}
```

- **Quy tắc ưu tiên (`rag_pipeline.py:176-312`):** `is_asking_about_uploaded_doc()` kiểm tra `active_doc_ids` hoặc 48 cụm từ `_DOC_INQUIRY_PHRASES` trước. Nếu `False`, mới kiểm tra 8 intent tĩnh (`whoami`, `bot_info`, `thanks`, `goodbye`, `system_action`, `greeting`, `casual`, `ntu_intro`).
- **Reranking & Out-of-Scope Guard (`reranker.py`, `rag_pipeline.py`):** `LocalHybridReranker` tính điểm thuần Python kết hợp `cosine_score` và `keyword_boost` (ưu tiên `Điều`/`Khoản`/tiêu đề tiếng Việt). Sau rerank, `rag_pipeline` kiểm tra lại token overlap (`>= 3` ký tự); nếu `len(q_tokens) >= 2` và `max_kw_score < 0.22` thì trả về `get_out_of_scope_reply()`.
- **LLM & Smart Offline Fallback (`llm.py:95-567`):** Thử tuần tự `unique([settings.LLM_MODEL, "gemini-2.5-flash", "gemini-2.0-flash"])`. Khi lỗi hoặc hết key hợp lệ, `format_offline_fallback_response()` dùng regex trích GPA/ĐRL/tín chỉ từ `[PHẦN A]` hoặc trả nguyên ngữ cảnh đã làm sạch.

### 3.3 Voice, Session, Export Word & Admin Ops
- **Voice (`voice.py`, `voice_service.py`):** `/transcribe` gửi bytes audio + prompt tiếng Việt lên `client.aio.models.generate_content`. TTS không tạo file âm thanh trên server mà trả cấu hình Web Speech API (`GET /config`) và chuẩn hóa 18 từ viết tắt NTU (`normalize_text_for_tts`).
- **Word Export (`GET /sessions/{id}/export-word`):** Lấy tối đa 200 tin nhắn, ghép cặp `user` + `assistant`, xuất HTML định dạng Word (`application/msword`) kèm bảng trích dẫn.
- **Document Detail (`GET /documents/{doc_id}/detail`):** Nối tối đa 500 chunk qua `clean_document_text_for_reader()`, kiểm tra file trên `data_storage/` để gắn `file_url`/`pdf_url`.

---

## 4. Hợp đồng Dữ liệu (Pydantic Models vs Thực tế)

### 4.1 Models đã khai báo
- `chat_model.py`: `ChatMessage`, `ChatRequest`, `ChatResponse`, `StreamChunk`, `ChatHistoryResponse`, `SessionMeta` (alias `SessionMetadata`), `SessionUpdateRequest`, `SessionListResponse`, `StudentModel`, `StudentLoginRequest`, `StudentLoginResponse`, `AdminStatsResponse`, `GradeScaleItem`, `ScholarshipRules`, `GpaConfigModel`.
- `doc_model.py`: `DocumentMetadata`, `DocumentChunk`, `SearchQuery`, `UploadResponse`.
- `voice.py:13-15`: `TextToSpeechRequest`.

### 4.2 Các điểm lệch Contract
1. **`StreamChunk` (`chat_model.py:72`) không khớp SSE thực tế:** Model định nghĩa `{event, data, session_id, index, timestamp}` (có `"error"`), nhưng SSE thực tế phát `event: sources` (mảng trần), `event: message` (`{"token": ...}`), `event: done` (`{"status": "completed", "session_id": ...}`), và không bao giờ phát `error`.
2. **14 endpoint không có `response_model`:** Trả `dict`/`list` tự do (`admin-overview-details`, `import-json`, các route session delete/restore/empty, `documents/list`, `detail`, `PATCH`, `restore-seed`, `DELETE`, và toàn bộ 4 route `/voice/*`). `PATCH /documents/{doc_id}` nhận body `Dict[str, Any]` không validate.
3. **Không thống nhất cờ thành công:** Dùng lẫn lộn `success: bool` (`StudentLoginResponse`, `UploadResponse`), `"status": "success"` (session/doc/voice), và cả hai cùng lúc ở `restore-seed` (`document.py:893-895`).
4. **Không có model `SourceCitation`:** `_format_sources` có `source_type` (`"official"`/`"student"`), `_format_student_doc_sources` gán `source_type: "student_upload"` và cứng `score: 0.99`, còn `_get_intro_sources` (`rag_pipeline.py:416-426`) **thiếu hẳn `source_type`**.
5. **Trùng trường trong `AdminStatsResponse` (`chat_model.py:184-189`):** Song song `total_chunks`/`total_vector_chunks` và `total_sessions`/`total_chat_sessions`.
6. **Thiếu ràng buộc dữ liệu:** `DocumentMetadata.scope` chỉ là `str` (không phải `Literal["official", "student"]`); `ChatRequest.question` và `session_id` không giới hạn `max_length`; `GpaConfigModel.grade_scale` không kiểm tra rỗng hoặc chồng lấn khoảng điểm.

---

## 5. Các điểm đang rối, Lỗi, Bảo mật & Vi phạm Constitution

### P0 — Lỗi nghiêm trọng (Crash runtime, Mất dữ liệu, Bảo mật)
1. **Thiếu 3 hàm GPA trong `ChatRepository` (`chat.py:686,709,729`, `rag_pipeline.py:630`):** Làm chết toàn bộ `/api/v1/chat/gpa-config*` VÀ mọi luồng chat Cross-Check 3 trụ cột với lỗi `AttributeError` (HTTP 500 hoặc đứt SSE stream).
2. **Route Shadowing tại `DELETE /api/v1/chat/sessions/all` (`chat.py:535` vs `627`):** Route động `/sessions/{session_id}` đăng ký trước nên chặn luôn `/sessions/all`, biến lệnh xóa tất cả thành tạo một phiên xóa mềm có `session_id="all"`.
3. **Auto-repair xóa sạch chunks sinh viên rồi crash (`document.py:688-697`, `rag_pipeline.py:541-550`):** Cả 2 nơi gọi `delete_many({"metadata.doc_id": doc_id})` trước, rồi truyền `List[DocumentChunk]` (Pydantic object với `embedding=None`) vào `vector_repo.insert_chunks()` vốn gọi `chunks[0].get(...)` (`vector_repo.py:172`) -> crash `AttributeError` sau khi dữ liệu đã bị xóa!
4. **Tham số query `status` che khuất `fastapi.status` (`chat.py:200, 209`):** Trong `list_chat_sessions`, nhánh `except Exception` gọi `status.HTTP_500_INTERNAL_SERVER_ERROR` sẽ lỗi `AttributeError` vì `status` lúc đó là chuỗi `"active"`.
5. **Rò rỉ chéo & IDOR tài liệu sinh viên (`vector_repo.py:495-543`, `rag_pipeline.py:501`):** Fallback khi trống kết quả lấy nhầm tài liệu của sinh viên khác (`{"metadata.scope": "student"}` không lọc `student_id`), và truy vấn theo `active_doc_ids` (`L496-500`) cũng không kiểm tra quyền sở hữu `student_id`.
6. **Phá hỏng quy chế chuẩn & Không xác thực toàn bộ 32 API:** Ai cũng có thể gọi `DELETE /api/v1/documents/ntu_quy_che_2026` (không có kiểm tra `NTU_PROTECTED_DOC_ID`), nạp tài liệu `scope="official"` làm nhiễm tri thức chính thức, hoặc đăng nhập `role="admin"` không mật khẩu.
7. **`export-json?student_id=all` trả 0 bản ghi (`chat.py:100-105` -> `chat_repo.py:712-715`) & `import-json` crash với JSON `list` (`chat.py:168` -> `chat_repo.py:747`).**
8. **Xử lý lỗi SSE hỏng (`chat.py:444-470`, `rag_pipeline.py:853-1002`, `llm.py:495-507`):** Không bắt lỗi trong async generator để phát `event: error`; nếu `llm.py` đứt giữa stream sau `first_chunk`, vòng lặp chuyển sang model kế tiếp hoặc offline fallback và **nối thêm cả câu trả lời thứ hai** vào luồng đang gửi dở.
9. **Rò rỉ dữ liệu ra ngoài qua `api.ocr.space` với API key hardcode `"helloworld"` (`ocr_service.py:182-213`)** + **Header Injection tại `Content-Disposition`** (`chat.py:113, 410-415`) + **DoS RAM không giới hạn kích thước upload** (`file_handler.py:109`, `document.py:288`, `voice.py:41`, `chat.py:144`).

### P1 — Lỗi Logic, Hiệu năng & Chất lượng RAG
10. **Model mặc định hỏng & Không khớp (`config.py:84-88`):** `LLM_MODEL="gemini-3.8-flash"` không tồn tại khiến `ocr_service.py:162` và `voice_service.py:186` (không có danh sách fallback) thất bại ngay nếu thiếu `.env`.
11. **Reranker thổi điểm vô hiệu hóa ngưỡng `< 0.65` (`reranker.py:71,105,127` vs `rag_pipeline.py:441`):** Công thức `0.72 + 0.26 * max(...)` đẩy mọi điểm lên `>= 0.72`, biến lệnh lọc `< 0.65` thành dead code; ở chế độ fallback còn cộng hưởng điểm của `vector_repo` lên `90.7%–97.5%`.
12. **Intent & Cross-Check bắt nhầm câu hỏi học vụ (`rag_pipeline.py:176-312`):**
    - `casual_keywords` chứa chuỗi con `"chuẩn"` và `"ok"` -> mọi câu hỏi về `"chuẩn đầu ra"`, `"tiêu chuẩn"` bị coi là tán gẫu!
    - `greeting_keywords` / `thanks_keywords` dùng substring (`"chào bạn"`, `"cảm ơn"`) nên câu hỏi học vụ có lời chào đầu câu bị trả lời mẫu xã giao.
    - `_DOC_INQUIRY_PHRASES` chứa cụm chung chung (`"đủ điều kiện"`, `"so sánh"`, `"tóm tắt"`, `"kế hoạch thực tập"`) ép câu hỏi thường đi vào Cross-Check 3 trụ cột.
13. **Offline fallback bịa kết quả học bổng & chuỗi demo (`llm.py:314-362`):** Hardcode `"Mức học bổng Giỏi và thực hiện kế hoạch thực tập doanh nghiệp"`, `"Điều 12 Quy chế NTU"`, `"VTI Academy"`, và bỏ qua biến `part_c` đã trích xuất.
14. **Lỗi PDF hỗn hợp & Timeout vô hiệu (`ocr_service.py:167-169, 279-325`):** PDF có >= 100 ký tự text trên 1 trang sẽ bỏ qua OCR toàn bộ các trang scan còn lại; `ThreadPoolExecutor` trong `with` vẫn gọi `shutdown(wait=True)` nên không ngắt được tác vụ treo sau 4s.
15. **Timeout quá gắt vs không timeout:** Embedding (2.0s/3.0s) và LLM non-stream (3.0s) dễ rơi vào fallback giả; ngược lại `reranker.py:86` và `voice_service.py:223` hoàn toàn không có timeout.
16. **Blocking Sync I/O trong async routes** (`document.py`, `ocr_service.py`, `rag_pipeline.py`, `embedding.py`) & **File mồ côi trong `data_storage/`** khi upload lỗi 422/500 (`document.py:258,437`).
17. **Các lệch nhỏ khác:** Word export không 404 khi thiếu session, bỏ sót tin nhắn mồ côi, in thô Markdown, coi `score == 0.0` là `"Cao"` (`chat.py:287`); `GUEST_*` không nhất quán giữa `_resolve_whoami` và `query`; `list_documents` không lọc `__init_system_marker__`; `restore-seed` bỏ qua 2 file seed còn lại (`datn`, `dlib`) và không chép `data_storage/`; `embedding.py:174-184` không kiểm tra độ dài mảng kết quả khớp batch; `voice_service.py:121-123` regex link chạy trước regex ảnh, `get_next_key()` nằm ngoài `try:`; `.doc` cũ lỗi UTF-16LE; CSV `re.split(r",|;")` gãy khi có dấu phẩy trong ngoặc kép; `detect_pronoun_pair` khớp nhầm `"to "`.

### P2 — Dead Code & Vi phạm Constitution §3
- **Unused Endpoints/Models/Helpers:** `POST /voice/synthesize`, `POST /voice/normalize`, `DELETE /sessions/all` (shadowed); `StreamChunk`, `SearchQuery`; `OCRService.extract_document()`, `validate_vector_dimension()`, `part_c`, các hàm storage trong `file_handler.py`, 9 hàm trong `security.py`; import thừa `Body` (`voice.py:4`), `genai` (`llm.py:6`, `voice_service.py:6`), `os` (`ocr_service.py:11`).
- **Khởi tạo trùng Repository:** `ChatRepository()` và `VectorRepository()` bị tạo mới ở 3 nơi khác nhau mỗi loại.
- **Vi phạm Constitution §3:** Thiếu type hints (`document.py:760`, `rag_pipeline.py:333`, `ocr_service.py:404,499`), `except Exception: pass` (`document.py:73-74`), nuốt lỗi audio thành text giả (`document.py:294-300`), hardcode quy tắc GPA trong prompt (`llm.py:57-62`) mâu thuẫn `GpaConfigModel`.

---

## 6. Đặc tả Đích đã chốt cho RAG Backend & API Contract (To-Be — v1.0)

Các thay đổi dưới đây là hợp đồng đích bắt buộc triển khai ở **Giai đoạn 1** (ưu tiên vá toàn bộ P0 Backend và chạy xanh `pytest` trên DB test cô lập):

### 6.1 Điều chỉnh Endpoint & Auth Middleware
- **Thêm nhóm Auth Admin (`/api/v1/auth` hoặc trong `chat.py`):**
  - `POST /api/v1/auth/admin-login` — nhận `{ "pin": string }`, đối chiếu `settings.ADMIN_PIN`, cấp signed token (HMAC/JWT với `settings.ADMIN_TOKEN_SECRET`, hết hạn sau `ADMIN_TOKEN_EXPIRE_HOURS`), hỗ trợ trả token + set `HttpOnly` cookie.
  - `GET /api/v1/auth/admin-me` — kiểm tra phiên đăng nhập Admin hiện tại (`200` hoặc `401`).
  - `POST /api/v1/auth/admin-logout` — xóa cookie phiên Admin.
- **Bảo vệ Admin APIs bằng `Depends(require_admin)`:** Áp dụng bắt buộc cho `GET /api/v1/chat/admin-stats`, `GET /api/v1/chat/admin-overview-details`, `PUT /api/v1/chat/gpa-config`, `POST /api/v1/chat/gpa-config/reset`, `POST /api/v1/documents/restore-seed`, và mọi thao tác `upload`/`scan-camera`/`PATCH`/`DELETE` đối với tài liệu `scope="official"`.
- **Dọn bỏ 2 endpoint Voice dư thừa:** Loại bỏ `POST /api/v1/voice/synthesize` và `POST /api/v1/voice/normalize` (frontend `voice.js` tự xử lý `cleanTextForSpeech()` tại client). Chỉ giữ `POST /api/v1/voice/transcribe` và `GET /api/v1/voice/config`.
- **Sửa Route Shadowing & Tham số:**
  - Đặt `@router.delete("/sessions/all")` và `@router.delete("/sessions/trash/empty")` **trước** `@router.delete("/sessions/{session_id}")`.
  - Đổi tên tham số query `status` trong `GET /api/v1/chat/sessions` (hoặc import `from fastapi import status as http_status`) để hết che khuất `fastapi.status`.
  - Khắc phục `GET /sessions/export-json?student_id=all` (bắt buộc kèm `student_id` cụ thể của sinh viên hoặc quyền Admin) và `POST /sessions/import-json` (validate schema object thay vì nhận `list` gây crash).

### 6.2 Chuẩn hóa Pydantic Models & Hợp đồng SSE
- **`ChatRequest` (`chat_model.py`):**
  - Bổ sung `search_mode: Literal["rules", "datn", "dlib", "docs"] = "rules"` phục vụ lọc phạm vi tìm kiếm từ 4 tab Top-Bar của Student UI.
  - Bổ sung giới hạn độ dài hợp lý cho `question` và `session_id`.
- **`DocumentMetadata` (`doc_model.py`):**
  - Chuẩn hóa `scope: Literal["official", "student"] = "official"`.
  - Bổ sung `category: Literal["rules", "datn", "dlib", "general"] = "rules"` để phân loại tài liệu chính thức theo phạm vi tra cứu.
- **`StudentLoginRequest` (`chat_model.py`):** Loại bỏ hoặc **bỏ qua hoàn toàn `role` từ client** — endpoint `POST /api/v1/chat/student-login` luôn ép cứng `role = "student"`.
- **`SourceCitation` & Response Models:** Định nghĩa model `SourceCitation` thống nhất (luôn có `source_type`) và gắn `response_model` rõ ràng cho các endpoint đang trả `dict`/`list` tự do.
- **SSE Wire Format (`POST /api/v1/chat/stream`):** Giữ format sự kiện hiện tại (`event: sources`, `event: message`, `event: done`) và **bổ sung `event: error`** (`{"message": "...", "code": "..."}`) trong khối `try/except` bao trọn async generator `query_stream()`; không được nối lặp câu trả lời thứ hai khi stream đứt sau token đầu tiên.

### 6.3 Chuẩn hóa Services, Repositories & Cô lập dữ liệu
- **`ChatRepository` (`chat_repo.py`):** Cài đặt đầy đủ 3 phương thức đang thiếu trên `system_configs` (`config_id = "ntu_gpa_config"`): `get_gpa_config()`, `update_gpa_config()`, `reset_gpa_config()`.
- **Cô lập chặt theo `student_id` (`vector_repo.py`, `document.py`, `chat.py`):**
  - Xóa bỏ hoàn toàn nhánh fallback lấy tài liệu của sinh viên khác trong `get_student_uploaded_context` (`vector_repo.py:529-543`).
  - Khi lọc theo `active_doc_ids` hoặc thao tác `GET /{doc_id}/detail`, `GET /{doc_id}/file`, `PATCH/DELETE /{doc_id}` với tài liệu `scope="student"`, bắt buộc khớp `metadata.student_id == current_student_id`.
  - Áp dụng lọc `metadata.category` theo `search_mode`: `rules` (`["rules", "general"]`), `datn` (`["datn"]`), `dlib` (`["dlib"]`), `docs` (ưu tiên `student_chunks` của chính `student_id`, chỉ mở rộng sang `document_chunks` khi đối chiếu chéo).
- **Bảo vệ tài liệu hệ thống & `restore-seed` (`document.py`):**
  - Khóa cứng quyền `DELETE` (và hạn chế xóa nhầm) đối với tập văn bản hạt giống (`PROTECTED_SEED_DOC_IDS = {"ntu_quy_che_2026", "ntu_datn_2026", "ntu_dlib_guide_2026"}`), trả `403 Forbidden`.
  - Cập nhật `POST /api/v1/documents/restore-seed` khôi phục đủ cả **3 văn bản mẫu** (`quy_che_dao_tao_ntu.txt`, `quy_dinh_datn_hoc_thuat_ntu.txt`, `quy_dinh_dlib_ntu.txt`) kèm `category` tương ứng và đồng bộ bản sao vào `data_storage/`.
  - Sửa lỗi auto-repair (`document.py:688-697`, `rag_pipeline.py:541-550`): giữ nguyên `scope` gốc (không đẩy official doc vào `student_chunks`), chuyển sang dict + tái tạo embedding trước khi lưu, chỉ xóa chunk cũ sau khi chunk mới sẵn sàng.
- **Model AI & OCR (`config.py`, `embedding.py`, `llm.py`, `ocr_service.py`):**
  - Chuẩn hóa mặc định `LLM_MODEL = "gemini-2.5-flash"` và `EMBEDDING_MODEL = "gemini-embedding-001"` với `output_dimensionality = 768`.
  - **Tắt hẳn Tier-4 `api.ocr.space`** (xóa hàm gọi HTTP và API key `"helloworld"` trong `ocr_service.py`), chỉ giữ **RapidOCR (local) → Gemini Vision**.
  - Áp dụng `validate_upload_file` (tối đa 50MB) và chạy các tác vụ blocking (OCR, `shutil`, `Image`, `split_document`) qua `asyncio.to_thread`; không lưu file vào `data_storage/` trước khi extract/chunk thành công.
- **Tiêu chí hoàn thành Giai đoạn 1:** Toàn bộ suite `pytest` (bao phủ `ChatRepository` GPA, cô lập `student_id`, Auth Admin PIN, `DELETE /sessions/all`, `search_mode`, OCR 2 tầng, và các endpoint chính) chạy trên DB test cô lập đạt **100% PASS** trước khi chuyển sang Giai đoạn 2.
