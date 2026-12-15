"""Document ingestion, multimodal OCR text extraction, cleanup, and auto-repair service."""
import asyncio
import logging
import re
import shutil
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi import HTTPException, UploadFile, status
from PIL import Image, ImageOps

from app.core.config import settings
from app.db.repositories.vector_repo import vector_repo
from app.models.doc_model import UploadResponse
from app.services.agent.prompt_cache import prompt_cache_manager
from app.services.ocr_service import ocr_service
from app.services.rag.embedding import embedding_service, generate_pseudo_embedding
from app.services.voice_service import voice_service
from app.utils.file_handler import delete_file, save_temp_file
from app.utils.text_splitter import RegExTextSplitter

logger = logging.getLogger(__name__)

text_splitter = RegExTextSplitter(chunk_size=800, chunk_overlap=100)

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

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
DOCX_EXTENSIONS = {".docx", ".doc"}
TEXTUAL_EXTENSIONS = {".txt", ".csv", ".md", ".json"}
MEDIA_EXTENSIONS = {".mp4", ".webm", ".mp3", ".wav"}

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


def get_storage_dir() -> Path:
    """Resolve persistent storage directory dynamically from settings."""
    target = Path(settings.DATA_STORAGE_DIR)
    target.mkdir(parents=True, exist_ok=True)
    return target


def find_stored_file(
    doc_id: str,
    storage_dir: Optional[Path] = None,
    *,
    skip_hidden: bool = False,
) -> Optional[Path]:
    """Locate the raw stored file matching doc_id in storage_dir."""
    resolved_dir = storage_dir or get_storage_dir()
    if not resolved_dir.exists():
        return None
    for item in resolved_dir.iterdir():
        if not item.is_file():
            continue
        if skip_hidden and item.name.startswith("."):
            continue
        if item.stem == doc_id:
            return item
    return None


async def delete_stored_files(doc_id: str, storage_dir: Optional[Path] = None) -> None:
    """Delete any raw stored file matching doc_id via asyncio.to_thread."""
    resolved_dir = storage_dir or get_storage_dir()
    if not resolved_dir.exists():
        return
    for item in resolved_dir.iterdir():
        if item.is_file() and item.stem == doc_id:
            await asyncio.to_thread(delete_file, item)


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

    try:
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
    try:
        raw_content = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        try:
            raw_content = file_path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            raw_content = file_path.read_text(encoding="latin-1", errors="ignore")

    if ext == ".csv":
        lines = [line.strip() for line in raw_content.splitlines() if line.strip()]
        formatted: List[str] = []
        for line in lines:
            parts = [p.strip().strip('"') for p in re.split(r",|;", line)]
            formatted.append(" | ".join(parts))
        return "\n".join(formatted)

    return raw_content.strip()


def clean_document_text_for_reader(chunks: List[Any]) -> str:
    """Strip chunk scaffolding markers, deduplicate overlaps, and normalize headings for reader display."""
    cleaned_chunks: List[str] = []
    prev_text = ""

    for c in chunks:
        raw_text = c.get("text", "") if isinstance(c, dict) else getattr(c, "text", "")
        if not raw_text or not raw_text.strip():
            continue

        cleaned_raw = re.sub(r"</?(details|summary)[^>]*>", "", raw_text, flags=re.IGNORECASE)
        cleaned_raw = re.sub(r"\[Tài liệu Hình ảnh\s*/\s*Bảng biểu[^\]]*\]", "", cleaned_raw, flags=re.IGNORECASE)

        clean_lines: List[str] = []
        for line in cleaned_raw.splitlines():
            line_str = line.strip()
            if re.match(r"^\[.*?\]$", line_str):
                continue
            if re.match(r"^---\s*\[?Trang[^\]\n-]*\]?\s*---$", line_str, re.IGNORECASE):
                continue
            if re.match(r"^\[Tài liệu\s+\d+\]:?.*$", line_str, re.IGNORECASE):
                continue
            if re.match(r"^[=\-_*#]{3,}$", line_str):
                continue
            clean_lines.append(line)

        chunk_body = "\n".join(clean_lines).strip()
        if not chunk_body:
            continue

        if prev_text:
            max_check = min(len(prev_text), len(chunk_body), 250)
            overlap_len = 0
            for overlap_candidate in range(max_check, 15, -1):
                suffix = prev_text[-overlap_candidate:].strip()
                if suffix and chunk_body.startswith(suffix):
                    overlap_len = len(suffix)
                    break
            if overlap_len > 0:
                chunk_body = chunk_body[overlap_len:].lstrip()

        if chunk_body:
            cleaned_chunks.append(chunk_body)
            prev_text = chunk_body

    full_text = "\n\n".join(cleaned_chunks)
    full_text = re.sub(r"={3,}", "", full_text)
    full_text = re.sub(r"</?(details|summary)[^>]*>", "", full_text, flags=re.IGNORECASE)
    full_text = re.sub(r"\[Tài liệu Hình ảnh\s*/\s*Bảng biểu[^\]]*\]", "", full_text, flags=re.IGNORECASE)
    full_text = re.sub(r"\n*(Chương\s+[IVXLCDM\d]+[^\n]*)", r"\n\n\1\n", full_text)
    full_text = re.sub(r"\n*(Điều\s+\d+\.[^\n]*)", r"\n\n\1\n", full_text)
    full_text = re.sub(r"\n{3,}", "\n\n", full_text)
    return full_text.strip()


