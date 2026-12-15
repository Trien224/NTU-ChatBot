# NTU EduBot - Hệ thống AI Agent Tra cứu Quy chế Học vụ Đại học Nguyễn Trãi

<div align="center">
  <h3>TRỢ LÝ ẢO AI AGENT TRA CỨU QUY CHẾ ĐÀO TẠO &amp; HỌC VỤ ĐẠI HỌC NGUYỄN TRÃI</h3>
  <p>Kiến trúc <strong>Full-Stack FastAPI + Multi-Agent RAG</strong>: Multi-Model Orchestrator, Sub-Agents Least-Privilege, Guardrails 3 tầng (Regex + ML thuần Python + optional LLM Judge), Dual-Write Vector Store (MongoDB &amp; Qdrant fail-open), OpenTelemetry (JSONL cục bộ / Langfuse Cloud) và FastMCP Server</p>
  <p>
    <a href="#-1-giới-thiệu-tổng-quan--mục-tiêu-đề-tài">Giới thiệu</a> •
    <a href="#-2-kiến-trúc-hệ-thống-system-architecture">Kiến trúc Agent</a> •
    <a href="#-3-cơ-chế-bảo-mật-guardrails--observability">Bảo mật &amp; Observability</a> •
    <a href="#-4-cơ-sở-dữ-liệu-mongodb--vector-store">Cơ sở Dữ liệu</a> •
    <a href="#-5-công-nghệ-sử-dụng-tech-stack">Tech Stack</a> •
    <a href="#-6-cấu-trúc-thư-mục-dự-án">Cấu trúc thư mục</a> •
    <a href="#-7-hướng-dẫn-khởi-chạy-nhanh-quick-start">Khởi chạy nhanh</a> •
    <a href="#-8-kiểm-thử-tự-động--agent-eval-pytest">Kiểm thử Eval</a> •
    <a href="#-9-danh-mục-api-endpoints">API Endpoints</a> •
    <a href="#-10-kết-nối-mcp-server-ntu-edubot-mcp">MCP Server</a>
  </p>
</div>

---

## 📖 1. Giới thiệu Tổng quan & Mục tiêu Đề tài

### 1.1. Bối cảnh

Quy chế đào tạo đại học theo học chế tín chỉ của **Trường Đại học Nguyễn Trãi (NTU)** bao gồm nhiều văn bản quy phạm chi tiết về: điều kiện đăng ký tín chỉ, thang điểm đánh giá, học lại/cải thiện, cảnh báo học vụ, xét cấp học bổng khuyến khích học tập, thực tập/đồ án tốt nghiệp (`datn`) và khai thác thư viện số (`dlib`). Khi gặp vướng mắc hoặc cần đối chiếu bảng điểm/tài liệu cá nhân với quy chế hiện hành, sinh viên thường mất nhiều thời gian tra cứu thủ công hoặc phải chờ hỏi trực tiếp tại Phòng Quản lý Đào tạo.

### 1.2. Kiến trúc & Mục tiêu Giải pháp

**NTU EduBot** kết hợp **FastAPI Backend**, **2 cổng giao diện Vanilla HTML/CSS/JS** phục vụ trực tiếp trên cùng máy chủ, và **FastMCP Server** theo kiến trúc **Multi-Agent + RAG**:

- **Chính xác, có căn cứ & Cross-Check 3 trụ cột (Zero Hallucination)**: Chỉ trả lời dựa trên văn bản quy chế chính thức và tài liệu cá nhân hợp lệ, trích dẫn rõ điều khoản kèm độ liên quan; tự động đối chiếu 3 trụ cột (`student_audit_agent`: tài liệu sinh viên OCR/Word ↔ kho quy chế `rules`/`datn`/`dlib` ↔ cấu hình GPA) kèm Structured Output (`can_nguoi_xu_ly`, `ly_do_chuyen_giao_vu`, `do_tin_cay`).
- **2 cổng giao diện Vanilla HTML/CSS/JS tích hợp**:
  - **Cổng Sinh viên (`/`)**: Hỏi đáp SSE streaming, chuyển đổi phạm vi tra cứu (`rules`, `datn`, `dlib`), upload/quét camera tài liệu cá nhân, quản lý phiên chat & Thùng rác 30 ngày, bộ nhớ dài hạn (`memory.py`) & thông báo học vụ chủ động (**Proactive Alerts**), xuất Word/JSON, nhập liệu giọng nói.
  - **Cổng Giáo vụ & Quản trị (`/admin`)**: Quản lý Kho Quy chế (`document_chunks`), tùy biến Cấu hình GPA & Học bổng, giám sát **Traces OpenTelemetry** cục bộ (mặc định `include_background=false` lọc request nền) và phê duyệt các yêu cầu **HITL** (Human-in-the-Loop).
- **Multi-Model Orchestrator & 5 Công cụ Agent (`orchestrator.py`, `sub_agents.py`, `tools/`)**:
  - Phân tách 3 tác tử theo nguyên tắc **Least-Privilege** (`chitchat_agent`, `regulation_agent`, `student_audit_agent`) và điều phối model nhanh/mạnh (`LLM_FAST_MODEL`: `gemini-3.5-flash-lite`, `LLM_STRONG_MODEL`: `gemini-3.8-flash`), hỗ trợ xoay vòng key Gemini cả chuẩn `AIza...` lẫn chuẩn `AQ.`.
  - Chủ động gọi 5 công cụ chuẩn hóa qua Gemini Function Calling (`tra_quy_che`, `doc_file_sinh_vien`, `xuat_file_word`, `tra_cuu_cau_hinh_gpa`, `gui_yeu_cau_giao_vu`).
- **Định tuyến nhanh & Tối ưu chi phí**:
  - **Deterministic Router (`router.py`)**: Phân loại ý định (bao gồm HITL, xuất Word, khai báo hồ sơ cá nhân) và độ phức tạp câu hỏi dưới `1ms`, tự động chuyển nhánh chào hỏi/ngoài phạm vi sang fast-path không tốn embedding.
  - **Gemini Context Prompt Caching (`prompt_cache.py`)**: Lưu cache tiền tố dài bằng SHA-256 `prefix_hash` (TTL mặc định `1800s`).
- **Bảo mật đa tầng (Defense-in-Depth Guardrails & Anti-IDOR Fail-Closed)**:
  - Chặn Prompt Injection qua 3 tầng: Regex (`guardrails.py`) → mô hình ML thuần Python (`injection_classifier.py`) → LLM Judge tùy chọn (fail-open).
  - Cô lập tài liệu sinh viên bằng XML `<student_upload>` và `<student_memory>` tách khỏi `<official_regulation>`, xác thực Sinh viên & Giáo vụ bằng Signed HMAC Token (`HttpOnly` cookie + Bearer, PIN băm PBKDF2-SHA256, `resolve_student_or_admin()` **Fail-Closed**), Rate Limiter cửa sổ trượt (`SlidingWindowRateLimiter`) dùng chung và kiểm tra chống IDOR xuyên suốt API, Tool, Repository.
- **Dual-Write Vector Store linh hoạt (Zero-Docker Fail-Open)**: Mặc định dùng **MongoDB** làm nguồn chân lý (`VECTOR_BACKEND="mongodb"`) để chạy ngay không cần Docker; hỗ trợ tùy chọn đồng bộ **Qdrant** (`VECTOR_BACKEND="qdrant"`) kèm tự động fail-open về MongoDB khi Qdrant gián đoạn.
- **Giám sát chuẩn Production & Giao thức mở**: Ghi log JSON một dòng (`backend/logs/ntu_edubot.log`), lưu OpenTelemetry traces cục bộ (`backend/logs/otel_traces.jsonl`, tùy chọn đẩy lên Langfuse Cloud / OTLP), và mở kết nối **FastMCP Server** (`backend/app/mcp_server.py`).

---

## 🏛️ 2. Kiến trúc Hệ thống (System Architecture)

Luồng xử lý từ 2 cổng giao diện và MCP/API Client qua FastAPI Middleware, Orchestrator 4 trạng thái, Guardrails 3 tầng, Sub-Agents và tầng lưu trữ Dual-Write:

