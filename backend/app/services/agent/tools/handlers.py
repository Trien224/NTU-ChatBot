"""Async handlers for NTU-EduBot Gemini function-calling tools."""
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional
import uuid

from docx import Document
from docx.shared import Pt

from app.core.config import settings
from app.core.logging import get_logger, log_latency
from app.core.security import sanitize_content_disposition_filename
from app.db.repositories.chat_repo import chat_repo
from app.db.repositories.vector_repo import vector_repo
from app.services.rag.embedding import embedding_service
from app.services.rag.reranker import rerank_chunks
from app.services.agent.tools.context import ToolContext

__all__ = [
    "ensure_admin_tool_access",
    "tra_quy_che",
    "doc_file_sinh_vien",
    "xuat_file_word",
    "tra_cuu_cau_hinh_gpa",
    "gui_yeu_cau_giao_vu",
]

logger = get_logger(__name__)


def ensure_admin_tool_access(ctx: ToolContext, action: str) -> Optional[Dict[str, Any]]:
    """Enforce admin privileges for restricted tool actions and log authorization checks."""
    if isinstance(ctx, ToolContext) and ctx.is_admin:
        return None
    logger.warning(
        "Admin tool access denied for action '%s'",
        action,
        extra={
            "stage": "authz",
            "event": "authz_admin_required",
            "status": "error",
            "meta": {"action": action, "is_admin": False},
        },
    )
    return {
        "ok": False,
        "data": None,
        "error": "Thao tác này yêu cầu quyền Giáo vụ (Admin)",
    }

_CATEGORY_MAP: Dict[str, Optional[List[str]]] = {
    "all": None,
    "rules": ["rules", "general"],
    "datn": ["datn"],
    "dlib": ["dlib"],
    "general": ["general"],
}

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
_BULLET_RE = re.compile(r"^[-*]\s+(.+)$")
_TABLE_SEP_RE = re.compile(r"^:?-{2,}:?$")
_BOLD_SPLIT_RE = re.compile(r"(\*\*.*?\*\*)")


def _is_table_line(stripped_line: str) -> bool:
    """Return True if a stripped Markdown line belongs to a pipe table."""
    return stripped_line.startswith("|") and stripped_line.count("|") >= 2


def _parse_pipe_row(stripped_line: str) -> List[str]:
    """Extract trimmed cell values from a single Markdown pipe-table row."""
    inner = stripped_line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|"):
        inner = inner[:-1]
    return [cell.strip() for cell in inner.split("|")]


def _is_separator_row(cells: List[str]) -> bool:
    """Return True if all cells in a parsed pipe-table row are Markdown separators."""
    if not cells:
        return False
    return all(bool(cell) and bool(_TABLE_SEP_RE.fullmatch(cell)) for cell in cells)


def _add_formatted_runs(paragraph: Any, text: str, *, force_bold: bool = False) -> None:
    """Append text runs to a docx paragraph while converting **bold** markers cleanly."""
    for segment in _BOLD_SPLIT_RE.split(text):
        if not segment:
            continue
        if segment.startswith("**") and segment.endswith("**") and len(segment) > 4:
            run = paragraph.add_run(segment[2:-2])
            run.bold = True
        else:
            run = paragraph.add_run(segment)
            if force_bold:
                run.bold = True


