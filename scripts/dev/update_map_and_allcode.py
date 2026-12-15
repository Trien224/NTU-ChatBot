"""
NTU EduBot - Codebase Map and Allcode Synchronizer / Generator
Generates:
  - map.txt / map_compact.txt: Project architecture overview, metrics, and folder tree.
  - allcode.txt / allcode_compact.txt: Complete concatenation of source code files with Table of Contents.
"""

import argparse
import datetime
import os
from pathlib import Path
import sys

# Prevent creation of __pycache__ bytecode files
sys.dont_write_bytecode = True

# Root workspace directory
ROOT_DIR = str(Path(__file__).resolve().parents[2])

IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".idea",
    ".vscode",
}

IGNORED_FILES = {
    ".env",
    "map.txt",
    "map_compact.txt",
    "allcode.txt",
    "allcode_compact.txt",
    "codeall.txt",
    "exported_files.txt",
    "Thumbs.db",
    ".DS_Store",
}

COMPACT_EXCLUDED_DIR_PREFIXES = (
    "backend/tests",
    "backend/data_sample",
    "docs/diagrams",
)


def is_sensitive_env_file(filename: str) -> bool:
    """Return True if filename is an environment secret file (preserving .env.example)."""
    lower = filename.lower()
    if lower == ".env":
        return True
    return lower.startswith(".env.") and lower != ".env.example"

ALLOWED_EXTENSIONS = {
    ".py",
    ".html",
    ".css",
    ".js",
    ".json",
    ".md",
    ".txt",
    ".puml",
    ".bat",
    ".ini",
    ".example",
    ".svg",
    ".yml",
    ".yaml",
    ".gitignore",
}

ALLOWED_EXACT_FILENAMES = {
    ".gitignore",
    ".gitkeep",
}


def is_allowed_source_file(filename: str) -> bool:
    """Return True only for allowlisted source, config, and documentation files."""
    if filename in ALLOWED_EXACT_FILENAMES:
        return True
    suffix = Path(filename).suffix.lower()
    return bool(suffix and suffix in ALLOWED_EXTENSIONS)


def collect_project_files(compact: bool = False):
    file_list = []
    for root, dirs, files in os.walk(ROOT_DIR):
        # Prune ignored directories in-place
        dirs[:] = [
            d
            for d in dirs
            if d not in IGNORED_DIRS
            and not d.startswith(".")
            and d != "__pycache__"
        ]

        rel_dir = os.path.relpath(root, ROOT_DIR).replace(os.sep, "/")
        if rel_dir == ".":
            rel_dir = ""

        # Compact mode skips tests, sample docs, and PlantUML diagrams
        if compact and any(
            rel_dir == prefix or rel_dir.startswith(f"{prefix}/")
            for prefix in COMPACT_EXCLUDED_DIR_PREFIXES
        ):
            dirs[:] = []
            continue

        # Filter out backend/data_temp uploads except .gitkeep
        if rel_dir == "backend/data_temp" or rel_dir.startswith("backend/data_temp/"):
            if not compact:
                for f in files:
                    if f == ".gitkeep":
                        file_list.append("backend/data_temp/.gitkeep")
            continue

        # Filter out data_storage uploads except .gitkeep
        if rel_dir == "data_storage" or rel_dir.startswith("data_storage/"):
            if not compact:
                for f in files:
                    if f == ".gitkeep":
                        file_list.append("data_storage/.gitkeep")
            continue

        # Filter out local runtime logs and OpenTelemetry JSONL trace files
        if rel_dir == "backend/logs" or rel_dir.startswith("backend/logs/"):
            continue

        for f in sorted(files):
            if f in IGNORED_FILES or is_sensitive_env_file(f) or not is_allowed_source_file(f):
                continue
            if compact and f == ".gitkeep":
                continue
            rel_path = (f"{rel_dir}/{f}" if rel_dir else f).replace(os.sep, "/")
            file_list.append(rel_path)

    file_list.sort()
    return file_list