```mermaid
flowchart TD
    subgraph ClientLayer["1. Cổng Giao diện & Client Tích hợp"]
        StudentPortal["Cổng Sinh viên (GET / - Vanilla HTML/CSS/JS)"]
        AdminPortal["Cổng Giáo vụ (/admin - Docs, GPA, Traces, HITL Approvals)"]
        MCPClient["MCP / OpenAPI Clients (ntu-edubot-mcp, /docs)"]
    end

    subgraph GatewayLayer["2. Tầng API, Middleware & Xác thực (FastAPI)"]
        LogMiddleware["Pure-ASGI RequestContextLoggingMiddleware (X-Request-ID & JSON Log)"]
        APIRouter["Central API Router (/api/v1/auth, /admin, /chat, /documents, /voice)"]
        AuthGuard["Fail-Closed HMAC Auth, Rate Limiter & Anti-IDOR Guard"]
    end

    subgraph AgentLayer["3. Multi-Agent Orchestrator & Bảo mật 3 tầng"]
        InputGuard["Node 1: Guardrails (Regex + ML Classifier + optional LLM Judge)"]
        RouterModel["Node 2: Deterministic Router (<1ms) & Model Selector (Fast / Strong)"]
        SubAgents["Node 3: Sub-Agents Least-Privilege (chitchat / regulation / student_audit)"]
        RAGPipeline["RAG Pipeline + Cross-Check 3 Pillars + Hybrid Reranker + XML Isolation"]
        PromptCache["PromptCacheManager (SHA-256 Prefix Hash, TTL 1800s)"]
        GeminiTools["Gemini Function Calling + 5 Agent Tools (bao gồm gui_yeu_cau_giao_vu HITL)"]
        OutputGuard["Node 4: Structured Output Validator & Output PII/Secret Sanitizer"]
    end

    subgraph DataLayer["4. Dữ liệu Dual-Write & Giám sát Observability"]
        MongoDB[("MongoDB Source of Truth (6 Collections)")]
        Qdrant[("Qdrant Vector DB (Tùy chọn Dual-Write, Fail-Open)")]
        Observability["Logs JSON (ntu_edubot.log) & OpenTelemetry (otel_traces.jsonl / Langfuse)"]
    end

    StudentPortal & AdminPortal & MCPClient --> LogMiddleware
    LogMiddleware --> APIRouter
    APIRouter --> AuthGuard
    AuthGuard --> InputGuard
    InputGuard --> RouterModel
    RouterModel -->|"chitchat_agent"| OutputGuard
    RouterModel -->|"regulation_agent / student_audit_agent"| SubAgents
    SubAgents --> RAGPipeline
    RAGPipeline <--> MongoDB
    RAGPipeline <-.->|"Fail-Open"| Qdrant
    RAGPipeline --> PromptCache
    PromptCache --> GeminiTools
    GeminiTools <-->|"ToolContext Anti-IDOR"| MongoDB
    GeminiTools --> OutputGuard
    OutputGuard -->|"SSE Stream / Structured JSON"| ClientLayer
    LogMiddleware & InputGuard & RouterModel & GeminiTools -.->|"Trace Spans & Metrics"| Observability
```

---

## 🛡️ 3. Cơ chế Bảo mật, Guardrails & Observability

### 3.1. Orchestrator 4 Trạng thái, Sub-Agents & 5 Công cụ Agent

`AgentOrchestrator` (`backend/app/services/agent/orchestrator.py`) điều phối từng lượt hỏi đáp theo 4 nút tường minh: `input_guardrail -> route_and_select_model -> dispatch_sub_agent -> output_sanitize`.

- **3 Sub-Agents phân quyền tối thiểu (`sub_agents.py`)**:
  - `chitchat_agent`: Xử lý chào hỏi, cảm ơn, hướng dẫn UI và từ chối ngoài phạm vi (`0` tools, `LLM_FAST_MODEL`).
  - `regulation_agent`: Tra cứu quy chế (`rules`, `datn`, `dlib`, `general`), cấu hình GPA, chuyển yêu cầu giáo vụ và xuất Word (`4` tools, không được gọi `doc_file_sinh_vien`).
  - `student_audit_agent`: Chuyên trách đối chiếu 3 trụ cột trên tài liệu cá nhân của sinh viên (`5` tools, luôn chạy `LLM_STRONG_MODEL`).
- **Bộ 5 Công cụ Agent (`backend/app/services/agent/tools/`)** chạy qua `dispatch_tool()` với validate Pydantic và nhận `ToolContext(student_id, session_id, is_admin, request_id)` do server tiêm vào (LLM không bao giờ tự truyền `student_id` hay `is_admin`):
  - `tra_quy_che`: Tìm kiếm ngữ nghĩa kết hợp Local Hybrid Reranker trong kho văn bản quy chế chính thức (`scope="official"`).
  - `doc_file_sinh_vien`: Đọc tài liệu cá nhân sinh viên tải lên, ép buộc kiểm tra quyền sở hữu `ctx.student_id` (chặn truy cập chéo IDOR và ghi log `stage="authz"`).
  - `xuat_file_word`: Tạo biên bản tư vấn học vụ định dạng `.docx` lưu vào thư mục dữ liệu chuẩn hóa.
  - `tra_cuu_cau_hinh_gpa`: Tra cứu trọng số điểm, thang quy đổi chữ/hệ 4 và ngưỡng xét học bổng hiện hành của NTU.
  - `gui_yeu_cau_giao_vu`: Khởi tạo yêu cầu hành chính **Human-in-the-Loop (HITL)** lưu vào `system_configs` ở trạng thái `pending_approval` để cán bộ Giáo vụ phê duyệt/từ chối trên `/admin`.

### 3.2. Phòng thủ Prompt Injection 3 Tầng, XML Isolation & Anti-IDOR (`guardrails.py`, `injection_classifier.py`)

- **Chống Direct Prompt Injection (3 tầng)**:
  1. **Tier-1 (Deterministic Regex)**: `check_input()` kiểm tra độ dài tối đa 4.000 ký tự và các mẫu lệnh vượt quyền / đánh cắp chỉ thị hệ thống.
  2. **Tier-2 (Pure-Python ML Classifier)**: `injection_classifier.py` sử dụng đặc trưng từ vựng & trọng số huấn luyện từ `guardrail_corpus.json` (`GUARDRAIL_ML_BLOCK_THRESHOLD=0.72`, `GUARDRAIL_ML_SUSPICIOUS_THRESHOLD=0.45`).
  3. **Tier-3 (Optional LLM Judge)**: Khi bật `GUARDRAIL_LLM_JUDGE_ENABLED=true`, vùng xám (`0.45..0.72`) được thẩm định lại bằng Gemini theo cơ chế fail-open.
- **Chống Indirect Prompt Injection**: Dữ liệu từ OCR/file sinh viên tải lên được bọc trong `<student_upload>` và hồ sơ bộ nhớ dài hạn được bọc trong `<student_memory>` (tự động escape thẻ đóng giả mạo), tách biệt hoàn toàn với `<official_regulation>` của Nhà trường.
- **Lọc đầu ra & Structured Output**: `sanitize_output()` chặn rò rỉ `SYSTEM_PROMPT`, che thông tin nhạy cảm (`AIza...`, `AQ.`, `sk-...`, JWT, Bearer token, CCCD 12 số, SĐT cá nhân) nhưng giữ nguyên đường dây nóng chính thức của NTU (`0981924302`, `02433120468`). Khi phát hiện độ tin cậy thấp hoặc yêu cầu nhạy cảm, mô hình gắn cờ `can_nguoi_xu_ly` và `ly_do_chuyen_giao_vu`.
- **Xác thực Fail-Closed, Rate Limiting & Chống Bypass Anti-IDOR**:
  - Sinh viên đăng nhập qua `POST /api/v1/auth/student/login` bằng MSSV + PIN (hash PBKDF2-SHA256 trong `asyncio.to_thread`) nhận Signed HMAC Token (`HttpOnly` cookie `ntu_student_token`), luôn bị ép `role="student"`; các helper HMAC dùng chung `_sign_hmac_token()` / `_verify_hmac_token()` tách riêng khóa ký Admin và Sinh viên.
  - `resolve_student_or_admin()` hoạt động **Fail-Closed** (từ chối `401` khi Bearer hoặc student cookie hết hạn/hỏng mà không lùi về cookie Admin); bước khởi tải kiểm tra phiên hỗ trợ `?optional=1` trên `/admin-me` và `/student/me` để tránh lỗi console `401` khi chưa đăng nhập.
  - Dùng chung `SlidingWindowRateLimiter` (`app/core/security.py`) cho đăng nhập PIN (`10` lần sai/`300s` theo IP + endpoint) và `/api/v1/voice/transcribe` (`20` req/`60s`, giới hạn **15 MB**, bắt buộc đăng nhập); `POST /api/v1/chat/sessions/import-json` giới hạn **2 MB** (`<= 500` tin nhắn, tự động remap `session_id` chống ghi đè phiên người khác).
