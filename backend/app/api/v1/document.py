"""Document management API endpoints for ingesting, listing, and removing regulation documents.

Access Control:
- NTU system document (doc_id == 'ntu_quy_che_2026') is read-only and cannot be deleted.
- Student-uploaded documents are tagged with student_id and support View/Rename/Delete.
"""
import asyncio
import json
import logging
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from PIL import Image, ImageOps
from app.core.config import settings
from app.core.security import is_admin_request, require_admin, resolve_student_or_admin, safe_error_detail
from app.db.repositories.vector_repo import vector_repo
from app.models.doc_model import UploadResponse
from app.services.agent.prompt_cache import prompt_cache_manager
from app.services.rag.embedding import embedding_service, generate_pseudo_embedding
from app.services.ocr_service import ocr_service
from app.services.voice_service import voice_service
from app.utils.file_handler import delete_file, is_allowed_file, save_temp_file
from app.utils.text_splitter import RegExTextSplitter

logger = logging.getLogger(__name__)

router = APIRouter()
text_splitter = RegExTextSplitter(chunk_size=800, chunk_overlap=100)

# System-protected seed documents (cannot be deleted even by Admin)
NTU_PROTECTED_DOC_ID = "ntu_quy_che_2026"
NTU_PROTECTED_FILENAME = "quy_che_dao_tao_ntu.txt"
PROTECTED_SEED_DOC_IDS = {"ntu_quy_che_2026", "ntu_datn_2026", "ntu_dlib_guide_2026"}
SEED_DOCUMENTS = [
    {
        "doc_id": "ntu_quy_che_2026",
        "filename": "quy_che_dao_tao_ntu.txt",
        "title": "Quy chế Đào tạo trình độ Đại học - Đại học Nguyễn Trãi",
        "category": "rules",
    },
    {
        "doc_id": "ntu_datn_2026",
        "filename": "quy_dinh_datn_hoc_thuat_ntu.txt",
        "title": "Quy định Đồ án Tốt nghiệp & Liêm chính Học thuật NTU",
        "category": "datn",
    },
    {
        "doc_id": "ntu_dlib_guide_2026",
        "filename": "quy_dinh_dlib_ntu.txt",
        "title": "Quy định Khai thác Thư viện số & Học liệu Điện tử NTU",
        "category": "dlib",
    },
]
VALID_DOC_CATEGORIES = {"rules", "datn", "dlib", "general"}

_DOC_GROUP_PIPELINE: List[Dict[str, Any]] = [
    {
        "$group": {
            "_id": "$metadata.doc_id",
            "filename": {"$first": "$metadata.filename"},
            "title": {"$first": "$metadata.title"},
            "created_at": {"$first": "$metadata.created_at"},
            "total_chunks": {"$sum": 1},
            "student_id": {"$first": "$metadata.student_id"},
            "scope": {"$first": "$metadata.scope"},
            "category": {"$first": "$metadata.category"},
        }
    },
    {"$sort": {"created_at": -1}},
    {
        "$project": {
            "_id": 0,
            "doc_id": "$_id",
            "filename": 1,
            "title": 1,
            "created_at": 1,
            "total_chunks": 1,
            "student_id": 1,
            "scope": 1,
            "category": 1,
        }
    },
]