def build_ascii_tree(file_list, root_dir):
    tree = {}
    for path in sorted(file_list):
        parts = path.split("/")
        curr = tree
        for part in parts:
            curr = curr.setdefault(part, {})

    lines = ["NTU-Edubot/"]

    def render(node, prefix=""):
        keys = sorted(node.keys(), key=lambda x: (len(node[x]) == 0, x))
        for i, k in enumerate(keys):
            is_last = i == len(keys) - 1
            connector = "└── " if is_last else "├── "
            sub_prefix = "    " if is_last else "│   "
            if node[k]:
                lines.append(f"{prefix}{connector}{k}/")
                render(node[k], prefix + sub_prefix)
            else:
                lines.append(f"{prefix}{connector}{k}")

    render(tree)
    return lines


def generate_map_and_allcode(compact: bool = False):
    # Clean up any lingering __pycache__ or .pytest_cache in workspace
    for root, dirs, _ in os.walk(ROOT_DIR):
        if ".venv" in root or "venv" in root:
            continue
        for d in list(dirs):
            if d in ("__pycache__", ".pytest_cache"):
                try:
                    import shutil
                    shutil.rmtree(os.path.join(root, d), ignore_errors=True)
                except Exception:
                    pass

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    file_list = collect_project_files(compact=compact)
    mode_label = (
        "COMPACT (excludes backend/tests, backend/data_sample, docs/diagrams, .gitkeep)"
        if compact
        else "FULL"
    )
    map_filename = "map_compact.txt" if compact else "map.txt"
    allcode_filename = "allcode_compact.txt" if compact else "allcode.txt"

    file_stats = []
    total_lines = 0
    total_size = 0

    for fpath in file_list:
        full_path = os.path.join(ROOT_DIR, fpath)
        sz = os.path.getsize(full_path)
        try:
            with open(full_path, "r", encoding="utf-8", errors="replace") as fp:
                content = fp.read()
                lines = len(content.splitlines())
        except Exception:
            content = ""
            lines = 0
        total_lines += lines
        total_size += sz
        file_stats.append((fpath, lines, sz, content))

    # =========================================================================
    # 1. BUILD map.txt
    # =========================================================================
    tree_lines = build_ascii_tree(file_list, ROOT_DIR)

    map_lines = [
        "=" * 80,
        "  NTU EDUBOT - PROJECT DIRECTORY MAP & ARCHITECTURE OVERVIEW",
        "=" * 80,
        f"Generated: {now_str}",
        f"Mode: {mode_label}",
        f"Root Directory: {ROOT_DIR}",
        f"Total Source Files: {len(file_list)}",
        f"Total Codebase Lines: {total_lines:,} lines",
        f"Total Codebase Size: {total_size:,} bytes (~{total_size/1024:.1f} KB)",
        "-" * 80,
        "",
        "PROJECT FOLDER TREE:",
        "-" * 80,
        *tree_lines,
        "",
        "-" * 80,
        "CORE MODULES & ARCHITECTURE SPECIFICATION:",
        "-" * 80,
        "",
        "1. ROOT SCRIPTS & CONFIGURATION:",
        "   - run_edubot.bat: Windows 1-Click launcher (auto activates .venv, checks MongoDB seed, auto-starts local Qdrant if VECTOR_BACKEND=qdrant, starts Uvicorn & opens Student Portal http://localhost:8000/).",
        "   - docker-compose.yml: Optional Qdrant container service definition for advanced demo deployment.",
        "   - README.md: Full-stack system architecture, environment modes (Local Zero-Docker vs Qdrant+Langfuse Demo), API catalog, pytest guide & MCP instructions.",
        "   - .gitignore: Git ignore rules protecting .env, venv, logs, uploaded storage, and generated dump files.",
        "   - allcode.txt / allcode_compact.txt: Repository source code concatenation with Table of Contents (git-ignored).",
        "   - map.txt / map_compact.txt: Project architecture specification, directory tree, and metrics overview (git-ignored).",
        "   - docs/diagrams/: 13 PlantUML (.puml) UML diagrams (Use Case, Activity, Sequence, Class) & README.md.",
        "",
        "2. STORAGE & RUNTIME LOGS:",
        "   - data_storage/: Persistent storage directory for uploaded PDF, DOCX, image, audio, and exported reports (plus hidden .export_meta/ ownership sidecars for fail-closed downloads).",
        "   - backend/data_temp/: Ephemeral file buffer for uploaded files during chunking and OCR extraction.",
        "   - backend/logs/: Runtime rotating structured JSON logs (ntu_edubot.log) and local OpenTelemetry JSONL traces (otel_traces.jsonl).",
        "",
        "3. BACKEND APPLICATION (backend/):",
        "   - app/main.py: FastAPI entrypoint serving Student (/) & Admin (/admin) portals, StaticFiles, explicit-origin CORS, RequestContextLoggingMiddleware, /api/v1/status & /health.",
        "   - app/mcp_server.py: Official FastMCP Thin Adapter server (`stdio` default or loopback-guarded `--transport sse` on 127.0.0.1 with explicit `--allow-external` warning) exposing 4 anti-IDOR tools & resource ntu://gpa/config.",
        "   - app/core/:",
        "     * config.py: Pydantic BaseSettings (MongoDB, optional Qdrant fail-open, Gemini models & Prompt Cache, STUDENT_TOKEN_SECRET, CORS_ALLOWED_ORIGINS, OTEL/Langfuse, ML Guardrails).",
        "     * key_manager.py: Round-robin Gemini API key rotation manager ('AIza'/'AQ.') with whitespace/quote normalization, health & cooldown tracking.",
        "     * logging.py: Structured UTF-8 JSONL rotating logger resilient to Windows WinError 32 file-lock contention, with X-Request-ID ContextVar & AIza/AQ/Bearer secret redaction.",
        "     * telemetry.py: OpenTelemetry tracing with LocalJsonlSpanProcessor (WinError 32 safe rotation, noise filtering, thinking_tokens summary accuracy) and fail-open OTLP/Langfuse export.",
        "     * security.py: Explicit-origin CORS, shared SlidingWindowRateLimiter, shared HMAC token helpers (_sign_hmac_token/_verify_hmac_token), PBKDF2 PIN hashing, fail-closed resolve_student_or_admin() & anti-IDOR guards.",
        "   - app/api/:",
        "     * router.py: Master API router aggregator (/api/v1).",
        "     * v1/auth.py: Admin & Student PIN login/me/logout endpoints (reusing shared SlidingWindowRateLimiter from app.core.security, HMAC Bearer/cookies & optional boot mode).",
        "     * v1/admin.py: Admin observability & HITL endpoints (/admin/traces offloaded via asyncio.to_thread, /admin/approvals & /decision).",
        "     * v1/chat.py, chat_sessions.py, chat_student.py: Chat SSE streaming (/chat/stream), non-streaming Structured Output (/chat/message), session lifecycle/trash, Word/JSON backup, student memory & proactive alerts.",
        "     * v1/document.py: HTTP/RBAC controller for document upload, camera scan OCR, fail-closed file download, rename/delete & /restore-seed (delegates to vector_repo & ingestion_service).",
        "     * v1/voice.py: Speech-to-Text transcription and Web Speech API voice configuration.",
        "   - app/models/:",
        "     * chat_model.py: Pydantic schemas for ChatRequest, AgentStructuredResponse, Auth requests, HitlDecisionRequest, SessionMetadata, AdminStats & GpaConfigModel.",
        "     * doc_model.py: Pydantic schemas for DocumentMetadata (scope, category, student_id, chunk_index) & UploadResponse.",
        "   - app/db/:",
        "     * mongodb.py: Motor AsyncIOMotorClient manager for database connection pool (exact 6 collections) and health checks.",
        "     * repositories/admin_repo.py: System configurations (GPA & proactive thresholds), admin overview analytics, and HITL approval request lifecycle.",
        "     * repositories/chat_repo.py: Sessions, chat_histories, students (PBKDF2 PIN + memory_profile + anti-IDOR), plus backward-compatible delegates to admin_repo.",
        "     * repositories/vector_repo.py: RoutingVectorRepository encapsulating MongoDB aggregation/CRUD document queries and optional Qdrant dual-write with fail-open fallback.",
        "     * repositories/qdrant_repo.py: Optional QdrantVectorRepository supporting tenant/category filters, retry backoff, and collection-cache invalidation on error.",
        "   - app/services/:",
        "     * ingestion_service.py: DocumentIngestionService handling multimodal text/XLSX/OCR/audio extraction (asyncio.to_thread), chunking, auto-repair & seed restoration.",
        "     * agent/orchestrator.py: 4-node Multi-Agent state machine (input_guardrail -> route_and_select_model -> dispatch_sub_agent -> output_sanitize).",
        "     * agent/sub_agents.py: 3 least-privilege sub-agents (chitchat_agent, regulation_agent, student_audit_agent) bound to scoped tools and model tiers.",
        "     * agent/router.py: Deterministic sub-millisecond query router & complexity classifier (including HITL/Word passthrough & fast/strong Gemini model selection).",
        "     * agent/memory.py: Student long-term academic profile extraction, merge, and prompt context injection.",
        "     * agent/security/guardrails.py: 3-tier Direct/Indirect Prompt Injection defense, XML Context Isolation, Output PII/AIza/AQ secret redaction & Structured Output escalation.",
        "     * agent/security/injection_classifier.py & guardrail_corpus.json: Pure-Python ML classifier scoring prompt-injection patterns ahead of optional Tier-3 LLM Judge.",
        "     * agent/prompt_cache.py: Gemini explicit Context Caching manager (SHA-256 prefix_hash, TTL refresh).",
        "     * agent/tools/: Gemini FunctionDeclaration registry, server-injected ToolContext, and 5 anti-IDOR tools (tra_quy_che, doc_file_sinh_vien, xuat_file_word, tra_cuu_cau_hinh_gpa, gui_yeu_cau_giao_vu HITL).",
        "     * rag/embedding.py: Google gemini-embedding-001 (768D) wrapper with dimension validation and batch embedding.",
        "     * rag/reranker.py: Pure-Python Local Hybrid Reranker (Cosine Similarity + Vietnamese legal/keyword boost).",
        "     * rag/rag_pipeline.py: RAG controller with Cross-Check 3 Pillars, auto-repair, memory acknowledgments, HITL/Word passthrough & LLM orchestration.",
        "     * llm/llm.py: Gemini 3.8 Flash / 3.5 Flash-Lite completion, Function Calling loop, SSE streaming, token accounting & Smart Offline Fallback.",
        "     * ocr_service.py: Multimodal OCR extraction (PyPDF/python-docx/RapidOCR/Gemini Vision OCR) for images, PDFs, Office docs & camera captures.",
        "     * voice_service.py: Voice transcription and Vietnamese TTS configuration.",
        "   - app/utils/:",
        "     * file_handler.py: Safe file storage, validation for multimodal extensions, and temporary file cleanup.",
        "     * text_splitter.py: Vietnamese legal/academic document chunker by Article/Clause (Điều/Khoản) and Markdown section paths.",
        "   - backend/data_sample/ & isolated 20-file test suite (ntu_edubot_test_db):",
        "     * data_sample/quy_che_dao_tao_ntu.txt: Quy chế Đào tạo đại học chính quy Trường Đại học Nguyễn Trãi.",
        "     * data_sample/quy_dinh_datn_hoc_thuat_ntu.txt: Quy định Đồ án tốt nghiệp và liêm chính học thuật NTU (datn).",
        "     * data_sample/quy_dinh_dlib_ntu.txt: Quy định khai thác Thư viện số & học liệu điện tử NTU (dlib).",
        "     * data_sample/tong_quan_dai_hoc_nguyen_trai_ntu.md: Tài liệu giới thiệu tổng quan Đại học Nguyễn Trãi.",
        "     * conftest.py: Pytest fixtures isolating tests onto ntu_edubot_test_db and temporary storage/OTEL dirs.",
        "     * tests/test_agent_eval.py: 18 E2E Agent Eval scenarios (TC01-TC18).",
        "     * tests/test_agent_tools.py: 5 Agent tools (incl. HITL), Pydantic schemas & Function Calling loop.",
        "     * tests/test_logging.py: Structured UTF-8 JSON log formatting, X-Request-ID, rotation & secret redaction.",
        "     * tests/test_mcp_server.py: FastMCP tools, anti-IDOR checks, ntu://gpa/config resource & SSE loopback guard.",
        "     * tests/test_memory_and_proactivity.py: Student long-term memory extraction & proactive DATN/HITL alerts.",
        "     * tests/test_ml_guardrails.py: 3-tier Guardrails (Regex -> Pure-Python ML classifier -> optional LLM Judge).",
        "     * tests/test_modular_split.py: Regression checks for backend/frontend modularization, repo encapsulation & classic defer order.",
        "     * tests/test_multi_model_orchestrator.py: Multi-model orchestrator & least-privilege sub-agents.",
        "     * tests/test_performance_patch.py: Asyncio thread offload, PBKDF2 non-blocking auth & cleanup checks.",
        "     * tests/test_phase1_p0_security.py: Git hygiene, .env exclusion, Admin PIN, RBAC & protected seeds.",
        "     * tests/test_prompt_cache.py: Gemini Context Prompt Caching SHA-256 prefix & TTL refresh.",
        "     * tests/test_qdrant_repo.py: QdrantVectorRepository, dual-write RoutingVectorRepository & fail-open tests.",
        "     * tests/test_rag_e2e.py: Full E2E tests for Student (/) & Admin (/admin) portals, Auth, 4 RAG modes & SSE.",
        "     * tests/test_rag_pipeline_fixes.py: Regression tests for classify_intent, XML boundaries, HITL/Word passthrough & AQ. key support.",
        "     * tests/test_reranker.py: Pure-Python Local Hybrid Reranker tests.",
        "     * tests/test_security_guardrails_router.py: Anti-IDOR, Prompt Injection defense, PII redaction & <1ms Router.",
        "     * tests/test_security_hardening_patch.py: Safe error masking, import-json bounds & security hardening.",
        "     * tests/test_structured_output.py: Structured Output JSON parsing, escalation flags & SSE done metadata.",
        "     * tests/test_student_auth_hitl.py: Student HMAC tokens, PBKDF2 PINs, anti-IDOR bypass fixes, CORS/rate-limit/orphan-file hardening & HITL.",
        "     * tests/test_telemetry.py: OpenTelemetry LocalJsonlSpanProcessor, noise filtering, thinking_tokens summary, WinError 32 & /admin/traces.",
        "",
        "4. FRONTEND APPLICATION (frontend/):",
        "   - index.html: Student Portal (GET /) loading classic defer scripts in order before main.js.",
        "   - admin.html: Admin Portal (GET /admin) loading classic defer admin modules in order before admin.js.",
        "   - css/: Modular stylesheet cascade imported via style.css (tokens.css, layout.css, chat.css, admin.css).",
        "   - js/api.js: REST and SSE streaming client with auth header/cookie handling and structured error parsing.",
        "   - js/motion.js: GSAP micro-interaction layer (sliding tab pills, animated KPI counters & staggered card transitions).",
        "   - js/chat/: Modular Student Portal scripts (state.js, sessions.js, memory_alerts.js, attachments.js) under window.NTUChat.",
        "   - js/main.js: Student Portal boot, streaming message rendering & event binding.",
        "   - js/admin/: Modular Admin Portal scripts (state.js, docs_manager.js, gpa_editor.js, traces_viewer.js, hitl_queue.js) under window.NTUAdmin.",
        "   - js/admin.js: Academic Office boot, authentication gate, and tab switching.",
        "",
        "5. SCRIPTS & SYNCHRONIZATION (scripts/):",
        "   - scripts/db/setup_local_mongo.py: Local MongoDB 6-collection, index, and default ntu_gpa_config initialization script.",
        "   - scripts/db/seed_ntu_data.py: Async seeder ingesting NTU official regulations and overview documents into MongoDB/Vector Store.",
        "   - scripts/db/sync_mongo_to_qdrant.py: One-click script synchronizing document_chunks and student_chunks embeddings from MongoDB into Qdrant for demo mode.",
        "   - scripts/dev/update_map_and_allcode.py: Codebase Map and Allcode Synchronizer script (supports full default & --compact mode).",
        "",
        "=" * 80,
        "END OF MAP",
        "=" * 80,
    ]

    map_path = os.path.join(ROOT_DIR, map_filename)
    with open(map_path, "w", encoding="utf-8") as f:
        f.write("\n".join(map_lines) + "\n")
    print(f"[OK] Successfully wrote {map_path} ({len(file_list)} files, {total_lines:,} lines, {total_size:,} bytes)")

    # =========================================================================
    # 2. BUILD allcode.txt / allcode_compact.txt
    # =========================================================================
    toc_lines = []
    for i, (fpath, lcnt, bsize, _) in enumerate(file_stats, 1):
        toc_lines.append(f"{i:>4d}. {fpath:56s} ({lcnt:>5d} lines, {bsize:>8,d} bytes)")

    code_sections = [
        "=" * 80,
        "  NTU EDUBOT - FULL CODEBASE REPOSITORY CONCATENATION",
        "=" * 80,
        f"Generated: {now_str}",
        f"Mode: {mode_label}",
        f"Root Directory: {ROOT_DIR}",
        f"Total Files Included: {len(file_list)}",
        f"Total Lines: {total_lines:,}",
        f"Total Size: {total_size:,} bytes",
        "-" * 80,
        "TABLE OF CONTENTS:",
        "-" * 80,
        "\n".join(toc_lines),
        "-" * 80,
        "",
    ]

    for i, (fpath, lcnt, bsize, content) in enumerate(file_stats, 1):
        code_sections.append("=" * 80)
        code_sections.append(f"FILE {i}/{len(file_list)}: {fpath}")
        code_sections.append(f"PATH: {fpath}")
        code_sections.append(f"LINES: {lcnt} | SIZE: {bsize:,} bytes")
        code_sections.append("=" * 80)
        code_sections.append(content)
        if not content.endswith("\n"):
            code_sections.append("")
        code_sections.append("")

    code_sections.append("=" * 80)
    code_sections.append("END OF CODEBASE CONCATENATION")
    code_sections.append("=" * 80)

    full_code_text = "\n".join(code_sections) + "\n"

    # Write allcode.txt or allcode_compact.txt
    allcode_path = os.path.join(ROOT_DIR, allcode_filename)
    with open(allcode_path, "w", encoding="utf-8") as f:
        f.write(full_code_text)
    print(f"[OK] Successfully wrote {allcode_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Generate NTU-EduBot map and allcode export files."
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Exclude backend/tests, backend/data_sample, docs/diagrams, and .gitkeep into map_compact.txt & allcode_compact.txt.",
    )
    args = parser.parse_args()
    generate_map_and_allcode(compact=args.compact)