def _build_docx_from_markdown(title: str, content_markdown: str) -> Document:
    """Build a formatted python-docx Document from a title and Markdown body."""
    doc = Document()
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Times New Roman"
    normal_style.font.size = Pt(12)

    doc.add_heading(title, level=0)

    lines = content_markdown.splitlines()
    idx = 0
    total_lines = len(lines)

    while idx < total_lines:
        stripped = lines[idx].strip()
        if not stripped:
            idx += 1
            continue

        if _is_table_line(stripped):
            data_rows: List[List[str]] = []
            while idx < total_lines and _is_table_line(lines[idx].strip()):
                cells = _parse_pipe_row(lines[idx].strip())
                if not _is_separator_row(cells) and any(cells):
                    data_rows.append(cells)
                idx += 1

            if data_rows:
                num_cols = max(len(row) for row in data_rows)
                if num_cols > 0:
                    try:
                        table = doc.add_table(rows=len(data_rows), cols=num_cols, style="Table Grid")
                    except KeyError:
                        table = doc.add_table(rows=len(data_rows), cols=num_cols)

                    for row_idx, row_cells in enumerate(data_rows):
                        is_header = row_idx == 0
                        for col_idx in range(num_cols):
                            cell_text = row_cells[col_idx] if col_idx < len(row_cells) else ""
                            cell_para = table.cell(row_idx, col_idx).paragraphs[0]
                            _add_formatted_runs(cell_para, cell_text, force_bold=is_header)
            continue

        heading_match = _HEADING_RE.match(stripped)
        if heading_match:
            level = min(len(heading_match.group(1)), 4)
            heading_text = heading_match.group(2).replace("**", "").strip()
            if heading_text:
                doc.add_heading(heading_text, level=level)
            idx += 1
            continue

        bullet_match = _BULLET_RE.match(stripped)
        if bullet_match:
            bullet_text = bullet_match.group(1).strip()
            try:
                paragraph = doc.add_paragraph(style="List Bullet")
            except KeyError:
                paragraph = doc.add_paragraph()
                paragraph.add_run("• ")
            _add_formatted_runs(paragraph, bullet_text)
            idx += 1
            continue

        paragraph = doc.add_paragraph()
        _add_formatted_runs(paragraph, stripped)
        idx += 1

    return doc


async def tra_quy_che(
    query: str,
    category: str = "all",
    *,
    ctx: ToolContext,
) -> Dict[str, Any]:
    """Search official NTU university regulations, DATN rules, and DLib guides."""
    _ = ctx
    try:
        async with log_latency(
            stage="tool_call",
            event="tool_tra_quy_che",
            meta={"tool": "tra_quy_che", "ok": False},
            logger=logger,
        ) as log_meta:
            clean_query = query.strip() if isinstance(query, str) else ""
            if not clean_query:
                log_meta["ok"] = False
                return {
                    "ok": False,
                    "data": None,
                    "error": "Từ khóa tra cứu quy chế không được để trống",
                }

            norm_category = "all" if category is None else str(category).strip().lower()
            if norm_category not in _CATEGORY_MAP:
                log_meta["ok"] = False
                return {
                    "ok": False,
                    "data": None,
                    "error": f"Danh mục không hợp lệ: {category}",
                }

            target_categories = _CATEGORY_MAP[norm_category]
            q_vec = await embedding_service.get_embedding(clean_query)
            candidates = await vector_repo.search_similar_chunks(
                query_vector=q_vec,
                top_k=10,
                query_text=clean_query,
                student_id=None,
                scope="official",
                categories=target_categories,
            )
            reranked = await rerank_chunks(
                query=clean_query,
                chunks=candidates,
                top_n=5,
            )

            items: List[Dict[str, Any]] = []
            for chunk in reranked:
                meta = chunk.get("metadata") or {}
                items.append(
                    {
                        "chunk_id": str(chunk.get("chunk_id") or ""),
                        "title": str(meta.get("title") or meta.get("filename") or ""),
                        "article": str(meta.get("article") or ""),
                        "clause": str(meta.get("clause") or ""),
                        "category": str(meta.get("category") or ""),
                        "filename": str(meta.get("filename") or ""),
                        "score": round(float(chunk.get("score") or 0.0), 4),
                        "content": str(chunk.get("text") or chunk.get("content") or "").strip(),
                    }
                )

            log_meta["category"] = norm_category
            log_meta["results_count"] = len(items)
            log_meta["ok"] = True
            return {
                "ok": True,
                "data": {
                    "query": clean_query,
                    "category": norm_category,
                    "total": len(items),
                    "results": items,
                },
                "error": None,
            }
    except Exception as exc:
        return {"ok": False, "data": None, "error": str(exc)}