- **Bộ nhớ Dài hạn & Thông báo Chủ động (`memory.py`, `chat_student.py`)**:
  - Tự động trích xuất dữ kiện học vụ sinh viên (khóa học, ngành, GPA, tín chỉ còn nợ...) bằng Regex thuần Python (`0` LLM call) lưu trong `students.memory_profile` có ngân sách ký tự và tái sử dụng xuyên phiên qua `/api/v1/chat/memory`.
  - Sinh cảnh báo chủ động (`GET /api/v1/chat/notifications` & `POST /api/v1/chat/notifications/ack`) hoàn toàn xác định (`0` LLM call): thông báo đơn HITL Giáo vụ vừa duyệt/từ chối, cảnh báo ngưỡng GPA và nhắc hạn nộp ĐATN.

### 3.3. Structured JSON Logging & OpenTelemetry Observability (`logging.py`, `telemetry.py`)

- **Structured JSON Logs (`app/core/logging.py`)**: Gắn `X-Request-ID` xuyên suốt `ContextVar` và Pure-ASGI middleware không làm nghẽn SSE; ghi log UTF-8 một dòng ra `backend/logs/ntu_edubot.log` (`_SafeRotatingFileHandler`: 5MB × 5 bản lưu, an toàn WinError 32 trên Windows) với che secret (`AIza...`, `AQ.`, Bearer) tự động và `log_latency()` cho từng pha (`ocr`, `vector`, `rerank`, `llm`, `tool_call`, `guardrail`, `router`, `cache`).
- **OpenTelemetry Tracing (`app/core/telemetry.py`)**:
  - `LocalJsonlSpanProcessor` mặc định ghi span xoay vòng ra `backend/logs/otel_traces.jsonl` (tối đa 5MB × 3 bản, bỏ qua khóa WinError 32 không làm mất span), gom nhóm theo `trace_id` kèm thống kê token (bao gồm `thinking_tokens`), chi phí ước tính và độ trễ; hiển thị trực tiếp qua `GET /api/v1/admin/traces` (offload bằng `asyncio.to_thread`, mặc định `include_background=false` ẩn polling nền) và tab **Traces** trong `/admin`.
  - Tùy chọn đẩy song song qua OTLP/HTTP sang **Langfuse Cloud** hoặc Collector ngoài khi cấu hình cặp khóa `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` (hoặc `OTEL_EXPORTER_OTLP_ENDPOINT`) theo cơ chế fail-open.

---

## 🗄️ 4. Cơ sở Dữ liệu MongoDB & Vector Store

Hệ thống chuẩn hóa dữ liệu trên **6 Collections** trong MongoDB (nguồn chân lý — Source of Truth), được khởi tạo đồng bộ qua `scripts/db/setup_local_mongo.py`:

| STT | Collection        | Indexes Chính                                                                                                 | Vai trò & Mục đích Nghiệp vụ                                                                                                                      |
| :-: | :---------------- | :------------------------------------------------------------------------------------------------------------ | :------------------------------------------------------------------------------------------------------------------------------------------------ |
|  1  | `document_chunks` | `chunk_id` (Unique), `metadata.doc_id`, `metadata.scope`, `metadata.category`                                 | Lưu vector chunks quy chế chính thức (`scope="official"`, `category`: `rules`, `datn`, `dlib`, `general`) và 3 văn bản gốc được bảo vệ.          |
|  2  | `student_chunks`  | `chunk_id` (Unique), `metadata.doc_id`, `metadata.student_id`, `metadata.created_at`, `metadata.chunk_index`  | Cách ly hoàn toàn vector chunks tài liệu cá nhân của từng sinh viên (PDF, Word, ảnh OCR/Camera) theo `student_id`.                              |
|  3  | `chat_histories`  | `session_id`, `(session_id, timestamp)`                                                                       | Lưu từng tin nhắn hỏi đáp, căn cứ trích dẫn nguồn, Structured Output (`needs_human_review`, `escalation_reason`, `do_tin_cay`) và phản hồi.     |
|  4  | `chat_sessions`   | `session_id` (Unique), `is_deleted`, `student_id`, `(is_pinned, updated_at)`                                  | Quản lý metadata phiên chat: Đổi tên, Ghim lên đầu, Xóa mềm vào Thùng rác (30 ngày), Khôi phục và Xóa vĩnh viễn.                                 |
|  5  | `students`        | `student_id` (MSSV Unique), `role`, `last_active`                                                             | Lưu hồ sơ sinh viên, mã PIN băm PBKDF2-SHA256 (`pin_hash`), bộ nhớ học vụ dài hạn (`memory_profile`) và khóa cứng `role="student"`.               |
|  6  | `system_configs`  | `config_id` (Unique)                                                                                          | Lưu cấu hình công thức GPA/thang điểm/ngưỡng học bổng (`ntu_gpa_config`) và các yêu cầu phê duyệt học vụ HITL (`kind="hitl_approval_request"`).     |

Ngoài MongoDB, lớp `RoutingVectorRepository` (`vector_repo.py`) hỗ trợ ghi kép (**Dual-Write**) sang **Qdrant** (`qdrant_repo.py`) khi bật `VECTOR_BACKEND="qdrant"` để tăng tốc tìm kiếm vector, đồng thời tự động **fail-open** về MongoDB khi Qdrant không khả dụng.

---

## 🛠️ 5. Công nghệ Sử dụng (Tech Stack)

