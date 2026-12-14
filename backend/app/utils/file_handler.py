"""File handling utility for saving, validating, storing, and cleaning up uploaded files.

Supports ephemeral file buffering in backend/data_temp/ and permanent master storage
in data_storage/ with comprehensive multimodal extension checking:
.pdf, .docx, .doc, .xlsx, .csv, .txt, .md, .png, .jpg, .jpeg, .webp, .mp3, .wav, .mp4, .webm.
"""
import asyncio
import logging
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Optional, Set, Union
from fastapi import HTTPException, UploadFile, status
from app.core.config import settings
from app.core.security import MAX_FILE_SIZE_BYTES

logger = logging.getLogger(__name__)

# Base project paths
BASE_DIR = Path(__file__).resolve().parent.parent.parent
TEMP_DATA_DIR = getattr(settings, "UPLOAD_DIR", (BASE_DIR / "data_temp").resolve())
DATA_STORAGE_DIR = getattr(settings, "DATA_STORAGE_DIR", (BASE_DIR.parent / "data_storage").resolve())

# Multimodal format extensions approved for ingestion and preview
ALLOWED_EXTENSIONS: Set[str] = {
    ".pdf", ".docx", ".doc", ".xlsx", ".csv", ".txt", ".md", ".json",
    ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".webm", ".mp3", ".wav"
}


def ensure_temp_dir() -> Path:
    """Ensure the temporary data storage directory exists on disk."""
    target_dir = Path(getattr(settings, "UPLOAD_DIR", TEMP_DATA_DIR))
    target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def ensure_storage_dir() -> Path:
    """Ensure the permanent master document storage directory exists on disk."""
    target_dir = Path(getattr(settings, "DATA_STORAGE_DIR", DATA_STORAGE_DIR))
    target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def sanitize_filename(filename: str) -> str:
    """Sanitize the incoming filename to prevent directory traversal and injection attacks.

    Args:
        filename: Raw incoming filename.

    Returns:
        str: Safe, sanitized filename.
    """
    if not filename:
        return "unnamed_document"
    clean_name = os.path.basename(filename.strip())
    # Remove null bytes and path indicators
    clean_name = re.sub(r"[\x00-\x1f\x7f]", "", clean_name)
    clean_name = clean_name.replace("..", "").replace("/", "").replace("\\", "")
    # Keep safe alphanumeric characters, vietnamese text, dots, underscores, dashes
    clean_name = re.sub(r"[^\w\s\.-]", "_", clean_name).strip()
    return clean_name or "uploaded_document"


def is_allowed_file(filename: str) -> bool:
    """Check if the filename has an approved multimodal extension.

    Args:
        filename: Target filename to inspect.

    Returns:
        bool: True if allowed, False otherwise.
    """
    if not filename:
        return False
    suffix = Path(filename).suffix.lower()
    return suffix in ALLOWED_EXTENSIONS


def _write_bytes_to_path(path: Path, data: bytes) -> None:
    """Synchronously write binary bytes to disk (intended for asyncio.to_thread)."""
    with open(path, "wb") as handle:
        handle.write(data)


def _unlink_if_exists(path: Path) -> None:
    """Synchronously unlink a file if it exists (intended for asyncio.to_thread)."""
    if path.exists():
        path.unlink(missing_ok=True)


async def save_temp_file(file: UploadFile, max_bytes: int = MAX_FILE_SIZE_BYTES) -> Path:
    """Save an incoming FastAPI UploadFile in chunks with a strict size limit (HTTP 413 on overflow)."""
    if not file.filename:
        raise ValueError("Uploaded file has no filename.")

    if not is_allowed_file(file.filename):
        raise ValueError(
            f"File format '{Path(file.filename).suffix}' is not supported. "
            f"Allowed extensions: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        )

    target_dir = await asyncio.to_thread(ensure_temp_dir)
    clean_name = sanitize_filename(file.filename)
    unique_prefix = uuid.uuid4().hex[:8]
    safe_filename = f"{unique_prefix}_{clean_name}"
    file_path = target_dir / safe_filename

    total_bytes = 0
    chunk_size = 1024 * 1024
    try:
        buffer = await asyncio.to_thread(open, file_path, "wb")
        try:
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE
                        if hasattr(status, "HTTP_413_CONTENT_TOO_LARGE")
                        else status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"Dung lượng tệp vượt quá giới hạn tối đa ({max_bytes // (1024 * 1024)} MB).",
                    )
                await asyncio.to_thread(buffer.write, chunk)
        finally:
            await asyncio.to_thread(buffer.close)

        logger.info("Saved temporary file: %s (%d bytes)", file_path.name, total_bytes)
        return file_path
    except HTTPException:
        await asyncio.to_thread(_unlink_if_exists, file_path)
        raise
    except Exception as exc:
        logger.error("Failed to save temporary file '%s': %s", file.filename, exc, exc_info=True)
        await asyncio.to_thread(_unlink_if_exists, file_path)
        raise IOError(f"Could not persist temporary file: {exc}") from exc
    finally:
        await file.seek(0)