async def doc_file_sinh_vien(
    query: str,
    doc_id: Optional[str] = None,
    *,
    ctx: ToolContext,
) -> Dict[str, Any]:
    """Read and search personal uploaded documents strictly isolated to ctx.student_id."""
    try:
        async with log_latency(
            stage="tool_call",
            event="tool_doc_file_sinh_vien",
            meta={"tool": "doc_file_sinh_vien", "ok": False},
            logger=logger,
        ) as log_meta:
            clean_sid = (ctx.student_id or "").strip()
            if not clean_sid and not ctx.is_admin:
                log_meta["ok"] = False
                return {
                    "ok": False,
                    "data": None,
                    "error": "Thiếu thông tin sinh viên",
                }

            clean_query = query.strip() if isinstance(query, str) else ""
            if not clean_query:
                log_meta["ok"] = False
                return {
                    "ok": False,
                    "data": None,
                    "error": "Nội dung truy vấn tài liệu không được để trống",
                }

            clean_doc_id = (
                doc_id.strip() if isinstance(doc_id, str) and doc_id.strip() else None
            )

            target_sid = clean_sid
            if clean_doc_id:
                doc_owner = await vector_repo.student_collection.find_one(
                    {"metadata.doc_id": clean_doc_id},
                    {"_id": 0, "metadata.student_id": 1},
                )
                owner_sid = (
                    str((doc_owner.get("metadata") or {}).get("student_id") or "").strip()
                    if doc_owner
                    else ""
                )
                if owner_sid and owner_sid != clean_sid:
                    if not ctx.is_admin:
                        logger.warning(
                            "Cross-tenant student document access denied for doc_id=%s",
                            clean_doc_id,
                            extra={
                                "stage": "authz",
                                "event": "authz_idor_denied",
                                "status": "error",
                                "meta": {
                                    "tool": "doc_file_sinh_vien",
                                    "doc_id": clean_doc_id,
                                    "reason": "cross_tenant_doc_access",
                                    "is_admin": False,
                                },
                            },
                        )
                        log_meta["ok"] = False
                        return {
                            "ok": False,
                            "data": None,
                            "error": "Bạn không có quyền truy cập tài liệu của sinh viên khác",
                        }
                    logger.info(
                        "Admin cross-document access granted for doc_id=%s",
                        clean_doc_id,
                        extra={
                            "stage": "authz",
                            "event": "authz_admin_access",
                            "status": "ok",
                            "meta": {
                                "tool": "doc_file_sinh_vien",
                                "doc_id": clean_doc_id,
                                "is_admin": True,
                            },
                        },
                    )
                    target_sid = owner_sid

                raw_chunks = await vector_repo.get_student_uploaded_context(
                    student_id=target_sid,
                    active_doc_ids=[clean_doc_id],
                    limit_chunks=12,
                )
            else:
                if not target_sid:
                    log_meta["ok"] = False
                    return {
                        "ok": False,
                        "data": None,
                        "error": "Thiếu thông tin sinh viên",
                    }
                q_vec = await embedding_service.get_embedding(clean_query)
                raw_chunks = await vector_repo.search_similar_chunks(
                    query_vector=q_vec,
                    top_k=8,
                    query_text=clean_query,
                    student_id=target_sid,
                    scope="student",
                )
                if not raw_chunks:
                    raw_chunks = await vector_repo.get_student_uploaded_context(
                        student_id=target_sid,
                        active_doc_ids=None,
                        limit_chunks=12,
                    )

            # Defense-in-depth multi-tenant isolation against cross-student leakage.
            isolated_chunks = [
                chunk
                for chunk in (raw_chunks or [])
                if str((chunk.get("metadata") or {}).get("student_id") or "").strip()
                == target_sid
            ]

            items: List[Dict[str, Any]] = []
            for chunk in isolated_chunks:
                meta = chunk.get("metadata") or {}
                raw_idx = meta.get("chunk_index")
                if isinstance(raw_idx, int) and not isinstance(raw_idx, bool):
                    chunk_index: Optional[int] = raw_idx
                elif isinstance(raw_idx, str) and raw_idx.strip().isdigit():
                    chunk_index = int(raw_idx.strip())
                else:
                    chunk_index = None

                raw_section = meta.get("section_path")
                section_path = (
                    str(raw_section).strip()
                    if raw_section is not None and str(raw_section).strip()
                    else None
                )

                items.append(
                    {
                        "chunk_id": str(chunk.get("chunk_id") or ""),
                        "doc_id": str(meta.get("doc_id") or ""),
                        "title": str(meta.get("title") or meta.get("filename") or ""),
                        "filename": str(meta.get("filename") or ""),
                        "section_path": section_path,
                        "chunk_index": chunk_index,
                        "content": str(
                            chunk.get("text") or chunk.get("content") or ""
                        ).strip(),
                    }
                )

            log_meta["has_doc_id"] = bool(clean_doc_id)
            log_meta["chunks_count"] = len(items)
            log_meta["ok"] = True
            return {
                "ok": True,
                "data": {
                    "doc_id": clean_doc_id,
                    "total": len(items),
                    "chunks": items,
                },
                "error": None,
            }
    except Exception as exc:
        return {"ok": False, "data": None, "error": str(exc)}