| Hạng mục                       | Công nghệ                                                                                    | Phiên bản / Mô tả                                                                                                           |
| :----------------------------- | :------------------------------------------------------------------------------------------- | :-------------------------------------------------------------------------------------------------------------------------- |
| **Backend Framework**          | [FastAPI](https://fastapi.tiangolo.com/)                                                     | `>= 0.115.0` (Async/await, SSE Streaming, OpenAPI)                                                                          |
| **ASGI Web Server**            | [Uvicorn](https://www.uvicorn.org/)                                                          | `>= 0.30.0` (Chuẩn ASGI production)                                                                                         |
| **Giao diện Frontend**         | **Vanilla HTML5 / CSS3 / JS** + GSAP (`motion.js`)                                           | 2 cổng phục vụ trực tiếp qua FastAPI StaticFiles: `/` (Sinh viên) & `/admin` (Giáo vụ & Quản trị)                           |
| **Database & Source of Truth** | **MongoDB Local / Atlas** (`motor>=3.6.0`, `pymongo>=4.9.0`)                                 | Lưu 6 collections chuẩn hóa và Vector Search mặc định (`VECTOR_BACKEND="mongodb"`)                                          |
| **Vector DB Tùy chọn**         | [Qdrant](https://qdrant.tech/) (`qdrant-client>=1.12.0`)                                     | Hỗ trợ Dual-Write & tìm kiếm vector hiệu năng cao khi bật `VECTOR_BACKEND="qdrant"` (fail-open về MongoDB)                   |
| **Generative LLM & Agent**     | **Google Gemini** (`google-genai>=1.0.0`)                                                    | `gemini-3.8-flash` (`LLM_MODEL` / `LLM_STRONG_MODEL`) & `gemini-3.5-flash-lite` (`LLM_FAST_MODEL`), Context Prompt Caching, hỗ trợ key `AIza` & `AQ.` |
| **Embedding Model**            | **Google Gemini Embedding**                                                                  | `gemini-embedding-001` (`768` dimensions)                                                                                   |
| **Reranking Engine**           | **Local Hybrid Reranker**                                                                    | Thuần Python nội bộ (Cosine Similarity + Keyword Boost ưu tiên Điều/Khoản/Tiêu đề)                                          |
| **Guardrails & Bảo mật**       | Regex + ML thuần Python + Signed HMAC / PBKDF2                                               | 3 tầng chống Prompt Injection (`injection_classifier.py`), XML isolation, Fail-Closed Auth, Rate Limit & chống IDOR         |
| **Observability**              | **OpenTelemetry** (`opentelemetry-api`, `opentelemetry-sdk`, `otlp-http`)                    | Ghi JSONL cục bộ (`otel_traces.jsonl`), xem tại `/admin` (`include_background=false`) và tùy chọn đẩy sang Langfuse Cloud   |
| **OCR & Tài liệu**             | `pypdf>=5.0.0`, `Pillow>=10.4.0`, `python-docx>=1.1.2`, Gemini Vision OCR                    | Xử lý PDF số, PDF scan ảnh, Camera OCR và xuất file Word                                                                    |
| **MCP Protocol**               | **FastMCP** (`mcp>=1.2.0`)                                                                   | Máy chủ `ntu-edubot-mcp` giao tiếp `stdio` / `SSE` loopback (`127.0.0.1`) với các IDE và AI client ngoài                    |
| **Kiểm định & Cấu hình**       | `Pydantic v2` (`>=2.9.0`), `pydantic-settings`, `python-dotenv`                              | Validate schema API/Tools và quản lý cấu hình môi trường `.env`                                                             |
| **Âm thanh**                   | Web Speech API & MediaRecorder                                                               | Thu âm Microphone (STT tiếng Việt qua `/api/v1/voice/transcribe`, bắt buộc đăng nhập, tối đa 15 MB) và đọc câu trả lời (TTS) |
| **Kiểm thử (Testing)**         | `pytest` & `pytest-asyncio`                                                                  | **20 bộ kiểm thử** chạy cô lập hoàn toàn trên DB test `ntu_edubot_test_db`                                                  |

---

## 📁 6. Cấu trúc Thư mục Dự án

```text
NTU-Edubot/
├── docs/
│   └── diagrams/                       # Bộ 13 sơ đồ UML chuẩn PlantUML (.puml) & tài liệu ánh xạ (README.md)
├── frontend/                           # Giao diện 2 cổng Vanilla HTML/CSS/JS phục vụ qua FastAPI (classic defer)
│   ├── index.html                      # Cổng Sinh viên (GET /)
│   ├── admin.html                      # Cổng Giáo vụ & Quản trị (GET /admin)
│   ├── css/
│   │   ├── style.css                   # Điểm nạp thứ tự CSS cascade (@import)
│   │   ├── tokens.css                  # Design tokens màu sắc, typography & spacing
│   │   ├── layout.css                  # Bố cục tổng thể, sidebar, grid & .modal-dialog-xl (880px)
│   │   ├── chat.css                    # Kiểu dáng Cổng Sinh viên, khung chat, trích dẫn & responsive
│   │   └── admin.css                   # Kiểu dáng Cổng Giáo vụ, bảng GPA, Traces & hàng đợi HITL
│   └── js/
│       ├── api.js                      # Client gọi REST/SSE API, auth token, ?optional=1 & quản lý lỗi
│       ├── motion.js                   # Vi chuyển động GSAP tối ưu hiệu năng cho tab pill, swapTitle, bộ đếm
│       ├── chat/                       # Các module Cổng Sinh viên dưới namespace window.NTUChat
│       │   ├── state.js                # Trạng thái phiên chat, DOM refs & helper dùng chung
│       │   ├── sessions.js             # Quản lý danh sách phiên, đổi tên, ghim, Thùng rác & xuất/nhập JSON/Word
│       │   ├── memory_alerts.js        # Bộ nhớ dài hạn (/chat/memory) & thông báo chủ động (/chat/notifications)
│       │   └── attachments.js          # Upload tài liệu cá nhân, Live Camera OCR & thu âm giọng nói
│       ├── main.js                     # Khởi tạo Cổng Sinh viên, stream SSE & đồng bộ nút Gửi/Dừng
│       ├── admin/                      # Các module Cổng Giáo vụ dưới namespace window.NTUAdmin
│       │   ├── state.js                # Trạng thái Cổng Giáo vụ, DOM refs & helper dùng chung
│       │   ├── docs_manager.js         # Quản lý Kho quy chế, upload chính thức, camera OCR & khôi phục seed
│       │   ├── gpa_editor.js           # Trình chỉnh sửa cấu hình GPA, học bổng & hạn nộp ĐATN
│       │   ├── traces_viewer.js        # Trình xem OpenTelemetry Traces (tùy chọn Hiện cả request nền)
│       │   └── hitl_queue.js           # Hàng đợi phê duyệt/từ chối yêu cầu học vụ HITL
│       └── admin.js                    # Khởi tạo Cổng Giáo vụ, xác thực PIN & điều hướng tab
├── backend/
│   ├── app/
│   │   ├── api/
│   │   │   ├── v1/
│   │   │   │   ├── admin.py            # /admin/traces (include_background) & /admin/approvals (HITL decision)
│   │   │   │   ├── auth.py             # Đăng nhập/đăng xuất/kiểm tra phiên (?optional=1) & dùng chung SlidingWindowRateLimiter
│   │   │   │   ├── chat.py             # SSE /chat/stream, /chat/message, stats/GPA & re-export route chat
│   │   │   │   ├── chat_sessions.py    # Vòng đời phiên, Thùng rác 30 ngày, export Word/JSON & import-json (<= 2 MB)
│   │   │   │   ├── chat_student.py     # Bộ nhớ dài hạn (/chat/memory) & thông báo chủ động (/chat/notifications*)
│   │   │   │   ├── document.py         # HTTP/RBAC tài liệu (ủy quyền vector_repo & ingestion_service, fail-closed file)
│   │   │   │   └── voice.py            # STT tiếng Việt (yêu cầu auth, <= 15 MB, rate limit) & cấu hình TTS
│   │   │   └── router.py               # Central Router gộp các domain routers dưới /api/v1
│   │   ├── core/
│   │   │   ├── config.py               # Pydantic Settings (.env, Gemini 3.8/3.5, Qdrant, CORS, OTEL/Langfuse, Guardrails)
│   │   │   ├── key_manager.py          # Round-Robin xoay vòng đa Gemini API keys (hỗ trợ cả 'AIza' & 'AQ.')
│   │   │   ├── logging.py              # Structured JSON Logging (_SafeRotatingFileHandler, che secret 'AIza'/'AQ.')
│   │   │   ├── security.py             # CORS tường minh, SlidingWindowRateLimiter, HMAC token helpers, PBKDF2 PIN & Fail-Closed Auth
│   │   │   └── telemetry.py            # OpenTelemetry LocalJsonlSpanProcessor (WinError 32 safe) & optional Langfuse/OTLP
│   │   ├── db/
│   │   │   ├── mongodb.py              # Quản lý pool kết nối Motor bất đồng bộ (chuẩn 6 collections)
│   │   │   └── repositories/
│   │   │       ├── admin_repo.py       # Quản trị system_configs (GPA, proactive config), admin stats & quy trình HITL
│   │   │       ├── chat_repo.py        # Thao tác chat_histories, chat_sessions, students (memory_profile) & delegates sang admin_repo
│   │   │       ├── qdrant_repo.py      # QdrantVectorRepository, auto-ensure collection & retry backoff
│   │   │       └── vector_repo.py      # RoutingVectorRepository đóng gói MongoDB aggregate/CRUD & Dual-write Qdrant fail-open
│   │   ├── models/
│   │   │   ├── chat_model.py           # Schemas: ChatRequest, Auth requests, HitlDecisionRequest, GpaConfigModel...
│   │   │   └── doc_model.py            # Schemas: DocumentMetadata (scope, category, student_id, chunk_index)
│   │   ├── services/
│   │   │   ├── ingestion_service.py    # DocumentIngestionService: bóc tách text/XLSX/OCR/Camera (to_thread), chunking & seed
│   │   │   ├── agent/
│   │   │   │   ├── security/
│   │   │   │   │   ├── __init__.py     # Re-export symbols từ guardrails & injection_classifier
│   │   │   │   │   ├── guardrail_corpus.json   # Bộ ngữ liệu huấn luyện cho ML Prompt-Injection Classifier
│   │   │   │   │   ├── guardrails.py           # Input/Output Guardrails 3 tầng, XML Isolation, Structured Output & PII/AQ. Redaction
│   │   │   │   │   └── injection_classifier.py # Mô hình ML thuần Python phát hiện Prompt Injection
│   │   │   │   ├── tools/
│   │   │   │   │   ├── __init__.py
│   │   │   │   │   ├── context.py      # ToolContext (student_id, session_id, is_admin, request_id)
│   │   │   │   │   ├── handlers.py     # Thực thi 5 Agent tools + kiểm tra quyền chống IDOR & HITL
│   │   │   │   │   └── registry.py     # Khai báo Gemini FunctionDeclaration & Pydantic dispatch_tool()
│   │   │   │   ├── __init__.py
│   │   │   │   ├── memory.py           # Trích xuất & tuần tự hóa bộ nhớ học vụ dài hạn (0 LLM call)
│   │   │   │   ├── orchestrator.py     # AgentOrchestrator 4 trạng thái điều phối Sub-Agents
│   │   │   │   ├── prompt_cache.py     # PromptCacheManager (SHA-256 prefix cache + TTL refresh)
│   │   │   │   ├── router.py           # Deterministic Router (<1ms), phân nhánh HITL/Word & Fast/Strong model
│   │   │   │   └── sub_agents.py       # 3 Sub-Agents least-privilege: chitchat, regulation, student_audit
│   │   │   ├── rag/
│   │   │   │   ├── __init__.py
│   │   │   │   ├── embedding.py        # Sinh vector với gemini-embedding-001 (768D)
│   │   │   │   ├── rag_pipeline.py     # Điều phối RAG, Cross-Check 3 Pillars, auto-repair & LLM call
│   │   │   │   └── reranker.py         # Local Hybrid Reranker thuần Python (Cosine + Keyword boost)
│   │   │   ├── llm/
│   │   │   │   ├── __init__.py
│   │   │   │   └── llm.py              # GeminiLLM (Gemini 3.8/3.5), Function Calling loop, SSE & Smart Offline Fallback
│   │   │   ├── __init__.py
│   │   │   ├── ocr_service.py          # Bóc tách văn bản PDF và Gemini Vision OCR (hỗ trợ key 'AQ.')
│   │   │   └── voice_service.py        # Xử lý âm thanh đa phương thức (hỗ trợ key 'AQ.')
│   │   ├── utils/
│   │   │   ├── file_handler.py         # Lưu trữ và dọn dẹp file tạm an toàn
│   │   │   └── text_splitter.py        # Cắt văn bản theo cấu trúc Chương, Điều, Khoản
│   │   ├── main.py                     # FastAPI App, StaticFiles, /, /admin, /api/v1/status & /health
│   │   └── mcp_server.py               # FastMCP Thin Adapter Server (stdio mặc định / SSE cổng 8001)
│   ├── tests/
│   │   ├── test_agent_eval.py                  # 18 kịch bản đánh giá Agent Eval (TC01–TC18)
│   │   ├── test_agent_tools.py                 # Kiểm thử 5 Agent tools (bao gồm HITL) & Function Calling
│   │   ├── test_logging.py                     # Kiểm thử JSON Log, X-Request-ID & che secret AIza/AQ.
│   │   ├── test_mcp_server.py                  # Kiểm thử FastMCP Server, 4 tools, anti-IDOR & SSE loopback guard
│   │   ├── test_memory_and_proactivity.py      # Kiểm thử Long-Term Memory & Proactive Alerts (HITL/GPA/ĐATN)
│   │   ├── test_ml_guardrails.py               # Kiểm thử Guardrails 3 tầng (Regex + ML Classifier + LLM Judge)
│   │   ├── test_modular_split.py               # Kiểm thử tách module backend/frontend, vector_repo & UI UAT fixes
│   │   ├── test_multi_model_orchestrator.py    # Kiểm thử Multi-Model Orchestrator & Sub-Agents least-privilege
│   │   ├── test_performance_patch.py           # Kiểm thử offload asyncio.to_thread (PBKDF2/OCR/Pillow) & read-only list_sessions
│   │   ├── test_phase1_p0_security.py          # Kiểm thử bảo mật P0, git hygiene, Admin PIN, RBAC & seed protection
│   │   ├── test_prompt_cache.py                # Kiểm thử Gemini Context Prompt Caching
│   │   ├── test_qdrant_repo.py                 # Kiểm thử QdrantVectorRepository, dual-write & fail-open
│   │   ├── test_rag_e2e.py                     # Kiểm thử E2E cổng / & /admin, Auth, RAG & SSE
│   │   ├── test_rag_pipeline_fixes.py          # Kiểm thử rag_pipeline, HITL/Word passthrough, memory ack & key AQ.
│   │   ├── test_reranker.py                    # Kiểm thử Local Hybrid Reranker (Cosine + Keyword boost)
│   │   ├── test_security_guardrails_router.py  # Kiểm thử Anti-IDOR, Guardrails & Router
│   │   ├── test_security_hardening_patch.py    # Kiểm thử anti-IDOR naming, Fail-Closed Auth, CORS, import-json & sync allowlist
│   │   ├── test_structured_output.py           # Kiểm thử Structured Output, escalation & SSE done metadata
│   │   ├── test_student_auth_hitl.py           # Kiểm thử Student HMAC Token, Rate Limiter dùng chung, anti-IDOR & HITL
│   │   └── test_telemetry.py                   # Kiểm thử OpenTelemetry JSONL, lọc polling, thinking_tokens & /admin/traces
│   ├── data_sample/
│   │   ├── quy_che_dao_tao_ntu.txt             # Bộ dữ liệu mẫu Quy chế Đào tạo tín chỉ NTU
│   │   ├── quy_dinh_datn_hoc_thuat_ntu.txt     # Quy định Đồ án Tốt nghiệp & Thực tập (datn)
│   │   ├── quy_dinh_dlib_ntu.txt               # Hướng dẫn khai thác Thư viện số DLib (dlib)
│   │   └── tong_quan_dai_hoc_nguyen_trai_ntu.md # Tài liệu giới thiệu tổng quan Đại học Nguyễn Trãi
│   ├── logs/                           # Chứa ntu_edubot.log và otel_traces.jsonl (git-ignored)
│   ├── .env.example                    # File mẫu biến môi trường (Zero-Docker mặc định, không chứa key thật)
│   ├── conftest.py                     # Fixture cô lập database test (ntu_edubot_test_db) & reset rate limiters
│   ├── pytest.ini                      # Cấu hình pytest (asyncio_mode = auto, testpaths = tests)
│   └── requirements.txt                # 18 gói thư viện lõi Python
├── scripts/
│   ├── db/
│   │   ├── seed_ntu_data.py            # Script nạp dữ liệu quy chế mẫu vào MongoDB/Vector Store
│   │   ├── setup_local_mongo.py        # Script khởi tạo 6 collections, indexes và ntu_gpa_config
│   │   └── sync_mongo_to_qdrant.py     # Script đồng bộ toàn bộ chunks từ MongoDB sang Qdrant khi demo
│   └── dev/
│       └── update_map_and_allcode.py   # Công cụ đồng bộ map.txt / allcode.txt (hỗ trợ cờ --compact rút gọn)
├── .gitignore
├── allcode.txt / allcode_compact.txt   # Tổng hợp mã nguồn tự động (bản đầy đủ & bản rút gọn, git-ignored)
├── docker-compose.yml                  # Định nghĩa service Qdrant tùy chọn khi chạy demo qua Docker
├── map.txt / map_compact.txt           # Bản đồ cấu trúc tệp dự án (bản đầy đủ & bản rút gọn, git-ignored)
├── README.md
└── run_edubot.bat                      # Script 1-Click khởi chạy trên Windows (autostart Qdrant & mở Cổng Sinh viên /)
```

---

## ⚡ 7. Hướng dẫn Khởi chạy Nhanh (Quick Start)

### Cách 1: Khởi chạy Tự động 1-Click trên Windows (Khuyên dùng)

Tại thư mục gốc `NTU-Edubot/`, nhấp đúp vào:
👉 **`run_edubot.bat`**

Script tự động thực hiện tuần tự:
1. Kiểm tra và tạo/kích hoạt môi trường ảo `.venv`, cài thư viện từ `backend/requirements.txt`.
2. Kiểm tra dữ liệu hạt giống trong MongoDB (`ntu_quy_che_2026`); tự nạp nếu chưa có.
3. Đọc `backend/.env`: nếu `VECTOR_BACKEND=qdrant` và `QDRANT_URL` trỏ về `localhost` / `127.0.0.1`, tự kiểm tra `http://localhost:6333/readyz` và khởi chạy thu nhỏ binary `E:\tools\qdrant\qdrant.exe` (hoặc biến môi trường `QDRANT_BIN`) đúng thư mục chứa `storage`, nếu lỗi sau 15 giây vẫn fail-open để chạy Uvicorn bình thường.
4. Khởi chạy máy chủ Uvicorn tại cổng `8000` và mở thẳng trình duyệt tới **Cổng Sinh viên** (`http://localhost:8000/`, kèm log gợi ý URL `/admin` và `/docs`).

### Cách 2: Khởi chạy Thủ công

#### Bước 1: Tạo và kích hoạt Môi trường ảo

```bash
# Windows (CMD):
python -m venv .venv
.\.venv\Scripts\activate

# Linux / macOS / Git Bash:
python3 -m venv .venv
source .venv/bin/activate
```

#### Bước 2: Cài đặt thư viện

```bash
pip install --upgrade pip
pip install -r backend/requirements.txt
```

#### Bước 3: Sao chép & điền biến môi trường `backend/.env`

```bash
# Windows CMD:
copy backend\.env.example backend\.env

# Linux / macOS / Git Bash:
cp backend/.env.example backend/.env
```

Mở `backend/.env` (tệp này bị `.gitignore` loại trừ hoàn toàn, tuyệt đối không commit) và điền thông tin nội bộ của bạn theo mẫu:

```env
APP_NAME="NTU EduBot API"

# MongoDB Local hoặc Atlas (Nguồn chân lý)
MONGO_URI="mongodb://localhost:27017"
MONGO_DB_NAME="ntu_edubot_db"

# Bảo mật Admin, Sinh viên & CORS (tự đặt trong backend/.env)
ADMIN_PIN="<your_admin_pin>"
ADMIN_TOKEN_SECRET="<your_random_32_byte_secret>"
STUDENT_TOKEN_SECRET="<your_separate_student_secret>"
CORS_ALLOWED_ORIGINS="http://localhost:8000,http://127.0.0.1:8000"
# Lưu ý Production: đổi/tắt STUDENT_DEFAULT_PIN="123456" và không để trống STUDENT_TOKEN_SECRET

# Gemini API Keys (1 hoặc nhiều key cách nhau dấu phẩy để xoay vòng; hỗ trợ chuẩn AIza... hoặc AQ.)
GEMINI_API_KEYS="<your_gemini_api_key_1>,<your_gemini_api_key_2>"

# Mô hình AI chuẩn hóa
EMBEDDING_MODEL="gemini-embedding-001"
EMBEDDING_DIMENSION="768"
LLM_MODEL="gemini-3.8-flash"
LLM_FAST_MODEL="gemini-3.5-flash-lite"
LLM_STRONG_MODEL="gemini-3.8-flash"

# Chế độ Mặc định Local (Zero-Docker, Fail-Open)
VECTOR_BACKEND="mongodb"
OTEL_ENABLED="true"
OTEL_TRACE_FILE="logs/otel_traces.jsonl"
LANGFUSE_HOST=""
LANGFUSE_PUBLIC_KEY=""
LANGFUSE_SECRET_KEY=""
```

#### 🔀 Hai chế độ Cấu hình Môi trường (Local vs Demo Nâng cao)

| Chế độ | Vector Store | Observability / Traces | Cách kích hoạt nhanh |
| :--- | :--- | :--- | :--- |
| **Mặc định Local (Zero-Docker, Fail-Open)** | `VECTOR_BACKEND="mongodb"` (tìm kiếm trực tiếp trên MongoDB, không cần Docker hay Qdrant) | Để trống `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`, `OTEL_EXPORTER_OTLP_ENDPOINT`; trace ghi cục bộ tại `backend/logs/otel_traces.jsonl` và xem ngay ở tab **Traces** trên `/admin` | Chỉ cần MongoDB đang chạy + `GEMINI_API_KEYS` hợp lệ trong `backend/.env`. |
| **Chế độ Nâng cao khi Demo** | Đổi `VECTOR_BACKEND="qdrant"` trong `backend/.env` (vẫn tự động **fail-open** về MongoDB nếu Qdrant ngừng hoạt động) | Điền thêm `LANGFUSE_PUBLIC_KEY` và `LANGFUSE_SECRET_KEY` (tùy chọn `LANGFUSE_HOST`) trong `backend/.env` để đẩy span song song lên **Langfuse Cloud** | Khởi chạy Qdrant qua binary standalone (`E:\tools\qdrant\qdrant.exe` — được `run_edubot.bat` tự mở) hoặc `docker compose up -d qdrant` (`docker-compose.yml`), rồi chạy `python scripts/db/sync_mongo_to_qdrant.py`. |

#### 🔒 Lưu ý bảo mật khi triển khai Production

- **Tắt/đổi `STUDENT_DEFAULT_PIN`:** Giá trị `STUDENT_DEFAULT_PIN="123456"` chỉ phục vụ tự khởi tạo tài khoản demo cục bộ. Khi đưa lên môi trường thật, bắt buộc đổi hoặc vô hiệu hóa PIN mặc định và cấu hình riêng `STUDENT_TOKEN_SECRET` (`>= 32` ký tự, tách biệt với `ADMIN_TOKEN_SECRET`).
- **CORS tường minh (`CORS_ALLOWED_ORIGINS`):** Không dùng wildcard `*` khi bật cookie đăng nhập (`allow_credentials=True`); chỉ khai báo các origin được phép như `http://localhost:8000,http://127.0.0.1:8000` (hoặc tên miền chính thức của NTU).

#### Bước 4: Khởi tạo Database & Nạp dữ liệu mẫu

```bash
python scripts/db/setup_local_mongo.py
python scripts/db/seed_ntu_data.py
# Nếu chuyển sang VECTOR_BACKEND="qdrant", đồng bộ thêm sang Qdrant:
# python scripts/db/sync_mongo_to_qdrant.py
```

#### Bước 5: Khởi chạy Máy chủ Uvicorn (hoặc xuất bản đồ mã nguồn)

```bash
cd backend
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

- **Đồng bộ bản đồ & toàn bộ mã nguồn** (chỉ định `--compact` để loại `backend/tests/`, `backend/data_sample/`, `docs/diagrams/`, `.gitkeep` giúp giảm ~30% dòng cho ngữ cảnh review):

```powershell
.\.venv\Scripts\python.exe scripts\dev\update_map_and_allcode.py            # Xuất map.txt & allcode.txt đầy đủ
.\.venv\Scripts\python.exe scripts\dev\update_map_and_allcode.py --compact  # Xuất map_compact.txt & allcode_compact.txt rút gọn
```

- **Cổng Sinh viên**: [http://localhost:8000/](http://localhost:8000/)
- **Cổng Giáo vụ & Quản trị**: [http://localhost:8000/admin](http://localhost:8000/admin)
- **Trạng thái API JSON**: [http://localhost:8000/api/v1/status](http://localhost:8000/api/v1/status)
- **Health Check**: [http://localhost:8000/health](http://localhost:8000/health)
- **Swagger UI / ReDoc**: [http://localhost:8000/docs](http://localhost:8000/docs) · [http://localhost:8000/redoc](http://localhost:8000/redoc)

---

## 🧪 8. Kiểm thử Tự động & Agent Eval (`pytest`)

Toàn bộ **20 bộ kiểm thử tự động** chạy cô lập hoàn toàn trên database riêng `ntu_edubot_test_db` (cấu hình tự động qua `backend/conftest.py`, chạy 1 tiến trình đơn để không làm thay đổi dữ liệu trên `ntu_edubot_db`):

```powershell
# PowerShell (từ thư mục gốc NTU-Edubot):
$env:PYTHONPATH="backend"; .\.venv\Scripts\python.exe -m pytest backend\tests\ -v
```

```bash
# Git Bash (từ thư mục gốc NTU-Edubot):
PYTHONPATH=backend .venv/Scripts/python.exe -m pytest backend/tests/ -v
```

```cmd
:: Windows CMD (từ thư mục gốc NTU-Edubot):
set PYTHONPATH=backend && .venv\Scripts\python.exe -m pytest backend\tests\ -v
```

| STT | File Kiểm thử                        | Phạm vi Bao phủ                                                                                     |
| :-: | :----------------------------------- | :-------------------------------------------------------------------------------------------------- |
|  1  | `test_agent_eval.py`                 | 18 kịch bản Eval đầu-cuối (`TC01`–`TC18`): quy chế, ĐATN, DLib, OCR, Injection, Anti-IDOR & SSE    |
|  2  | `test_agent_tools.py`                | 5 Agent tools (bao gồm `gui_yeu_cau_giao_vu` HITL), Pydantic schema & vòng lặp Function Calling     |
|  3  | `test_logging.py`                    | Format JSON log một dòng UTF-8, `X-Request-ID`, `_SafeRotatingFileHandler` và ẩn secret `AIza`/`AQ.` |
|  4  | `test_mcp_server.py`                 | FastMCP Server (`ntu-edubot-mcp`): 4 MCP tools, chống IDOR, resource `ntu://gpa/config` & SSE guard |
|  5  | `test_memory_and_proactivity.py`     | Bộ nhớ dài hạn xuyên phiên (`memory.py`), XML `<student_memory>` & thông báo chủ động 0 LLM call   |
|  6  | `test_ml_guardrails.py`              | Defense-in-Depth Guardrails 3 tầng (Regex → Pure-Python ML classifier → optional LLM Judge)         |
|  7  | `test_modular_split.py`              | Tách module backend (`chat_sessions`, `chat_student`, `admin_repo`, `ingestion_service`) & JS/CSS UI |
|  8  | `test_multi_model_orchestrator.py`   | Định tuyến đa mô hình (`LLM_FAST_MODEL` / `LLM_STRONG_MODEL`), Sub-Agents & Orchestrator 4 bước     |
|  9  | `test_performance_patch.py`          | Offload `asyncio.to_thread` (PBKDF2 PIN, OCR, Pillow, I/O) & `list_sessions()` thuần chỉ đọc        |
| 10  | `test_phase1_p0_security.py`         | Bảo mật P0, git hygiene (`.env` exclusion), Admin PIN, RBAC, model defaults & bảo vệ seed           |
| 11  | `test_prompt_cache.py`               | Gemini Context Prompt Caching (`prefix_hash` SHA-256, TTL refresh, fallback khi cache hết hạn)      |
| 12  | `test_qdrant_repo.py`                | `QdrantVectorRepository`, `RoutingVectorRepository`, dual-write, fail-open & reset cache khi lỗi    |
| 13  | `test_rag_e2e.py`                    | Kiểm thử E2E cổng `/` & `/admin`, `/health`, `/api/v1/status`, Auth, 4 chế độ RAG & SSE             |
| 14  | `test_rag_pipeline_fixes.py`         | Bản vá `rag_pipeline`: `classify_intent`, XML, HITL/Word passthrough, memory ack & key `AQ.`        |
| 15  | `test_reranker.py`                   | Local Hybrid Reranker thuần Python (Cosine Similarity + Vietnamese legal/keyword boost)             |
| 16  | `test_security_guardrails_router.py` | Chống IDOR, XML `<student_upload>`, Input/Output Guardrails & Deterministic Router `<1ms`           |
| 17  | `test_security_hardening_patch.py`   | Khóa tên phiên chống IDOR, Fail-Closed Auth, CORS, giới hạn `import-json` & allowlist đồng bộ repo  |
| 18  | `test_structured_output.py`          | Schema Structured Output, fail-safe JSON, PII/`AQ.` redaction, tự chuyển Giáo vụ & SSE metadata     |
| 19  | `test_student_auth_hitl.py`          | Student HMAC Token, Rate Limiter dùng chung (`429`), khóa orphan file, chống IDOR bypass & HITL     |
| 20  | `test_telemetry.py`                  | OpenTelemetry JSONL, lọc polling `include_background`, `thinking_tokens`, WinError 32 & `/admin/traces` |

---

## 📡 9. Danh mục API Endpoints

| Nhóm                         |    Phương thức     | Endpoint                                           | Chức năng                                                                               |
| :--------------------------- | :----------------: | :------------------------------------------------- | :-------------------------------------------------------------------------------------- |
| **Cổng Giao diện & Hệ thống** |       `GET`       | `/`                                                | Phục vụ **Cổng Sinh viên** (`frontend/index.html`)                                      |
| **Cổng Giao diện & Hệ thống** |       `GET`       | `/admin`                                           | Phục vụ **Cổng Giáo vụ & Quản trị** (`frontend/admin.html`)                             |
| **Cổng Giao diện & Hệ thống** |       `GET`       | `/api/v1/status`                                   | Trạng thái API Backend JSON (`app_name`, `status`, `docs_url`, `api_v1`)                |
| **Cổng Giao diện & Hệ thống** |       `GET`       | `/health`                                          | Kiểm tra MongoDB, Vector Store (`mongodb`/`qdrant`) và Gemini API Keys sẵn sàng         |
| **Cổng Giao diện & Hệ thống** |       `GET`       | `/docs` · `/redoc`                                 | Tài liệu OpenAPI tương tác (Swagger UI & ReDoc)                                         |
| **Xác thực Giáo vụ**         |       `POST`       | `/api/v1/auth/admin-login`                         | Đăng nhập Giáo vụ bằng `ADMIN_PIN` (rate limit 10/300s), cấp Bearer token & HttpOnly cookie |
| **Xác thực Giáo vụ**         |       `GET`        | `/api/v1/auth/admin-me`                            | Kiểm tra phiên Giáo vụ (hỗ trợ `?optional=1` trả `200 authenticated=false` tránh 401 khi load) |
| **Xác thực Giáo vụ**         |       `POST`       | `/api/v1/auth/admin-logout`                        | Đăng xuất phiên Giáo vụ và xóa cookie                                                         |
| **Xác thực Sinh viên**       |       `POST`       | `/api/v1/auth/student/login`                       | Đăng nhập Sinh viên bằng MSSV + PIN (PBKDF2, rate limit 10/300s), cấp HMAC Token & cookie    |
| **Xác thực Sinh viên**       |       `GET`        | `/api/v1/auth/student/me`                          | Kiểm tra phiên Sinh viên (hỗ trợ `?optional=1` trả `200 authenticated=false` tránh 401 khi load) |
| **Xác thực Sinh viên**       |       `POST`       | `/api/v1/auth/student/logout`                      | Đăng xuất tài khoản Sinh viên và xóa cookie                                                   |
| **Giám sát & HITL (Admin)**  |       `GET`        | `/api/v1/admin/traces`                             | Đọc OpenTelemetry traces cục bộ (mặc định `include_background=false`) & thống kê token/cost   |
| **Giám sát & HITL (Admin)**  |       `GET`        | `/api/v1/admin/approvals`                          | Liệt kê yêu cầu học vụ HITL (`status=pending_approval` / `approved` / `rejected`)       |
| **Giám sát & HITL (Admin)**  |       `POST`       | `/api/v1/admin/approvals/{request_id}/decision`    | Phê duyệt (`approved`) hoặc từ chối (`rejected`) yêu cầu HITL đang chờ xử lý            |
| **Hỏi đáp AI Agent**         |       `POST`       | `/api/v1/chat/stream`                              | Hỏi đáp Multi-Agent + RAG trả về **SSE** (`sources`, `message`, `done`, `error`)        |
| **Hỏi đáp AI Agent**         |       `POST`       | `/api/v1/chat/message` _(alias `POST /api/v1/chat`)_ | Hỏi đáp Non-streaming trả về Structured Output (`ChatResponse`) kèm căn cứ trích dẫn    |
| **Lịch sử Tin nhắn**         |  `GET` / `DELETE`  | `/api/v1/chat/history/{session_id}`                | Truy xuất lịch sử (kiểm tra chính chủ/Admin) hoặc xóa mềm phiên vào Thùng rác           |
| **Quản lý Phiên**            |       `GET`        | `/api/v1/chat/sessions`                            | Danh sách phiên chat theo sinh viên (`status=active` / `trash` / `all`)                 |
| **Quản lý Phiên**            |      `PATCH`       | `/api/v1/chat/sessions/{session_id}`               | Đổi tên hoặc ghim/bỏ ghim phiên chat                                                    |
| **Quản lý Phiên**            |      `DELETE`      | `/api/v1/chat/sessions/{session_id}`               | Xóa mềm phiên chat vào Thùng rác (lưu giữ 30 ngày)                                      |
| **Quản lý Phiên**            |       `POST`       | `/api/v1/chat/sessions/{session_id}/restore`       | Khôi phục phiên chat từ Thùng rác                                                       |
| **Quản lý Phiên**            |      `DELETE`      | `/api/v1/chat/sessions/{session_id}/permanent`     | Xóa vĩnh viễn phiên chat và toàn bộ tin nhắn liên quan                                  |
| **Quản lý Phiên**            |      `DELETE`      | `/api/v1/chat/sessions/all`                        | Xóa mềm toàn bộ phiên đang hoạt động của sinh viên (hoặc toàn cục với Admin)            |
| **Quản lý Phiên**            |      `DELETE`      | `/api/v1/chat/sessions/trash/empty`                | Làm trống Thùng rác (xóa vĩnh viễn toàn bộ phiên đã xóa mềm)                            |
| **Sao lưu & Xuất file**      |       `GET`        | `/api/v1/chat/sessions/{session_id}/export-word`   | Xuất toàn bộ cuộc trò chuyện của phiên thành tệp Word (`.doc`)                          |
| **Sao lưu & Xuất file**      |       `GET`        | `/api/v1/chat/sessions/export-json`                | Xuất phiên và lịch sử hội thoại của sinh viên ra file JSON Backup                       |
| **Sao lưu & Xuất file**      |       `POST`       | `/api/v1/chat/sessions/import-json`                | Nhập/khôi phục dữ liệu JSON Backup (giới hạn **2 MB**, `<= 500` tin nhắn, remap chống IDOR) |
| **Bộ nhớ & Thông báo SV**    |       `GET`        | `/api/v1/chat/memory`                              | Xem hồ sơ bộ nhớ dài hạn (`memory_profile`) được ghi nhớ xuyên phiên của sinh viên           |
| **Bộ nhớ & Thông báo SV**    |      `DELETE`      | `/api/v1/chat/memory`                              | Xóa sạch dữ liệu bộ nhớ dài hạn của chính sinh viên đang đăng nhập                            |
| **Bộ nhớ & Thông báo SV**    |       `GET`        | `/api/v1/chat/notifications`                       | Tổng hợp cảnh báo chủ động (đơn HITL vừa duyệt, ngưỡng GPA, nhắc hạn ĐATN — 0 LLM call)       |
| **Bộ nhớ & Thông báo SV**    |       `POST`       | `/api/v1/chat/notifications/ack`                   | Đánh dấu đã đọc các thông báo kết quả duyệt đơn HITL của sinh viên                            |
| **Thống kê & Cấu hình GPA**  |       `GET`        | `/api/v1/chat/admin-stats`                         | Thống kê văn bản, chunks, phiên chat, tin nhắn và sinh viên theo thời gian thực (Admin) |
| **Thống kê & Cấu hình GPA**  |       `GET`        | `/api/v1/chat/admin-overview-details`              | Chi tiết danh sách sinh viên và phiên tư vấn gần đây cho Admin modal (Admin)            |
| **Thống kê & Cấu hình GPA**  |       `GET`        | `/api/v1/chat/gpa-config`                          | Lấy cấu hình trọng số, thang điểm quy đổi & ngưỡng xét học bổng hiện hành               |
| **Thống kê & Cấu hình GPA**  |       `PUT`        | `/api/v1/chat/gpa-config`                          | Cập nhật cấu hình công thức GPA & học bổng NTU (Admin)                                  |
| **Thống kê & Cấu hình GPA**  |       `POST`       | `/api/v1/chat/gpa-config/reset`                    | Khôi phục cấu hình GPA & học bổng mặc định NTU (Admin)                                  |
| **Quản lý Tài liệu**         |       `POST`       | `/api/v1/documents/upload`                         | Nạp tài liệu (PDF, Ảnh, Text, Word) phân quyền `official` (Admin) / `student` (Token)   |
| **Quản lý Tài liệu**         |       `POST`       | `/api/v1/documents/scan-camera`                    | Quét ảnh trực tiếp từ Live Camera + tiền xử lý Pillow + OCR + lập chỉ mục vector        |
| **Quản lý Tài liệu**         |       `GET`        | `/api/v1/documents/list`                           | Liệt kê danh mục văn bản theo `scope` (`official` hoặc `student`)                       |
| **Quản lý Tài liệu**         |       `GET`        | `/api/v1/documents/student`                        | Liệt kê danh sách tài liệu cá nhân của sinh viên đã xác thực                            |
| **Quản lý Tài liệu**         |       `GET`        | `/api/v1/documents/{doc_id}/detail`                | Xem toàn bộ nội dung văn bản ghép theo thứ tự `chunk_index` (kèm auto-repair)           |
| **Quản lý Tài liệu**         |       `GET`        | `/api/v1/documents/{doc_id}/file`                  | Xem trực tiếp hoặc tải tệp gốc (khóa Fail-Closed theo chủ sở hữu / Admin với file riêng & Word) |
| **Quản lý Tài liệu**         | `PATCH` / `DELETE` | `/api/v1/documents/{doc_id}`                       | Đổi tên hoặc xóa văn bản (bảo vệ 3 văn bản gốc `ntu_*_2026`)                            |
| **Quản lý Tài liệu**         |       `POST`       | `/api/v1/documents/restore-seed`                   | Khôi phục cả 3 văn bản quy chế gốc NTU từ `backend/data_sample/` (Admin)                |
| **Giọng nói**                |       `POST`       | `/api/v1/voice/transcribe`                         | Chuyển giọng nói tiếng Việt thành văn bản (yêu cầu đăng nhập, tối đa **15 MB**, rate limit) |
| **Giọng nói**                |       `GET`        | `/api/v1/voice/config`                             | Lấy tham số giọng đọc tiếng Việt cho Web Speech API                                     |

👉 _Xem lược đồ chi tiết & thử nghiệm trực tiếp các endpoint tại Swagger UI (`/docs`) và ReDoc (`/redoc`) sau khi khởi chạy máy chủ._

---

## 🔌 10. Kết nối MCP Server (`ntu-edubot-mcp`)

NTU EduBot chuẩn hóa 4 công cụ Agent và 1 tài nguyên chỉ đọc qua giao thức **Model Context Protocol (MCP)** tại `backend/app/mcp_server.py` (mẫu Thin Adapter ủy quyền trực tiếp về `handlers.py` với kiểm soát anti-IDOR, không lộ công cụ xóa dữ liệu quản trị):

- **4 MCP Tools**: `tra_quy_che`, `doc_file_sinh_vien`, `xuat_file_word`, `tra_cuu_cau_hinh_gpa`.
- **1 MCP Resource (chỉ đọc)**: `ntu://gpa/config` (cấu hình thang điểm & học bổng NTU chuẩn JSON).

### Chạy thủ công (Stdio hoặc SSE)

```powershell
# Chế độ stdio (mặc định — dùng cho Antigravity IDE / Claude Desktop / Cursor)
$env:PYTHONPATH="backend"; .\.venv\Scripts\python.exe -m app.mcp_server

# Chế độ HTTP SSE cục bộ (chỉ bind loopback 127.0.0.1 cổng 8001 theo mặc định)
$env:PYTHONPATH="backend"; .\.venv\Scripts\python.exe -m app.mcp_server --transport sse --host 127.0.0.1 --port 8001
```

> **Lưu ý bảo mật MCP SSE:** Chế độ `--transport sse` mặc định khóa bind trên loopback (`127.0.0.1`). Các công cụ `doc_file_sinh_vien` và `xuat_file_word` hiện **chưa gắn token xác thực HTTP**, do đó server sẽ chặn bind ra địa chỉ ngoài loopback (như `0.0.0.0`) trừ khi truyền tường minh cờ `--allow-external` kèm cảnh báo bảo mật.

### Mẫu cấu hình `mcp_config.json` cho Client ngoài

```json
{
  "mcpServers": {
    "ntu-edubot-mcp": {
      "command": "E:\\NTU-Edubot\\.venv\\Scripts\\python.exe",
      "args": ["-m", "app.mcp_server"],
      "env": {
        "PYTHONPATH": "backend"
      }
    }
  }
}
```

---

## 📝 11. Giấy phép & Tác quyền (License)

Dự án Đồ án Tốt nghiệp (`DATN.K23`) phục vụ cộng đồng sinh viên và cán bộ giảng viên **Trường Đại học Nguyễn Trãi (NTU)**.  
Mã nguồn tuân thủ kiến trúc phân lớp rõ ràng, bảo mật đa tầng và sẵn sàng tích hợp vào Cổng thông tin đào tạo của Nhà trường.