async def save_temp_bytes(content: bytes, filename: str) -> Path:
    """Save raw binary content to the temporary directory.

    Args:
        content: Raw bytes to persist.
        filename: Desired target filename.

    Returns:
        Path: Path to the saved temporary file.
    """
    if not is_allowed_file(filename):
        raise ValueError(f"File extension '{Path(filename).suffix}' is disallowed.")

    target_dir = await asyncio.to_thread(ensure_temp_dir)
    clean_name = sanitize_filename(filename)
    unique_prefix = uuid.uuid4().hex[:8]
    safe_filename = f"{unique_prefix}_{clean_name}"
    file_path = target_dir / safe_filename

    await asyncio.to_thread(_write_bytes_to_path, file_path, content)
    logger.info("Saved temporary bytes to: %s (%d bytes)", file_path.name, len(content))
    return file_path


async def save_storage_file(
    file_or_bytes: Union[UploadFile, bytes],
    filename: str,
    doc_id: Optional[str] = None,
) -> Path:
    """Save file directly into the permanent master storage directory (data_storage/).

    Used for in-browser file previews, PDF rendering, Word downloads, and media assets.

    Args:
        file_or_bytes: FastAPI UploadFile instance or raw bytes.
        filename: Original or sanitized filename.
        doc_id: Optional unique document ID. If provided, prepends doc_id to guarantee uniqueness.

    Returns:
        Path: Path to the permanently stored file.
    """
    target_dir = await asyncio.to_thread(ensure_storage_dir)
    clean_name = sanitize_filename(filename)

    if doc_id:
        clean_doc_id = sanitize_filename(doc_id)
        final_filename = f"{clean_doc_id}_{clean_name}" if not clean_name.startswith(clean_doc_id) else clean_name
    else:
        final_filename = clean_name

    dest_path = target_dir / final_filename

    try:
        if isinstance(file_or_bytes, UploadFile):
            content = await file_or_bytes.read()
            await asyncio.to_thread(_write_bytes_to_path, dest_path, content)
            await file_or_bytes.seek(0)
        else:
            await asyncio.to_thread(_write_bytes_to_path, dest_path, file_or_bytes)

        size_bytes = await asyncio.to_thread(lambda p: p.stat().st_size, dest_path)
        logger.info("Persisted master storage file: %s (%d bytes)", dest_path.name, size_bytes)
        return dest_path
    except Exception as exc:
        logger.error("Failed to save master storage file '%s': %s", filename, exc, exc_info=True)
        await asyncio.to_thread(_unlink_if_exists, dest_path)
        raise IOError(f"Could not persist storage file: {exc}") from exc


def copy_to_storage(
    source_path: Union[str, Path],
    filename: Optional[str] = None,
    doc_id: Optional[str] = None,
) -> Path:
    """Copy an existing file (e.g. from data_temp/) to permanent data_storage/.

    Args:
        source_path: Source file path on disk.
        filename: Optional override for target filename (defaults to source basename).
        doc_id: Optional doc_id prefix.

    Returns:
        Path: Destination path in data_storage/.
    """
    src = Path(source_path)
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"Source file not found: {source_path}")

    target_dir = ensure_storage_dir()
    base_name = sanitize_filename(filename or src.name)

    # Strip existing random uuid prefix if present (e.g., 'a1b2c3d4_filename.pdf')
    if re.match(r"^[a-f0-9]{8}_", base_name):
        base_name = base_name[9:]

    if doc_id:
        clean_id = sanitize_filename(doc_id)
        final_name = f"{clean_id}_{base_name}" if not base_name.startswith(clean_id) else base_name
    else:
        final_name = base_name

    dest = target_dir / final_name
    shutil.copy2(src, dest)
    logger.info("Copied file to master storage: %s -> %s", src.name, dest.name)
    return dest


def get_storage_file(filename_or_id: str) -> Optional[Path]:
    """Retrieve the path of a file located in data_storage/.

    Args:
        filename_or_id: Filename or document ID to search for.

    Returns:
        Optional[Path]: Existing file Path or None if not found.
    """
    target_dir = ensure_storage_dir()
    clean_target = sanitize_filename(filename_or_id)

    # 1. Direct path check
    direct = target_dir / clean_target
    if direct.exists() and direct.is_file():
        return direct

    # 2. Search for file starting with doc_id prefix (e.g., 'doc123_*.pdf')
    for f in target_dir.iterdir():
        if f.is_file():
            if f.stem == clean_target or f.name == clean_target or f.name.startswith(f"{clean_target}_"):
                return f

    return None


def delete_file(path: Union[str, Path]) -> bool:
    """Safely delete a file from disk.

    Args:
        path: Path to the target file.

    Returns:
        bool: True if deleted successfully, False if file did not exist or error occurred.
    """
    target = Path(path)
    try:
        if target.exists() and target.is_file():
            target.unlink()
            logger.info("Successfully deleted file: %s", target)
            return True
        logger.warning("File not found for deletion: %s", target)
        return False
    except Exception as exc:
        logger.error("Error occurred while deleting file '%s': %s", target, exc, exc_info=True)
        return False