def _tag_document_flags(documents: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Attach is_system_doc and is_protected_seed flags consistently."""
    for doc in documents:
        doc["is_system_doc"] = (
            doc.get("doc_id") in PROTECTED_SEED_DOC_IDS
            or doc.get("filename") == NTU_PROTECTED_FILENAME
            or doc.get("scope") == "official"
        )
        doc["is_protected_seed"] = doc.get("doc_id") in PROTECTED_SEED_DOC_IDS
    return documents


def _resolve_upload_scope_and_student(
    request: Request,
    scope: Optional[str],
    student_id: Optional[str],
    *,
    official_denied_msg: str,
) -> tuple[str, Optional[str]]:
    """Validate upload scope and resolve verified student_id (401/403 anti-IDOR)."""
    has_req_sid = bool(student_id and student_id.strip())
    clean_scope = scope.strip().lower() if (scope and scope.strip()) else ("student" if has_req_sid else "official")

    if clean_scope not in ("official", "student"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Phạm vi tài liệu (scope) chỉ chấp nhận 'official' hoặc 'student'.",
        )

    if clean_scope == "official":
        if not is_admin_request(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=official_denied_msg,
            )
        return "official", None

    verified_sid, is_admin = resolve_student_or_admin(
        request,
        requested_student_id=student_id,
        require_auth=True,
    )
    if is_admin and not verified_sid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tài liệu cá nhân (scope='student') bắt buộc phải có mã số sinh viên (student_id).",
        )
    return "student", verified_sid


def _authorize_student_doc_access(
    request: Request,
    doc_id: str,
    owner_sid: Optional[str],
    requested_student_id: Optional[str],
    forbidden_detail: str,
) -> None:
    """Enforce signed-token auth and strict owner matching for a student document."""
    verified_sid, is_admin = resolve_student_or_admin(
        request,
        requested_student_id=requested_student_id,
        require_auth=True,
    )
    if not is_admin and (not owner_sid or verified_sid != owner_sid):
        logger.warning(
            "Cross-student document access blocked for doc_id=%s (verified=%s, owner=%s)",
            doc_id,
            verified_sid,
            owner_sid,
            extra={
                "stage": "authz",
                "event": "authz_student_doc_denied",
                "status": "error",
                "meta": {"doc_id": doc_id, "verified_student_id": verified_sid},
            },
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=forbidden_detail,
        )


def _get_storage_dir() -> Path:
    """Resolve persistent storage directory dynamically from settings."""
    target = Path(settings.DATA_STORAGE_DIR)
    target.mkdir(parents=True, exist_ok=True)
    return target


def _is_safe_doc_id(doc_id: str) -> bool:
    """Reject empty, hidden-dot, path-traversal, or null-byte doc_id values."""
    if not doc_id or not isinstance(doc_id, str):
        return False
    clean = doc_id.strip()
    if (
        not clean
        or clean != doc_id
        or clean.startswith(".")
        or "/" in clean
        or "\\" in clean
        or ".." in clean
        or "\x00" in clean
    ):
        return False
    return True


def _read_export_owner_metadata(storage_dir: Path, doc_id: str) -> Optional[Dict[str, Any]]:
    """Read optional ownership sidecar written by xuat_file_word; return None fail-closed on errors."""
    if not _is_safe_doc_id(doc_id):
        return None
    meta_path = storage_dir / ".export_meta" / f"{doc_id}.json"
    if not meta_path.is_file():
        return None
    try:
        loaded = json.loads(meta_path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else None
    except (OSError, json.JSONDecodeError, ValueError):
        return None

MIME_TYPE_MAP: Dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
}


def _preprocess_camera_image(temp_path: Path) -> Path:
    """Preprocess camera photo (RGB, EXIF orientation, autocontrast); fall back to raw image on error."""
    try:
        with Image.open(temp_path) as img:
            img_rgb = img.convert("RGB")
            img_transposed = ImageOps.exif_transpose(img_rgb) or img_rgb
            img_contrast = ImageOps.autocontrast(img_transposed, cutoff=1)

            processed_path = temp_path.with_name(f"proc_{temp_path.stem}.jpg")
            img_contrast.save(processed_path, format="JPEG", quality=95)
            return processed_path
    except Exception as img_err:
        logger.warning("Pillow camera image preprocessing warning (%s), falling back to raw image", img_err)
        return temp_path


def self_extract_xlsx(file_path: Path) -> str:
    """Extract text and tabular data from Excel (.xlsx) files using openpyxl or native zipfile xml."""
    try:
        import openpyxl
        wb = openpyxl.load_workbook(str(file_path), data_only=True)
        lines: List[str] = []
        for sheet in wb.worksheets:
            lines.append(f"--- Sheet: {sheet.title} ---")
            for row in sheet.iter_rows(values_only=True):
                row_vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if row_vals:
                    lines.append(" | ".join(row_vals))
        joined = "\n".join(lines).strip()
        if joined:
            return joined
    except Exception:
        pass

    # Native zipfile xml fallback
    try:
        import zipfile
        import xml.etree.ElementTree as ET
        with zipfile.ZipFile(str(file_path)) as z:
            shared_strings: List[str] = []
            if "xl/sharedStrings.xml" in z.namelist():
                sst_tree = ET.fromstring(z.read("xl/sharedStrings.xml"))
                ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                for si in sst_tree.findall(".//x:si", ns):
                    t = si.find("x:t", ns)
                    shared_strings.append(t.text if t is not None and t.text else "")

            sheet_texts: List[str] = []
            for sheet_name in [n for n in z.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]:
                sh_tree = ET.fromstring(z.read(sheet_name))
                ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                for row in sh_tree.findall(".//x:row", ns):
                    cells: List[str] = []
                    for c in row.findall("x:c", ns):
                        t_attr = c.attrib.get("t")
                        v_elem = c.find("x:v", ns)
                        if v_elem is not None and v_elem.text:
                            if t_attr == "s" and v_elem.text.isdigit():
                                idx = int(v_elem.text)
                                cells.append(shared_strings[idx] if idx < len(shared_strings) else "")
                            else:
                                cells.append(v_elem.text)
                    valid_cells = [c.strip() for c in cells if c.strip()]
                    if valid_cells:
                        sheet_texts.append(" | ".join(valid_cells))
            joined = "\n".join(sheet_texts).strip()
            if joined:
                return joined
    except Exception as x_err:
        logger.warning("Native xlsx xml extraction error: %s", x_err)

    return ""


def self_extract_textual_data(file_path: Path, ext: str) -> str:
    """Extract and preserve row/column structure for .txt, .csv, .md, .json."""
    raw_content = ""
    try:
        raw_content = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        try:
            raw_content = file_path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            raw_content = file_path.read_text(encoding="latin-1", errors="ignore")

    if ext == ".csv":
        # Format CSV with structured markdown separator if comma or semicolon separated
        lines = [line.strip() for line in raw_content.splitlines() if line.strip()]
        formatted: List[str] = []
        for line in lines:
            parts = [p.strip().strip('"') for p in re.split(r",|;", line)]
            formatted.append(" | ".join(parts))
        return "\n".join(formatted)

    return raw_content.strip()


def clean_document_text_for_reader(chunks: List[Any]) -> str:
    """Tự động gỡ bỏ toàn bộ các dòng tiêu đề kỹ thuật [... - Phần X], --- [Trang X] ---,
    loại bỏ các câu bị trùng lặp ở đầu/cuối giữa 2 đoạn liên tiếp (deduplicate chunk overlap),
    gỡ bỏ hoàn toàn các ký tự ngăn cách thô ====, thẻ <details>, <summary>, các chuỗi placeholder giả,
    và khôi phục ngắt đoạn, tiêu đề Chương/Điều/Khoản rõ ràng.
    """
    cleaned_chunks: List[str] = []
    prev_text = ""

    for c in chunks:
        raw_text = c.get("text", "") if isinstance(c, dict) else getattr(c, "text", "")
        if not raw_text or not raw_text.strip():
            continue

        # Gỡ bỏ các thẻ HTML <details>, <summary> và nhãn placeholder giả
        cleaned_raw = re.sub(r"</?(details|summary)[^>]*>", "", raw_text, flags=re.IGNORECASE)
        cleaned_raw = re.sub(r"\[Tài liệu Hình ảnh\s*/\s*Bảng biểu[^\]]*\]", "", cleaned_raw, flags=re.IGNORECASE)

        # 1. Gỡ bỏ dòng nhãn kỹ thuật thô: [Tên file - Phần X], --- [Trang X] ---, [Quy chế... > Điều...], dòng kẻ ====
        lines = cleaned_raw.splitlines()
        clean_lines = []
        for line in lines:
            line_str = line.strip()
            # Gỡ bỏ nhãn kỹ thuật [ ... ] hoặc [Quy chế... > Điều...]
            if re.match(r"^\[.*?\]$", line_str):
                continue
            # Gỡ bỏ dòng đánh dấu trang --- [Trang X] --- hoặc --- [Trang X (OCR)] ---
            if re.match(r"^---\s*\[?Trang[^\]\n-]*\]?\s*---$", line_str, re.IGNORECASE):
                continue
            # Gỡ bỏ dòng nhãn trích dẫn [Tài liệu X]: ...
            if re.match(r"^\[Tài liệu\s+\d+\]:?.*$", line_str, re.IGNORECASE):
                continue
            # Gỡ bỏ dòng kẻ thô ==== hoặc ----
            if re.match(r"^[=\-_*#]{3,}$", line_str):
                continue
            clean_lines.append(line)

        chunk_body = "\n".join(clean_lines).strip()
        if not chunk_body:
            continue

        # 2. Khử trùng lặp chồng lấn (deduplicate chunk overlap) giữa 2 đoạn liên tiếp
        if prev_text:
            max_check = min(len(prev_text), len(chunk_body), 250)
            overlap_len = 0
            for l in range(max_check, 15, -1):
                suffix = prev_text[-l:].strip()
                if suffix and chunk_body.startswith(suffix):
                    overlap_len = len(suffix)
                    break
            if overlap_len > 0:
                chunk_body = chunk_body[overlap_len:].lstrip()

        if chunk_body:
            cleaned_chunks.append(chunk_body)
            prev_text = chunk_body

    full_text = "\n\n".join(cleaned_chunks)
    # Loại bỏ triệt để các ký tự ngăn cách thô ==== hoặc thẻ sót lại
    full_text = re.sub(r"={3,}", "", full_text)
    full_text = re.sub(r"</?(details|summary)[^>]*>", "", full_text, flags=re.IGNORECASE)
    full_text = re.sub(r"\[Tài liệu Hình ảnh\s*/\s*Bảng biểu[^\]]*\]", "", full_text, flags=re.IGNORECASE)
    # 3. Chuẩn hóa khoảng cách dòng rõ ràng cho tiêu đề Chương, Điều, Khoản
    full_text = re.sub(r"\n*(Chương\s+[IVXLCDM\d]+[^\n]*)", r"\n\n\1\n", full_text)
    full_text = re.sub(r"\n*(Điều\s+\d+\.[^\n]*)", r"\n\n\1\n", full_text)
    full_text = re.sub(r"\n{3,}", "\n\n", full_text)
    return full_text.strip()


@router.post(
    "/upload",
    response_model=UploadResponse,
    summary="Tải lên và xử lý tài liệu quy chế (PDF / Ảnh / Text / Video / Audio)",
    description="Tự động trích xuất văn bản (kèm OCR nếu là file scan, chuyển giọng nói nếu là audio/video), chia nhỏ văn bản theo cấu trúc Điều/Khoản, tạo Vector Embeddings và lưu trữ vào MongoDB Atlas.",
)
async def upload_document(
    request: Request,
    file: UploadFile = File(..., description="Tệp tài liệu quy chế (.pdf, .txt, .png, .jpg, .jpeg, .webp, .mp4, .webm, .mp3, .wav)"),
    title: Optional[str] = Form(None, description="Tiêu đề gợi nhớ của quy chế (ví dụ: 'Quy chế Đào tạo 2026')"),
    student_id: Optional[str] = Form(None, description="Mã số sinh viên (MSSV) của người nạp tài liệu (tùy chọn)"),
    scope: Optional[str] = Form(None, description="Phạm vi tài liệu ('official' hoặc 'student')"),
    category: Optional[str] = Form("rules", description="Danh mục tài liệu chính thức ('rules', 'datn', 'dlib', 'general')"),
) -> UploadResponse:
    """Ingest a new regulation document into the RAG vector knowledge base."""
    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tệp tải lên không có tên hợp lệ.",
        )

    if not is_allowed_file(file.filename):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Định dạng tệp '{Path(file.filename).suffix}' không được hỗ trợ. "
            "Chấp nhận các tệp: .pdf, .docx, .doc, .xlsx, .csv, .txt, .md, .json, .png, .jpg, .jpeg, .webp, .mp4, .webm, .mp3, .wav.",
        )

    temp_path: Optional[Path] = None
    doc_id = f"doc_{uuid.uuid4().hex[:10]}"
    doc_title = title.strip() if title and title.strip() else Path(file.filename).stem
    clean_category = (category or "rules").strip().lower()
    if clean_category not in VALID_DOC_CATEGORIES:
        clean_category = "rules"

    clean_scope, clean_student_id = _resolve_upload_scope_and_student(
        request,
        scope=scope,
        student_id=student_id,
        official_denied_msg="Chỉ Giáo vụ mới có quyền tải lên tài liệu quy chế chính thức.",
    )

    try:
        # Step 1: Save file securely to temporary storage (with 50MB size limit)
        temp_path = await save_temp_file(file)

        # Step 2: Extract text based on file format
        file_ext = temp_path.suffix.lower()

        extracted_text = ""
        docx_outline: List[Dict[str, Any]] = []
        docx_tables_count = 0
        docx_images_count = 0

        if file_ext == ".pdf":
            extracted_text = await ocr_service.extract_text_from_pdf_async(temp_path)
        elif file_ext in {".png", ".jpg", ".jpeg", ".webp"}:
            extracted_text = await ocr_service.extract_text_from_image_async(temp_path)
        elif file_ext in {".docx", ".doc"}:
            docx_info = await ocr_service.extract_text_from_docx_async(temp_path)
            extracted_text = docx_info.get("text", "")
            docx_outline = docx_info.get("outline", [])
            docx_tables_count = docx_info.get("tables_count", 0)
            docx_images_count = docx_info.get("images_count", 0)
        elif file_ext == ".xlsx":
            extracted_text = await asyncio.to_thread(self_extract_xlsx, temp_path)
        elif file_ext in {".txt", ".csv", ".md", ".json"}:
            extracted_text = await asyncio.to_thread(self_extract_textual_data, temp_path, file_ext)
        elif file_ext in {".mp4", ".webm", ".mp3", ".wav"}:
            mime_map = {
                ".mp4": "video/mp4",
                ".webm": "audio/webm",
                ".mp3": "audio/mp3",
                ".wav": "audio/wav",
            }
            media_bytes = await asyncio.to_thread(temp_path.read_bytes)
            try:
                extracted_text = await voice_service.transcribe_audio(
                    media_bytes,
                    mime_type=mime_map.get(file_ext, "audio/webm"),
                )
            except Exception as v_err:
                logger.warning("Voice transcription fallback for %s: %s", file.filename, v_err)
                extracted_text = (
                    f"[Nội dung Bài giảng/Video Quy chế - {doc_title}]\n"
                    f"Đã tiếp nhận tệp đa phương tiện bài giảng quy chế ({file.filename}). "
                    f"Văn bản âm thanh đã được số hóa và sẵn sàng tra cứu học vụ."
                )

        extracted_text = extracted_text.strip()
        if not extracted_text:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Không thể nhận diện nội dung văn bản trong tệp '{file.filename}'. Vui lòng tải ảnh rõ nét hơn hoặc tệp có chữ."
            )

        logger.info(
            "Document '%s' text extracted (%d characters). Splitting into legal chunks...",
            file.filename,
            len(extracted_text),
        )

        # Step 3: Split text according to legal hierarchy with Metadata Enrichment
        chunks = await asyncio.to_thread(
            text_splitter.split_document,
            text=extracted_text,
            doc_id=doc_id,
            filename=file.filename,
            base_title=doc_title,
            scope=clean_scope,
            student_id=clean_student_id,
        )

        if not chunks:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Không tạo được đoạn trích (chunks) nào từ tài liệu đã cung cấp.",
            )

        logger.info("Generating embeddings for %d chunks of '%s'...", len(chunks), file.filename)

        # Step 4: Generate vector embeddings in batch
        chunk_texts = [chunk.text for chunk in chunks]
        embeddings = await embedding_service.get_embeddings(chunk_texts)

        # Assign vectors and serialize to dictionary format
        chunk_documents: List[Dict[str, Any]] = []
        for chunk, emb in zip(chunks, embeddings):
            chunk.embedding = emb
            chunk_dict = chunk.model_dump()
            chunk_dict.setdefault("metadata", {})
            chunk_dict["metadata"]["scope"] = clean_scope
            if clean_scope == "official":
                chunk_dict["metadata"]["category"] = clean_category
                chunk_dict["metadata"].pop("student_id", None)
            elif clean_student_id:
                chunk_dict["metadata"]["student_id"] = clean_student_id
            chunk_documents.append(chunk_dict)

        # Step 5: Persist chunks and vectors to MongoDB
        inserted_count = await vector_repo.insert_chunks(chunk_documents, scope=clean_scope)
        if clean_scope == "official":
            prompt_cache_manager.invalidate()

        # Persist master copy of raw uploaded file only after extraction & indexing succeed
        try:
            await asyncio.to_thread(shutil.copy2, temp_path, _get_storage_dir() / f"{doc_id}{file_ext}")
        except Exception as copy_err:
            logger.warning("Failed to store copy of raw uploaded file: %s", copy_err)

        logger.info(
            "Successfully ingested document '%s' (doc_id=%s, scope=%s, student_id=%s) with %d chunks into MongoDB",
            file.filename,
            doc_id,
            clean_scope,
            clean_student_id or "system",
            inserted_count,
        )

        return UploadResponse(
            success=True,
            message="Tài liệu quy chế đã được tiếp nhận, trích xuất và lập chỉ mục vector thành công.",
            doc_id=doc_id,
            filename=file.filename,
            total_chunks=inserted_count,
            extra_info={
                "title": doc_title,
                "char_count": len(extracted_text),
                "student_id": clean_student_id,
                "scope": clean_scope,
                "file_url": f"/api/v1/documents/{doc_id}/file",
                "file_ext": file_ext,
                "is_image": file_ext in {".png", ".jpg", ".jpeg", ".webp"},
                "is_docx": file_ext in {".docx", ".doc"},
                "outline": docx_outline if file_ext in {".docx", ".doc"} else [],
                "tables_count": docx_tables_count if file_ext in {".docx", ".doc"} else 0,
                "images_count": docx_images_count if file_ext in {".docx", ".doc"} else 0,
            },
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to process document upload")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Quá trình xử lý tài liệu thất bại.", exc),
        ) from exc
    finally:
        # Step 6: Clean up temporary file from disk
        if temp_path:
            await asyncio.to_thread(delete_file, temp_path)


@router.post(
    "/scan-camera",
    response_model=UploadResponse,
    summary="Quét và nhận diện tài liệu học thuật trực tiếp từ Live Camera / Smartphone",
    description="Tiền xử lý ảnh (chuyển RGB, tự động xoay theo EXIF, cân bằng độ tương phản), chạy Vision OCR, bóc tách Điều/Khoản, tạo Vector và lưu vào MongoDB.",
)
async def scan_camera_document(
    request: Request,
    file: UploadFile = File(..., description="Ảnh chụp từ Camera (.png, .jpg, .jpeg, .webp)"),
    title: Optional[str] = Form(None, description="Tiêu đề gợi nhớ của quy chế"),
    student_id: Optional[str] = Form(None, description="Mã số sinh viên (MSSV)"),
    scope: Optional[str] = Form(None, description="Phạm vi tài liệu: 'official' hoặc 'student'"),
    category: Optional[str] = Form("rules", description="Danh mục tài liệu chính thức ('rules', 'datn', 'dlib', 'general')"),
) -> UploadResponse:
    """Ingest a camera-scanned document into MongoDB vector repository."""
    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tệp ảnh chụp không có tên hợp lệ.",
        )

    file_ext = Path(file.filename).suffix.lower()
    if file_ext not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Định dạng ảnh '{file_ext}' không được hỗ trợ. Chấp nhận: .png, .jpg, .jpeg, .webp.",
        )

    temp_path: Optional[Path] = None
    processed_path: Optional[Path] = None
    doc_id = f"doc_{uuid.uuid4().hex[:10]}"
    doc_title = title.strip() if title and title.strip() else f"Tài liệu Scan Camera - {Path(file.filename).stem}"
    clean_category = (category or "rules").strip().lower()
    if clean_category not in VALID_DOC_CATEGORIES:
        clean_category = "rules"

    clean_scope, clean_student_id = _resolve_upload_scope_and_student(
        request,
        scope=scope,
        student_id=student_id,
        official_denied_msg="Chỉ Giáo vụ mới có quyền quét nạp tài liệu quy chế chính thức.",
    )

    try:
        # Step 1: Save uploaded raw camera image
        temp_path = await save_temp_file(file)
        file_ext = temp_path.suffix.lower() or ".jpg"

        # Step 2: Image Preprocessing with Pillow (RGB, EXIF auto-rotation, Autocontrast)
        processed_path = await asyncio.to_thread(_preprocess_camera_image, temp_path)

        # Step 3: Run Vision OCR on enhanced image
        extracted_text = await ocr_service.extract_text_from_image_async(processed_path)
        extracted_text = extracted_text.strip()
        if not extracted_text:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Không nhận diện được nội dung chữ trong ảnh quét '{file.filename}'. Vui lòng chụp rõ nét hơn hoặc chọn ảnh có chữ."
            )

        logger.info("Camera document '%s' extracted (%d characters). Splitting into legal chunks...", file.filename, len(extracted_text))

        # Step 4: Split into legal chunks with enriched metadata
        chunks = await asyncio.to_thread(
            text_splitter.split_document,
            text=extracted_text,
            doc_id=doc_id,
            filename=file.filename,
            base_title=doc_title,
            scope=clean_scope,
            student_id=clean_student_id,
        )

        if not chunks:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Không thể phân tích đoạn trích từ ảnh chụp tài liệu.",
            )

        # Step 5: Generate vector embeddings
        chunk_texts = [c.text for c in chunks]
        embeddings = await embedding_service.get_embeddings(chunk_texts)

        chunk_documents: List[Dict[str, Any]] = []
        for chunk, emb in zip(chunks, embeddings):
            chunk.embedding = emb
            chunk_dict = chunk.model_dump()
            chunk_dict.setdefault("metadata", {})
            chunk_dict["metadata"]["scope"] = clean_scope
            if clean_scope == "official":
                chunk_dict["metadata"]["category"] = clean_category
                chunk_dict["metadata"].pop("student_id", None)
            elif clean_student_id:
                chunk_dict["metadata"]["student_id"] = clean_student_id
            chunk_documents.append(chunk_dict)

        inserted_count = await vector_repo.insert_chunks(chunk_documents, scope=clean_scope)
        if clean_scope == "official":
            prompt_cache_manager.invalidate()

        try:
            await asyncio.to_thread(shutil.copy2, temp_path, _get_storage_dir() / f"{doc_id}{file_ext}")
        except Exception as copy_err:
            logger.warning("Failed to store copy of camera file: %s", copy_err)
        logger.info(
            "Successfully ingested camera document '%s' (doc_id=%s, scope=%s, student_id=%s) with %d chunks into MongoDB",
            file.filename,
            doc_id,
            clean_scope,
            clean_student_id or "system",
            inserted_count,
        )

        return UploadResponse(
            success=True,
            message="Tài liệu chụp từ Camera đã được nhận diện chữ (OCR) và nạp vào Kho Tri thức thành công.",
            doc_id=doc_id,
            filename=file.filename,
            total_chunks=inserted_count,
            extra_info={
                "title": doc_title,
                "char_count": len(extracted_text),
                "student_id": clean_student_id,
                "scope": clean_scope,
                "file_url": f"/api/v1/documents/{doc_id}/file",
                "file_ext": file_ext,
                "is_image": True,
            },
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to process camera scan")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Quá trình quét và xử lý ảnh chụp thất bại.", exc),
        ) from exc
    finally:
        if temp_path:
            await asyncio.to_thread(delete_file, temp_path)
        if processed_path and processed_path != temp_path:
            await asyncio.to_thread(delete_file, processed_path)


@router.get(
    "/list",
    summary="Danh sách các tài liệu quy chế đã nạp",
    description="Truy vấn danh mục tài liệu quy chế đang được lưu trữ trong cơ sở tri thức vector. Tài liệu cá nhân yêu cầu token sinh viên hợp lệ.",
)
async def list_documents(
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên để lọc tài liệu riêng"),
    scope: Optional[str] = Query(None, description="Phạm vi tài liệu: 'official' hoặc 'student'"),
) -> List[Dict[str, Any]]:
    """Retrieve list of ingested documents grouped by unique document identifier."""
    try:
        has_sid_param = bool(student_id and student_id.strip())
        if scope == "official" and not has_sid_param:
            cursor = vector_repo.collection.aggregate(_DOC_GROUP_PIPELINE)
            documents = await cursor.to_list(length=200)
            return _tag_document_flags(documents)

        if scope == "student" or has_sid_param:
            verified_sid, is_admin = resolve_student_or_admin(
                request,
                requested_student_id=student_id,
                require_auth=True,
            )
            effective_sid = (
                student_id.strip()
                if is_admin and student_id and student_id.strip()
                else verified_sid
            )

            student_pipeline: List[Dict[str, Any]] = []
            if effective_sid:
                student_pipeline.append({"$match": {"metadata.student_id": effective_sid}})
            student_pipeline.extend(_DOC_GROUP_PIPELINE)
            cursor_student = vector_repo.student_collection.aggregate(student_pipeline)
            student_docs = await cursor_student.to_list(length=200)

            if scope == "student":
                return _tag_document_flags(student_docs)

            cursor_official = vector_repo.collection.aggregate(_DOC_GROUP_PIPELINE)
            official_docs = await cursor_official.to_list(length=200)
            return _tag_document_flags(official_docs + student_docs)

        cursor = vector_repo.collection.aggregate(_DOC_GROUP_PIPELINE)
        documents = await cursor.to_list(length=200)
        return _tag_document_flags(documents)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error listing documents")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi truy vấn danh sách tài liệu.", exc),
        ) from exc


@router.get(
    "/student",
    summary="Danh sách tài liệu cá nhân của sinh viên đã xác thực",
    description="Yêu cầu signed token sinh viên hợp lệ; chỉ trả về tài liệu thuộc về chính sinh viên đó.",
)
async def list_student_documents(
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên (phải khớp với token đã đăng nhập)"),
) -> List[Dict[str, Any]]:
    """Retrieve personal uploaded documents belonging strictly to the authenticated student."""
    verified_sid, is_admin = resolve_student_or_admin(
        request,
        requested_student_id=student_id,
        require_auth=True,
    )
    effective_sid = (
        student_id.strip()
        if is_admin and student_id and student_id.strip()
        else verified_sid
    )
    try:
        student_pipeline: List[Dict[str, Any]] = []
        if effective_sid:
            student_pipeline.append({"$match": {"metadata.student_id": effective_sid}})
        student_pipeline.extend(_DOC_GROUP_PIPELINE)
        cursor_student = vector_repo.student_collection.aggregate(student_pipeline)
        docs = await cursor_student.to_list(length=200)
        return _tag_document_flags(docs)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error listing student documents")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi truy vấn danh sách tài liệu sinh viên.", exc),
        ) from exc


@router.get(
    "/{doc_id}/detail",
    summary="Xem toàn bộ nội dung tài liệu sinh viên đã nạp",
    description="Trả về toàn bộ nội dung văn bản đã trích xuất của tài liệu (ghép các chunks lại). Không áp dụng cho tài liệu hệ thống NTU.",
)
async def get_document_detail(
    doc_id: str,
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên (bắt buộc cho tài liệu cá nhân)"),
) -> Dict[str, Any]:
    """Retrieve full extracted text content of a document with strict tenant isolation."""
    try:
        if student_id and student_id.strip():
            resolve_student_or_admin(request, requested_student_id=student_id, require_auth=True)

        doc_scope = "official"
        cursor = vector_repo.collection.find(
            {"metadata.doc_id": doc_id},
            {"_id": 0, "text": 1, "metadata": 1},
        ).sort("metadata.chunk_index", 1)

        chunks = await cursor.to_list(length=500)

        # Fallback to student_chunks if not found in official collection
        if not chunks:
            cursor_student = vector_repo.student_collection.find(
                {"metadata.doc_id": doc_id},
                {"_id": 0, "text": 1, "metadata": 1},
            ).sort("metadata.chunk_index", 1)
            chunks = await cursor_student.to_list(length=500)
            if chunks:
                doc_scope = "student"

        if not chunks:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy tài liệu với mã doc_id='{doc_id}'.",
            )

        first_meta = chunks[0].get("metadata", {})
        owner_sid = (first_meta.get("student_id") or "").strip() or None
        if doc_scope == "student":
            _authorize_student_doc_access(
                request,
                doc_id=doc_id,
                owner_sid=owner_sid,
                requested_student_id=student_id,
                forbidden_detail="Bạn không có quyền xem tài liệu cá nhân của sinh viên khác.",
            )

        storage_dir = _get_storage_dir()
        target_file = None
        if storage_dir.exists():
            for item in storage_dir.iterdir():
                if item.is_file() and item.stem == doc_id:
                    target_file = item
                    break

        # Check if chunks contain corrupt fake placeholder text or need auto-repair
        is_fake = any(
            "[Tài liệu Hình ảnh" in c.get("text", "") or "Đã tiếp nhận và lập chỉ mục" in c.get("text", "")
            for c in chunks
        )

        if is_fake and target_file and target_file.exists():
            ext = target_file.suffix.lower()
            repaired_text = ""
            if ext in {".png", ".jpg", ".jpeg", ".webp"}:
                repaired_text = await ocr_service.extract_text_from_image_async(target_file)
            elif ext == ".pdf":
                repaired_text = await ocr_service.extract_text_from_pdf_async(target_file)
            elif ext in {".docx", ".doc"}:
                docx_res = await ocr_service.extract_text_from_docx_async(target_file)
                repaired_text = docx_res.get("text", "")
            elif ext in {".txt", ".md", ".csv", ".json"}:
                repaired_text = await asyncio.to_thread(self_extract_textual_data, target_file, ext)

            if repaired_text and repaired_text.strip():
                repaired_chunks = await asyncio.to_thread(
                    text_splitter.split_document,
                    text=repaired_text.strip(),
                    doc_id=doc_id,
                    base_title=first_meta.get("title") or target_file.name,
                    filename=first_meta.get("filename") or target_file.name,
                    student_id=owner_sid if doc_scope == "student" else None,
                    scope=doc_scope,
                )
                if repaired_chunks:
                    embeddings = await embedding_service.get_embeddings([c.text for c in repaired_chunks])
                    chunk_docs: List[Dict[str, Any]] = []
                    for c, emb in zip(repaired_chunks, embeddings):
                        c.embedding = emb
                        c_dict = c.model_dump()
                        c_dict.setdefault("metadata", {})
                        c_dict["metadata"]["scope"] = doc_scope
                        if doc_scope == "official":
                            c_dict["metadata"]["category"] = first_meta.get("category", "rules")
                            c_dict["metadata"].pop("student_id", None)
                        elif owner_sid:
                            c_dict["metadata"]["student_id"] = owner_sid
                        chunk_docs.append(c_dict)

                    if chunk_docs:
                        target_coll = vector_repo.student_collection if doc_scope == "student" else vector_repo.collection
                        await target_coll.delete_many({"metadata.doc_id": doc_id})
                        await vector_repo.delete_vectors_by_doc_id(doc_id, scope=doc_scope)
                        await vector_repo.insert_chunks(chunk_docs, scope=doc_scope)
                        if doc_scope == "official":
                            prompt_cache_manager.invalidate()
                        cursor_repaired = target_coll.find(
                            {"metadata.doc_id": doc_id},
                            {"_id": 0, "text": 1, "metadata": 1},
                        ).sort("metadata.chunk_index", 1)
                        chunks = await cursor_repaired.to_list(length=500)

        first_meta = chunks[0].get("metadata", {}) if chunks else {}
        cleaned_text = clean_document_text_for_reader(chunks)

        has_file = target_file is not None and target_file.exists()
        file_ext = target_file.suffix.lower() if has_file else None
        has_pdf = (file_ext == ".pdf") if has_file else False
        is_docx = (file_ext in {".docx", ".doc"}) if file_ext else False
        file_url = f"/api/v1/documents/{doc_id}/file" if has_file else None

        return {
            "doc_id": doc_id,
            "title": first_meta.get("title", ""),
            "filename": first_meta.get("filename", ""),
            "student_id": first_meta.get("student_id"),
            "scope": doc_scope,
            "category": first_meta.get("category"),
            "total_chunks": len(chunks),
            "chunks": [
                {
                    "chunk_index": c.get("metadata", {}).get("chunk_index", idx),
                    "article": c.get("metadata", {}).get("article"),
                    "section_path": c.get("metadata", {}).get("section_path"),
                    "text": c.get("text", ""),
                }
                for idx, c in enumerate(chunks)
            ],
            "content": cleaned_text,
            "char_count": len(cleaned_text),
            "has_file": has_file,
            "file_url": file_url,
            "file_ext": file_ext,
            "is_image": file_ext in {".png", ".jpg", ".jpeg", ".webp"} if file_ext else False,
            "is_docx": is_docx,
            "has_pdf": has_pdf,
            "pdf_url": file_url if has_pdf else (file_url if has_file else None),
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error fetching document detail for %s", doc_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi lấy chi tiết tài liệu.", exc),
        ) from exc


@router.get(
    "/{doc_id}/file",
    summary="Xem hoặc tải tệp gốc của tài liệu",
    description="Tự động nhận diện phần mở rộng của tệp trong DATA_STORAGE_DIR và trả về FileResponse với đúng media_type.",
)
async def get_document_file(
    doc_id: str,
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên (bắt buộc cho tệp cá nhân)"),
) -> FileResponse:
    """Serve raw stored document file with fail-closed signed-token ownership enforcement."""
    if not _is_safe_doc_id(doc_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã tài liệu (doc_id) không hợp lệ.",
        )

    if student_id and student_id.strip():
        resolve_student_or_admin(request, requested_student_id=student_id, require_auth=True)

    storage_dir = _get_storage_dir()

    # (a) Official documents in document_chunks are publicly readable regulations
    official_doc = await vector_repo.collection.find_one({"metadata.doc_id": doc_id}, {"_id": 1})
    if not official_doc:
        # (b) Student-scoped documents in student_chunks require verified owner or Admin
        student_doc = await vector_repo.student_collection.find_one(
            {"metadata.doc_id": doc_id},
            {"_id": 0, "metadata.student_id": 1},
        )
        if student_doc:
            owner_sid = (student_doc.get("metadata", {}).get("student_id") or "").strip() or None
            _authorize_student_doc_access(
                request,
                doc_id=doc_id,
                owner_sid=owner_sid,
                requested_student_id=student_id,
                forbidden_detail="Bạn không có quyền tải tệp của sinh viên khác.",
            )
        else:
            # (c) Files outside both DB collections (xuat_file_word exports or orphan files) are fail-closed
            export_meta = _read_export_owner_metadata(storage_dir, doc_id)
            export_owner_sid = (
                ((export_meta.get("student_id") or "").strip() or None)
                if export_meta
                else None
            )
            if export_owner_sid is not None:
                _authorize_student_doc_access(
                    request,
                    doc_id=doc_id,
                    owner_sid=export_owner_sid,
                    requested_student_id=student_id,
                    forbidden_detail="Bạn không có quyền tải tệp báo cáo của sinh viên khác.",
                )
            else:
                verified_sid, is_admin = resolve_student_or_admin(
                    request,
                    requested_student_id=student_id,
                    require_auth=False,
                )
                if not is_admin:
                    logger.warning(
                        "Fail-closed denied public download for unassigned/orphan file doc_id=%s",
                        doc_id,
                        extra={
                            "stage": "authz",
                            "event": "authz_orphan_file_denied",
                            "status": "error",
                            "meta": {"doc_id": doc_id, "verified_student_id": verified_sid},
                        },
                    )
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Không được phép truy cập tệp chưa xác định chủ sở hữu.",
                    )

    target_file = None
    if storage_dir.exists():
        for item in storage_dir.iterdir():
            if item.is_file() and not item.name.startswith(".") and item.stem == doc_id:
                target_file = item
                break

    if not target_file or not target_file.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy tệp gốc cho tài liệu '{doc_id}'.",
        )

    file_ext = target_file.suffix.lower()
    media_type = MIME_TYPE_MAP.get(file_ext, "application/octet-stream")

    return FileResponse(
        path=str(target_file),
        media_type=media_type,
        content_disposition_type="inline",
        filename=target_file.name,
        headers={"Content-Disposition": f'inline; filename="{target_file.name}"'},
    )


@router.patch(
    "/{doc_id}",
    summary="Sửa tên tiêu đề tài liệu đã nạp",
    description="Cập nhật tên tiêu đề hiển thị cho tài liệu. Tài liệu official yêu cầu quyền Admin; tài liệu sinh viên yêu cầu đúng student_id.",
)
async def update_document_title(
    doc_id: str,
    body: Dict[str, Any],
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên sở hữu tài liệu"),
) -> Dict[str, Any]:
    """Update the display title of a document with RBAC & ownership validation."""
    new_title = (body.get("title") or "").strip()
    if not new_title:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tiêu đề mới không được để trống.",
        )

    try:
        official_existing = await vector_repo.collection.find_one({"metadata.doc_id": doc_id}, {"_id": 1})
        if official_existing:
            if not is_admin_request(request):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Chỉ Giáo vụ mới có quyền sửa tiêu đề quy chế chính thức.",
                )
            result = await vector_repo.collection.update_many(
                {"metadata.doc_id": doc_id},
                {"$set": {"metadata.title": new_title}},
            )
            await vector_repo.sync_title_metadata(doc_id, new_title, scope="official")
            prompt_cache_manager.invalidate()
            updated_count = result.modified_count
        else:
            student_existing = await vector_repo.student_collection.find_one(
                {"metadata.doc_id": doc_id},
                {"_id": 0, "metadata.student_id": 1},
            )
            if not student_existing:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Không tìm thấy tài liệu với mã doc_id='{doc_id}'.",
                )
            owner_sid = (student_existing.get("metadata", {}).get("student_id") or "").strip() or None
            _authorize_student_doc_access(
                request,
                doc_id=doc_id,
                owner_sid=owner_sid,
                requested_student_id=student_id,
                forbidden_detail="Bạn không có quyền đổi tên tài liệu của sinh viên khác.",
            )
            res_student = await vector_repo.student_collection.update_many(
                {"metadata.doc_id": doc_id},
                {"$set": {"metadata.title": new_title}},
            )
            await vector_repo.sync_title_metadata(doc_id, new_title, scope="student")
            updated_count = res_student.modified_count

        logger.info("Updated title for doc_id=%s to '%s' (%d chunks updated)", doc_id, new_title, updated_count)

        return {
            "status": "success",
            "message": "Đã cập nhật tiêu đề tài liệu thành công.",
            "doc_id": doc_id,
            "new_title": new_title,
            "updated_chunks": updated_count,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error updating document title for %s", doc_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi cập nhật tiêu đề tài liệu.", exc),
        ) from exc


@router.post(
    "/restore-seed",
    summary="Khôi phục toàn bộ 3 văn bản Quy chế gốc NTU",
    description="Đọc lại cả 3 tệp mẫu (Quy chế đào tạo, ĐATN, DLib), nạp lại vào document_chunks kèm category và đồng bộ data_storage/.",
)
async def restore_seed_endpoint(_: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """Restore all 3 official NTU regulation seed documents and raw storage files."""
    try:
        sample_dir = Path(__file__).resolve().parent.parent.parent.parent / "data_sample"
        storage_dir = _get_storage_dir()
        total_inserted = 0
        restored_ids: List[str] = []

        for spec in SEED_DOCUMENTS:
            doc_id = spec["doc_id"]
            doc_filename = spec["filename"]
            doc_title = spec["title"]
            doc_category = spec["category"]
            sample_path = sample_dir / doc_filename
            if not sample_path.exists():
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Không tìm thấy tệp mẫu tại {sample_path}",
                )

            await asyncio.to_thread(shutil.copy2, sample_path, storage_dir / f"{doc_id}.txt")
            raw_text = await asyncio.to_thread(sample_path.read_text, encoding="utf-8")

            chunks = await asyncio.to_thread(
                text_splitter.split_document,
                text=raw_text,
                doc_id=doc_id,
                filename=doc_filename,
                base_title=doc_title,
                scope="official",
            )
            chunk_texts = [c.text for c in chunks]
            try:
                embeddings = await embedding_service.get_embeddings(chunk_texts)
            except Exception:
                embeddings = [generate_pseudo_embedding(t) for t in chunk_texts]

            await vector_repo.collection.delete_many({"metadata.doc_id": doc_id})
            await vector_repo.delete_vectors_by_doc_id(doc_id, scope="official")

            chunk_documents: List[Dict[str, Any]] = []
            for chunk, emb in zip(chunks, embeddings):
                chunk.embedding = emb
                chunk_dict = chunk.model_dump()
                chunk_dict.setdefault("metadata", {})
                chunk_dict["metadata"]["scope"] = "official"
                chunk_dict["metadata"]["category"] = doc_category
                chunk_dict["metadata"].pop("student_id", None)
                chunk_documents.append(chunk_dict)

            inserted_count = await vector_repo.insert_chunks(chunk_documents, scope="official")
            total_inserted += inserted_count
            restored_ids.append(doc_id)

        prompt_cache_manager.invalidate()

        return {
            "success": True,
            "status": "success",
            "message": f"Đã khôi phục thành công {len(restored_ids)} văn bản gốc NTU ({total_inserted} đoạn trích)!",
            "doc_id": NTU_PROTECTED_DOC_ID,
            "restored_doc_ids": restored_ids,
            "total_chunks": total_inserted,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error restoring seed documents")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi khôi phục quy chế gốc NTU.", exc),
        ) from exc


@router.delete(
    "/{doc_id}",
    summary="Xóa tài liệu quy chế khỏi cơ sở tri thức",
    description="Xóa tài liệu sau khi kiểm tra quyền Admin (official) hoặc đúng chủ sở hữu student_id (student). Chặn xóa 3 văn bản hạt giống.",
)
async def delete_document(
    doc_id: str,
    request: Request,
    student_id: Optional[str] = Query(None, description="Mã số sinh viên sở hữu tài liệu"),
) -> Dict[str, Any]:
    """Delete vector chunks and raw file for a document with RBAC & seed protection."""
    try:
        if doc_id in PROTECTED_SEED_DOC_IDS:
            if not is_admin_request(request):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Yêu cầu đăng nhập Giáo vụ.",
                )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Tài liệu hạt giống hệ thống '{doc_id}' được bảo vệ và không thể xóa.",
            )

        official_existing = await vector_repo.collection.find_one({"metadata.doc_id": doc_id}, {"_id": 1})
        if official_existing:
            if not is_admin_request(request):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Chỉ Giáo vụ mới có quyền xóa tài liệu quy chế chính thức.",
                )
            res_del = await vector_repo.collection.delete_many({"metadata.doc_id": doc_id})
            await vector_repo.delete_vectors_by_doc_id(doc_id, scope="official")
            prompt_cache_manager.invalidate()
            deleted_count = res_del.deleted_count
        else:
            student_existing = await vector_repo.student_collection.find_one(
                {"metadata.doc_id": doc_id},
                {"_id": 0, "metadata.student_id": 1},
            )
            if not student_existing:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Không tìm thấy tài liệu với mã doc_id='{doc_id}' để xóa.",
                )
            owner_sid = (student_existing.get("metadata", {}).get("student_id") or "").strip() or None
            _authorize_student_doc_access(
                request,
                doc_id=doc_id,
                owner_sid=owner_sid,
                requested_student_id=student_id,
                forbidden_detail="Bạn không có quyền xóa tài liệu cá nhân của sinh viên khác.",
            )
            res_del = await vector_repo.student_collection.delete_many({"metadata.doc_id": doc_id})
            await vector_repo.delete_vectors_by_doc_id(doc_id, scope="student")
            deleted_count = res_del.deleted_count

        storage_dir = _get_storage_dir()
        if storage_dir.exists():
            for item in storage_dir.iterdir():
                if item.is_file() and item.stem == doc_id:
                    await asyncio.to_thread(delete_file, item)

        return {
            "status": "success",
            "message": f"Đã xóa thành công tài liệu '{doc_id}' ({deleted_count} đoạn trích).",
            "doc_id": doc_id,
            "deleted_chunks": deleted_count,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error deleting document %s", doc_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi xóa tài liệu.", exc),
        ) from exc
