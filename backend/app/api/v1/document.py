"""Document management API endpoints for ingesting, listing, and removing regulation documents.

Access Control:
- NTU system seed documents (PROTECTED_SEED_DOC_IDS) are read-only and cannot be deleted.
- Student-uploaded documents are tagged with student_id and support View/Rename/Delete.
"""
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse

from app.core.security import is_admin_request, require_admin, resolve_student_or_admin, safe_error_detail
from app.db.repositories.vector_repo import vector_repo
from app.models.doc_model import UploadResponse
from app.services.agent.prompt_cache import prompt_cache_manager
from app.services.ingestion_service import (
    IMAGE_EXTENSIONS,
    MIME_TYPE_MAP,
    NTU_PROTECTED_DOC_ID,
    NTU_PROTECTED_FILENAME,
    PROTECTED_SEED_DOC_IDS,
    SEED_DOCUMENTS,
    VALID_DOC_CATEGORIES,
    _preprocess_camera_image,
    clean_document_text_for_reader,
    delete_stored_files,
    find_stored_file,
    get_storage_dir,
    ingestion_service,
    self_extract_textual_data,
    self_extract_xlsx,
    text_splitter,
)
from app.utils.file_handler import is_allowed_file, save_temp_file

logger = logging.getLogger(__name__)
router = APIRouter()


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

    clean_scope, clean_student_id = _resolve_upload_scope_and_student(
        request,
        scope=scope,
        student_id=student_id,
        official_denied_msg="Chỉ Giáo vụ mới có quyền tải lên tài liệu quy chế chính thức.",
    )

    try:
        return await ingestion_service.ingest_uploaded_file(
            file=file,
            title=title,
            scope=clean_scope,
            student_id=clean_student_id,
            category=category or "rules",
            save_file_fn=save_temp_file,
            repo=vector_repo,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to process document upload")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Quá trình xử lý tài liệu thất bại.", exc),
        ) from exc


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
    if file_ext not in IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Định dạng ảnh '{file_ext}' không được hỗ trợ. Chấp nhận: .png, .jpg, .jpeg, .webp.",
        )

    clean_scope, clean_student_id = _resolve_upload_scope_and_student(
        request,
        scope=scope,
        student_id=student_id,
        official_denied_msg="Chỉ Giáo vụ mới có quyền quét nạp tài liệu quy chế chính thức.",
    )

    try:
        return await ingestion_service.ingest_camera_scan(
            file=file,
            title=title,
            scope=clean_scope,
            student_id=clean_student_id,
            category=category or "rules",
            save_file_fn=save_temp_file,
            repo=vector_repo,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to process camera scan")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Quá trình quét và xử lý ảnh chụp thất bại.", exc),
        ) from exc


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
            documents = await vector_repo.list_official_documents(limit=200)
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
            documents = await vector_repo.list_documents(
                scope="student" if scope == "student" else "all",
                student_id=effective_sid,
                limit=200,
            )
            return _tag_document_flags(documents)

        documents = await vector_repo.list_official_documents(limit=200)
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
        docs = await vector_repo.list_student_documents(student_id=effective_sid, limit=200)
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

        doc_scope, chunks = await vector_repo.get_document_chunks(doc_id)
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

        storage_dir = get_storage_dir()
        target_file = find_stored_file(doc_id, storage_dir)
        chunks = await ingestion_service.repair_corrupt_chunks_if_needed(
            doc_id=doc_id,
            doc_scope=doc_scope,
            owner_sid=owner_sid,
            chunks=chunks,
            target_file=target_file,
            repo=vector_repo,
        )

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
            "is_image": file_ext in IMAGE_EXTENSIONS if file_ext else False,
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

    storage_dir = get_storage_dir()
    doc_scope, owner_sid = await vector_repo.find_document_scope_and_owner(doc_id)

    if doc_scope == "student":
        _authorize_student_doc_access(
            request,
            doc_id=doc_id,
            owner_sid=owner_sid,
            requested_student_id=student_id,
            forbidden_detail="Bạn không có quyền tải tệp của sinh viên khác.",
        )
    elif doc_scope is None:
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

    target_file = find_stored_file(doc_id, storage_dir, skip_hidden=True)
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
        doc_scope, owner_sid = await vector_repo.find_document_scope_and_owner(doc_id)
        if doc_scope is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy tài liệu với mã doc_id='{doc_id}'.",
            )

        if doc_scope == "official":
            if not is_admin_request(request):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Chỉ Giáo vụ mới có quyền sửa tiêu đề quy chế chính thức.",
                )
            updated_count = await vector_repo.update_document_title(doc_id, new_title, scope="official")
            prompt_cache_manager.invalidate()
        else:
            _authorize_student_doc_access(
                request,
                doc_id=doc_id,
                owner_sid=owner_sid,
                requested_student_id=student_id,
                forbidden_detail="Bạn không có quyền đổi tên tài liệu của sinh viên khác.",
            )
            updated_count = await vector_repo.update_document_title(doc_id, new_title, scope="student")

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
        return await ingestion_service.restore_seed_documents(repo=vector_repo)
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

        doc_scope, owner_sid = await vector_repo.find_document_scope_and_owner(doc_id)
        if doc_scope is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy tài liệu với mã doc_id='{doc_id}' để xóa.",
            )

        if doc_scope == "official":
            if not is_admin_request(request):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Chỉ Giáo vụ mới có quyền xóa tài liệu quy chế chính thức.",
                )
            deleted_count = await vector_repo.delete_document_by_scope(doc_id, scope="official")
            prompt_cache_manager.invalidate()
        else:
            _authorize_student_doc_access(
                request,
                doc_id=doc_id,
                owner_sid=owner_sid,
                requested_student_id=student_id,
                forbidden_detail="Bạn không có quyền xóa tài liệu cá nhân của sinh viên khác.",
            )
            deleted_count = await vector_repo.delete_document_by_scope(doc_id, scope="student")

        await delete_stored_files(doc_id)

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


__all__ = [
    "MIME_TYPE_MAP",
    "NTU_PROTECTED_DOC_ID",
    "NTU_PROTECTED_FILENAME",
    "PROTECTED_SEED_DOC_IDS",
    "SEED_DOCUMENTS",
    "VALID_DOC_CATEGORIES",
    "_authorize_student_doc_access",
    "_is_safe_doc_id",
    "_preprocess_camera_image",
    "_read_export_owner_metadata",
    "_resolve_upload_scope_and_student",
    "_tag_document_flags",
    "clean_document_text_for_reader",
    "delete_document",
    "get_document_detail",
    "get_document_file",
    "list_documents",
    "list_student_documents",
    "restore_seed_endpoint",
    "router",
    "save_temp_file",
    "scan_camera_document",
    "self_extract_textual_data",
    "self_extract_xlsx",
    "text_splitter",
    "update_document_title",
    "upload_document",
    "vector_repo",
]