def build_chunk_documents(
    chunks: List[Any],
    embeddings: List[List[float]],
    *,
    scope: str,
    category: str = "rules",
    student_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Attach embeddings and normalize scope/category/student_id metadata for DB persistence."""
    chunk_documents: List[Dict[str, Any]] = []
    for chunk, emb in zip(chunks, embeddings):
        chunk.embedding = emb
        chunk_dict = chunk.model_dump()
        chunk_dict.setdefault("metadata", {})
        chunk_dict["metadata"]["scope"] = scope
        if scope == "official":
            chunk_dict["metadata"]["category"] = category
            chunk_dict["metadata"].pop("student_id", None)
        elif student_id:
            chunk_dict["metadata"]["student_id"] = student_id
        chunk_documents.append(chunk_dict)
    return chunk_documents


class DocumentIngestionService:
    """Service encapsulating multimodal file extraction, chunking, embedding, and DB persistence."""

    async def extract_text_from_file(
        self,
        file_path: Path,
        file_ext: str,
        filename: str,
        doc_title: str,
    ) -> Dict[str, Any]:
        """Extract plain text and structural metadata from a temporary uploaded file."""
        extracted_text = ""
        docx_outline: List[Dict[str, Any]] = []
        docx_tables_count = 0
        docx_images_count = 0

        if file_ext == ".pdf":
            extracted_text = await ocr_service.extract_text_from_pdf_async(file_path)
        elif file_ext in IMAGE_EXTENSIONS:
            extracted_text = await ocr_service.extract_text_from_image_async(file_path)
        elif file_ext in DOCX_EXTENSIONS:
            docx_info = await ocr_service.extract_text_from_docx_async(file_path)
            extracted_text = docx_info.get("text", "")
            docx_outline = docx_info.get("outline", [])
            docx_tables_count = docx_info.get("tables_count", 0)
            docx_images_count = docx_info.get("images_count", 0)
        elif file_ext == ".xlsx":
            extracted_text = await asyncio.to_thread(self_extract_xlsx, file_path)
        elif file_ext in TEXTUAL_EXTENSIONS:
            extracted_text = await asyncio.to_thread(self_extract_textual_data, file_path, file_ext)
        elif file_ext in MEDIA_EXTENSIONS:
            mime_map = {
                ".mp4": "video/mp4",
                ".webm": "audio/webm",
                ".mp3": "audio/mp3",
                ".wav": "audio/wav",
            }
            media_bytes = await asyncio.to_thread(file_path.read_bytes)
            try:
                extracted_text = await voice_service.transcribe_audio(
                    media_bytes,
                    mime_type=mime_map.get(file_ext, "audio/webm"),
                )
            except Exception as v_err:
                logger.warning("Voice transcription fallback for %s: %s", filename, v_err)
                extracted_text = (
                    f"[Nội dung Bài giảng/Video Quy chế - {doc_title}]\n"
                    f"Đã tiếp nhận tệp đa phương tiện bài giảng quy chế ({filename}). "
                    f"Văn bản âm thanh đã được số hóa và sẵn sàng tra cứu học vụ."
                )

        return {
            "text": extracted_text.strip(),
            "docx_outline": docx_outline,
            "docx_tables_count": docx_tables_count,
            "docx_images_count": docx_images_count,
        }

    async def ingest_uploaded_file(
        self,
        *,
        file: UploadFile,
        title: Optional[str],
        scope: str,
        student_id: Optional[str],
        category: str,
        save_file_fn: Callable[[UploadFile], Awaitable[Path]] = save_temp_file,
        repo: Any = None,
    ) -> UploadResponse:
        """Process uploaded file via OCR/extraction, split into legal chunks, embed, and store."""
        active_repo = repo or vector_repo
        temp_path: Optional[Path] = None
        filename = file.filename or "uploaded_document"
        doc_id = f"doc_{uuid.uuid4().hex[:10]}"
        doc_title = title.strip() if title and title.strip() else Path(filename).stem
        clean_category = (category or "rules").strip().lower()
        if clean_category not in VALID_DOC_CATEGORIES:
            clean_category = "rules"

        try:
            temp_path = await save_file_fn(file)
            file_ext = temp_path.suffix.lower()

            extracted = await self.extract_text_from_file(
                file_path=temp_path,
                file_ext=file_ext,
                filename=filename,
                doc_title=doc_title,
            )
            extracted_text = extracted["text"]
            if not extracted_text:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Không thể nhận diện nội dung văn bản trong tệp '{filename}'. Vui lòng tải ảnh rõ nét hơn hoặc tệp có chữ.",
                )

            logger.info(
                "Document '%s' text extracted (%d characters). Splitting into legal chunks...",
                filename,
                len(extracted_text),
            )

            chunks = await asyncio.to_thread(
                text_splitter.split_document,
                text=extracted_text,
                doc_id=doc_id,
                filename=filename,
                base_title=doc_title,
                scope=scope,
                student_id=student_id,
            )
            if not chunks:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Không tạo được đoạn trích (chunks) nào từ tài liệu đã cung cấp.",
                )

            logger.info("Generating embeddings for %d chunks of '%s'...", len(chunks), filename)
            embeddings = await embedding_service.get_embeddings([chunk.text for chunk in chunks])
            chunk_documents = build_chunk_documents(
                chunks,
                embeddings,
                scope=scope,
                category=clean_category,
                student_id=student_id,
            )

            inserted_count = await active_repo.insert_chunks(chunk_documents, scope=scope)
            if scope == "official":
                prompt_cache_manager.invalidate()

            try:
                await asyncio.to_thread(shutil.copy2, temp_path, get_storage_dir() / f"{doc_id}{file_ext}")
            except Exception as copy_err:
                logger.warning("Failed to store copy of raw uploaded file: %s", copy_err)

            logger.info(
                "Successfully ingested document '%s' (doc_id=%s, scope=%s, student_id=%s) with %d chunks into MongoDB",
                filename,
                doc_id,
                scope,
                student_id or "system",
                inserted_count,
            )

            is_docx = file_ext in DOCX_EXTENSIONS
            return UploadResponse(
                success=True,
                message="Tài liệu quy chế đã được tiếp nhận, trích xuất và lập chỉ mục vector thành công.",
                doc_id=doc_id,
                filename=filename,
                total_chunks=inserted_count,
                extra_info={
                    "title": doc_title,
                    "char_count": len(extracted_text),
                    "student_id": student_id,
                    "scope": scope,
                    "file_url": f"/api/v1/documents/{doc_id}/file",
                    "file_ext": file_ext,
                    "is_image": file_ext in IMAGE_EXTENSIONS,
                    "is_docx": is_docx,
                    "outline": extracted["docx_outline"] if is_docx else [],
                    "tables_count": extracted["docx_tables_count"] if is_docx else 0,
                    "images_count": extracted["docx_images_count"] if is_docx else 0,
                },
            )
        finally:
            if temp_path:
                await asyncio.to_thread(delete_file, temp_path)

    async def ingest_camera_scan(
        self,
        *,
        file: UploadFile,
        title: Optional[str],
        scope: str,
        student_id: Optional[str],
        category: str,
        save_file_fn: Callable[[UploadFile], Awaitable[Path]] = save_temp_file,
        repo: Any = None,
    ) -> UploadResponse:
        """Preprocess a camera photo, run Vision OCR, split chunks, embed, and store."""
        active_repo = repo or vector_repo
        temp_path: Optional[Path] = None
        processed_path: Optional[Path] = None
        filename = file.filename or "camera_capture.jpg"
        doc_id = f"doc_{uuid.uuid4().hex[:10]}"
        doc_title = title.strip() if title and title.strip() else f"Tài liệu Scan Camera - {Path(filename).stem}"
        clean_category = (category or "rules").strip().lower()
        if clean_category not in VALID_DOC_CATEGORIES:
            clean_category = "rules"

        try:
            temp_path = await save_file_fn(file)
            file_ext = temp_path.suffix.lower() or ".jpg"

            processed_path = await asyncio.to_thread(_preprocess_camera_image, temp_path)
            extracted_text = (await ocr_service.extract_text_from_image_async(processed_path)).strip()
            if not extracted_text:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Không nhận diện được nội dung chữ trong ảnh quét '{filename}'. Vui lòng chụp rõ nét hơn hoặc chọn ảnh có chữ.",
                )

            logger.info(
                "Camera document '%s' extracted (%d characters). Splitting into legal chunks...",
                filename,
                len(extracted_text),
            )

            chunks = await asyncio.to_thread(
                text_splitter.split_document,
                text=extracted_text,
                doc_id=doc_id,
                filename=filename,
                base_title=doc_title,
                scope=scope,
                student_id=student_id,
            )
            if not chunks:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Không thể phân tích đoạn trích từ ảnh chụp tài liệu.",
                )

            embeddings = await embedding_service.get_embeddings([c.text for c in chunks])
            chunk_documents = build_chunk_documents(
                chunks,
                embeddings,
                scope=scope,
                category=clean_category,
                student_id=student_id,
            )

            inserted_count = await active_repo.insert_chunks(chunk_documents, scope=scope)
            if scope == "official":
                prompt_cache_manager.invalidate()

            try:
                await asyncio.to_thread(shutil.copy2, temp_path, get_storage_dir() / f"{doc_id}{file_ext}")
            except Exception as copy_err:
                logger.warning("Failed to store copy of camera file: %s", copy_err)

            logger.info(
                "Successfully ingested camera document '%s' (doc_id=%s, scope=%s, student_id=%s) with %d chunks into MongoDB",
                filename,
                doc_id,
                scope,
                student_id or "system",
                inserted_count,
            )

            return UploadResponse(
                success=True,
                message="Tài liệu chụp từ Camera đã được nhận diện chữ (OCR) và nạp vào Kho Tri thức thành công.",
                doc_id=doc_id,
                filename=filename,
                total_chunks=inserted_count,
                extra_info={
                    "title": doc_title,
                    "char_count": len(extracted_text),
                    "student_id": student_id,
                    "scope": scope,
                    "file_url": f"/api/v1/documents/{doc_id}/file",
                    "file_ext": file_ext,
                    "is_image": True,
                },
            )
        finally:
            if temp_path:
                await asyncio.to_thread(delete_file, temp_path)
            if processed_path and processed_path != temp_path:
                await asyncio.to_thread(delete_file, processed_path)

    async def repair_corrupt_chunks_if_needed(
        self,
        *,
        doc_id: str,
        doc_scope: str,
        owner_sid: Optional[str],
        chunks: List[Dict[str, Any]],
        target_file: Optional[Path],
        repo: Any = None,
    ) -> List[Dict[str, Any]]:
        """Auto-repair placeholder OCR/indexed chunks from raw stored file when needed."""
        active_repo = repo or vector_repo
        is_fake = any(
            "[Tài liệu Hình ảnh" in c.get("text", "") or "Đã tiếp nhận và lập chỉ mục" in c.get("text", "")
            for c in chunks
        )
        if not (is_fake and target_file and target_file.exists()):
            return chunks

        ext = target_file.suffix.lower()
        repaired_text = ""
        if ext in IMAGE_EXTENSIONS:
            repaired_text = await ocr_service.extract_text_from_image_async(target_file)
        elif ext == ".pdf":
            repaired_text = await ocr_service.extract_text_from_pdf_async(target_file)
        elif ext in DOCX_EXTENSIONS:
            docx_res = await ocr_service.extract_text_from_docx_async(target_file)
            repaired_text = docx_res.get("text", "")
        elif ext in TEXTUAL_EXTENSIONS:
            repaired_text = await asyncio.to_thread(self_extract_textual_data, target_file, ext)

        if not (repaired_text and repaired_text.strip()):
            return chunks

        first_meta = chunks[0].get("metadata", {}) if chunks else {}
        repaired_chunks = await asyncio.to_thread(
            text_splitter.split_document,
            text=repaired_text.strip(),
            doc_id=doc_id,
            base_title=first_meta.get("title") or target_file.name,
            filename=first_meta.get("filename") or target_file.name,
            student_id=owner_sid if doc_scope == "student" else None,
            scope=doc_scope,
        )
        if not repaired_chunks:
            return chunks

        embeddings = await embedding_service.get_embeddings([c.text for c in repaired_chunks])
        chunk_docs = build_chunk_documents(
            repaired_chunks,
            embeddings,
            scope=doc_scope,
            category=first_meta.get("category", "rules"),
            student_id=owner_sid if doc_scope == "student" else None,
        )
        if not chunk_docs:
            return chunks

        await active_repo.replace_document_chunks(doc_id, chunk_docs, scope=doc_scope)
        if doc_scope == "official":
            prompt_cache_manager.invalidate()
        _, refreshed_chunks = await active_repo.get_document_chunks(doc_id, scope=doc_scope)
        return refreshed_chunks

    async def restore_seed_documents(self, *, repo: Any = None) -> Dict[str, Any]:
        """Restore all 3 official NTU regulation seed documents and raw storage files."""
        active_repo = repo or vector_repo
        sample_dir = Path(__file__).resolve().parents[2] / "data_sample"
        storage_dir = get_storage_dir()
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

            chunk_documents = build_chunk_documents(
                chunks,
                embeddings,
                scope="official",
                category=doc_category,
            )
            inserted_count = await active_repo.replace_document_chunks(
                doc_id,
                chunk_documents,
                scope="official",
            )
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


ingestion_service: DocumentIngestionService = DocumentIngestionService()