def _write_export_owner_metadata(
    storage_dir: Path,
    file_stem: str,
    filename: str,
    student_id: Optional[str],
    is_admin: bool,
) -> None:
    """Persist export ownership sidecar in hidden .export_meta/ so /file can enforce anti-IDOR."""
    meta_dir = storage_dir / ".export_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    meta_path = meta_dir / f"{file_stem}.json"
    payload = {
        "doc_id": file_stem,
        "filename": filename,
        "student_id": student_id,
        "is_admin": bool(is_admin),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    meta_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


async def xuat_file_word(
    title: str,
    content_markdown: str,
    *,
    ctx: ToolContext,
) -> Dict[str, Any]:
    """Generate a formatted .docx report from Markdown and persist it in DATA_STORAGE_DIR."""
    owner_sid = (
        ctx.student_id.strip()
        if isinstance(ctx, ToolContext)
        and isinstance(ctx.student_id, str)
        and ctx.student_id.strip()
        else None
    )
    is_admin_ctx = bool(isinstance(ctx, ToolContext) and ctx.is_admin)
    try:
        async with log_latency(
            stage="tool_call",
            event="tool_xuat_file_word",
            meta={"tool": "xuat_file_word", "ok": False},
            logger=logger,
        ) as log_meta:
            clean_title = title.strip() if isinstance(title, str) else ""
            if not clean_title:
                log_meta["ok"] = False
                return {
                    "ok": False,
                    "data": None,
                    "error": "Tiêu đề tài liệu Word không được để trống",
                }

            clean_md = (
                content_markdown.strip() if isinstance(content_markdown, str) else ""
            )
            if not clean_md:
                log_meta["ok"] = False
                return {
                    "ok": False,
                    "data": None,
                    "error": "Nội dung tài liệu Word không được để trống",
                }

            storage_dir = Path(settings.DATA_STORAGE_DIR)
            storage_dir.mkdir(parents=True, exist_ok=True)

            safe_slug = sanitize_content_disposition_filename(
                clean_title,
                fallback="tai_lieu_ntu",
            )[:40]
            short_id = uuid.uuid4().hex[:8]
            file_stem = f"export_{safe_slug}_{short_id}"
            filename = f"{file_stem}.docx"
            output_path = storage_dir / filename

            doc = _build_docx_from_markdown(clean_title, clean_md)
            await asyncio.to_thread(doc.save, str(output_path))
            await asyncio.to_thread(
                _write_export_owner_metadata,
                storage_dir,
                file_stem,
                filename,
                owner_sid,
                is_admin_ctx,
            )
            size_bytes = output_path.stat().st_size

            log_meta["file_ext"] = ".docx"
            log_meta["size_bytes"] = size_bytes
            log_meta["ok"] = True
            return {
                "ok": True,
                "data": {
                    "title": clean_title,
                    "filename": filename,
                    "file_path": str(output_path),
                    "download_url": f"/api/v1/documents/{file_stem}/file",
                    "size_bytes": size_bytes,
                },
                "error": None,
            }
    except Exception as exc:
        return {"ok": False, "data": None, "error": str(exc)}


async def tra_cuu_cau_hinh_gpa(*, ctx: ToolContext) -> Dict[str, Any]:
    """Retrieve active NTU GPA conversion scale, weights, and scholarship thresholds."""
    _ = ctx
    try:
        async with log_latency(
            stage="tool_call",
            event="tool_tra_cuu_cau_hinh_gpa",
            meta={"tool": "tra_cuu_cau_hinh_gpa", "ok": False},
            logger=logger,
        ) as log_meta:
            cfg = await chat_repo.get_gpa_config()
            payload = cfg.model_dump(mode="json") if hasattr(cfg, "model_dump") else cfg
            log_meta["ok"] = True
            return {
                "ok": True,
                "data": payload,
                "error": None,
            }
    except Exception as exc:
        return {"ok": False, "data": None, "error": str(exc)}


async def gui_yeu_cau_giao_vu(
    action_type: str,
    summary: str,
    details: str = "",
    *,
    ctx: ToolContext,
) -> Dict[str, Any]:
    """Submit an irreversible academic request for Human-in-the-Loop Admin approval."""
    try:
        async with log_latency(
            stage="tool_call",
            event="tool_gui_yeu_cau_giao_vu",
            meta={"tool": "gui_yeu_cau_giao_vu", "ok": False},
            logger=logger,
        ) as log_meta:
            clean_student_id = (
                ctx.student_id.strip()
                if isinstance(ctx, ToolContext)
                and isinstance(ctx.student_id, str)
                and ctx.student_id.strip()
                else ""
            )
            if not clean_student_id:
                logger.warning(
                    "Unauthenticated HITL tool call denied (missing student_id in ToolContext)",
                    extra={
                        "stage": "authz",
                        "event": "authz_hitl_student_required",
                        "status": "error",
                        "meta": {"tool": "gui_yeu_cau_giao_vu"},
                    },
                )
                log_meta["ok"] = False
                return {
                    "ok": False,
                    "data": None,
                    "error": "Bạn cần đăng nhập bằng tài khoản sinh viên đã xác thực mới có thể gửi yêu cầu tới Phòng Giáo vụ.",
                }

            clean_action = re.sub(r"[\s\-]+", "_", (action_type or "").strip().lower()).strip("_")
            if not clean_action:
                log_meta["ok"] = False
                return {
                    "ok": False,
                    "data": None,
                    "error": "Loại yêu cầu học vụ (action_type) không được để trống.",
                }

            clean_summary = (summary or "").strip()
            if not clean_summary:
                log_meta["ok"] = False
                return {
                    "ok": False,
                    "data": None,
                    "error": "Tóm tắt nội dung yêu cầu (summary) không được để trống.",
                }

            clean_details = details.strip() if isinstance(details, str) else ""
            created = await chat_repo.create_hitl_request(
                student_id=clean_student_id,
                action_type=clean_action,
                summary=clean_summary,
                payload={
                    "details": clean_details,
                    "session_id": ctx.session_id,
                    "submitted_via": "agent_tool",
                },
            )

            log_meta["action_type"] = clean_action
            log_meta["request_id"] = created["request_id"]
            log_meta["ok"] = True
            return {
                "ok": True,
                "data": {
                    "request_id": created["request_id"],
                    "student_id": created["student_id"],
                    "action_type": created["action_type"],
                    "summary": created["summary"],
                    "status": created["status"],
                    "created_at": created["created_at"],
                    "message": "Yêu cầu học vụ đã được gửi tới Phòng Giáo vụ ở trạng thái chờ phê duyệt (pending_approval).",
                },
                "error": None,
            }
    except Exception as exc:
        return {"ok": False, "data": None, "error": str(exc)}
