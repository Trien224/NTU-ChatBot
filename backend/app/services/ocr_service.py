"""OCR and multimodal document text extraction service for PDFs, Word (.docx), and scanned images.

Implements a resilient 2-tier image OCR pipeline (plus PyPDF/python-docx native extraction):
- Tier 1: Native text extraction via PyPDF (for PDFs) & python-docx (for Word documents)
- Tier 2: Local offline RapidOCR (rapidocr_onnxruntime) for scanned images and document scans
- Tier 3: Gemini Vision API fallback for complex documents, screenshots, and handwritten forms
"""
import asyncio
import concurrent.futures
import io
import re
import threading
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union
from PIL import Image, ImageOps
from pypdf import PdfReader
from app.core.config import settings
from app.core.key_manager import is_valid_gemini_key, key_manager
from app.core.logging import get_logger, log_latency

logger = get_logger(__name__)


class OCRService:
    """Service managing multimodal text extraction across documents, scans, and images."""

    def __init__(self) -> None:
        self._local_engine = None
        self._engine_lock: threading.Lock = threading.Lock()

    def _get_local_engine(self) -> Any:
        """Lazy initialization of RapidOCR engine with thread-safe double-checked locking."""
        if self._local_engine is None:
            with self._engine_lock:
                if self._local_engine is None:
                    try:
                        from rapidocr_onnxruntime import RapidOCR
                        self._local_engine = RapidOCR()
                    except Exception as e:
                        logger.warning("Could not initialize RapidOCR engine: %s", e)
        return self._local_engine

    # =========================================================================
    # IMAGE PREPROCESSING
    # =========================================================================

    def preprocess_image_bytes(self, image_input: Union[Path, str, bytes]) -> bytes:
        """Preprocess image: EXIF orientation correction, RGB conversion, resize, and contrast enhancement.

        Args:
            image_input: File path or raw bytes of the image.

        Returns:
            bytes: Optimized JPEG image bytes under 1MB.
        """
        if isinstance(image_input, (str, Path)):
            img_ctx = Image.open(image_input)
        else:
            img_ctx = Image.open(io.BytesIO(image_input))

        with img_ctx as img:
            transposed = ImageOps.exif_transpose(img)
            processed = transposed if transposed is not None else img

            # Handle transparency and color spaces
            if processed.mode in ("RGBA", "LA") or (processed.mode == "P" and "transparency" in getattr(processed, "info", {})):
                alpha_img = processed.convert("RGBA")
                bg = Image.new("RGB", alpha_img.size, (255, 255, 255))
                bg.paste(alpha_img, mask=alpha_img.split()[3])
                processed = bg
            elif processed.mode != "RGB":
                processed = processed.convert("RGB")

            # Resize if dimensions exceed 2000px
            max_dimension = 2000
            w, h = processed.size
            if max(w, h) > max_dimension:
                scale = max_dimension / float(max(w, h))
                new_size = (int(w * scale), int(h * scale))
                processed = processed.resize(new_size, Image.Resampling.LANCZOS)

            # Auto-contrast enhancement for OCR text clarity
            try:
                processed = ImageOps.autocontrast(processed, cutoff=1)
            except Exception as ac_err:
                logger.debug("ImageOps.autocontrast skipped: %s", ac_err)

            # Compress to JPEG buffer ensuring size <= 1MB
            quality = 95
            buffer = io.BytesIO()
            while quality >= 70:
                buffer.seek(0)
                buffer.truncate()
                processed.save(buffer, format="JPEG", quality=quality, optimize=True)
                if buffer.tell() <= 1024 * 1024:
                    break
                quality -= 5

            return buffer.getvalue()

    # =========================================================================
    # TIER 2: RAPID OCR (LOCAL OFFLINE ENGINE)
    # =========================================================================

    def _tier2_rapid_ocr(self, img_bytes: bytes, label: str = "") -> Optional[str]:
        """Tier 2: Run local RapidOCR on image bytes."""
        try:
            engine = self._get_local_engine()
            if engine is None:
                return None

            result, _ = engine(img_bytes)
            if result:
                lines = [line[1] for line in result if line and len(line) > 1 and str(line[1]).strip()]
                joined = "\n".join(lines).strip()
                if joined and len(joined) >= 10:
                    logger.info("Tier 2 (RapidOCR) extracted %d chars for %s", len(joined), label)
                    return joined
        except Exception as e:
            logger.warning("Tier 2 (RapidOCR) failed for %s: %s", label, e)

        return None

    # =========================================================================
    # TIER 3: GEMINI VISION FALLBACK (COMPLEX DOCS & SCREENSHOTS)
    # =========================================================================

    def _tier3_gemini_vision(self, jpeg_bytes: bytes, label: str = "") -> Optional[str]:
        """Tier 3: Multimodal Gemini Vision API fallback with automatic key rotation and failover."""
        valid_keys = getattr(key_manager, "valid_gemini_keys", [k for k in getattr(key_manager, "_keys", []) if is_valid_gemini_key(k)])
        if not valid_keys:
            logger.debug("No valid Gemini API key ('AIza'/'AQ.') available for Vision fallback.")
            return None

        prompt = (
            "Bạn là chuyên gia OCR và số hóa tài liệu tiếng Việt học vụ. "
            "Hãy trích xuất toàn bộ văn bản có trong hình ảnh này (bao gồm cả chữ in, chữ viết tay, bảng biểu, "
            "mã số sinh viên, họ tên, đơn vị, ngày tháng, nội dung học phần). "
            "Giữ nguyên định dạng và dấu câu tiếng Việt chuẩn xác. "
            "Chỉ trả về nội dung văn bản thuần túy, không thêm lời chào hay bình luận ngoài lề."
        )

        max_attempts = min(len(valid_keys), 2)
        for attempt in range(max_attempts):
            api_key = key_manager.get_next_key()
            if not is_valid_gemini_key(api_key):
                continue

            try:
                from google.genai import types
                client = key_manager.get_client(api_key=api_key)
                image_part = types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg")

                def _call():
                    response = client.models.generate_content(
                        model=settings.LLM_MODEL or "gemini-2.5-flash",
                        contents=[image_part, prompt],
                    )
                    return (response.text or "").strip()

                executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
                future = executor.submit(_call)
                try:
                    text_output = future.result(timeout=4.0)
                finally:
                    executor.shutdown(wait=False, cancel_futures=True)

                if text_output and len(text_output) >= 10:
                    logger.info("Tier 3 (Gemini Vision) extracted %d chars for %s", len(text_output), label)
                    key_manager.mark_success(api_key)
                    return text_output
            except Exception as exc:
                logger.warning("Tier 3 (Gemini Vision attempt %d) failed for %s: %s", attempt + 1, label, exc)
                if key_manager.is_quota_or_rate_limit_error(exc):
                    key_manager.mark_cooldown(api_key, error_message=str(exc))

        return None

    def _extract_image_bytes_with_tier(
        self, image_bytes: bytes, label: str = "embedded_image"
    ) -> Tuple[str, str]:
        """Extract text from raw image bytes and return (text, tier_used)."""
        try:
            jpeg_bytes = self.preprocess_image_bytes(image_bytes)
        except Exception as prep_err:
            logger.warning("Failed to preprocess image bytes for %s: %s", label, prep_err)
            return "", "none"

        # Step 1: RapidOCR (Tier 2 local)
        text = self._tier2_rapid_ocr(image_bytes, label=label)
        if not text:
            text = self._tier2_rapid_ocr(jpeg_bytes, label=label)
        if text and len(text.strip()) >= 20:
            return text.strip(), "tier2_rapidocr"

        # Step 2: Gemini Vision Fallback (Tier 3 multimodal)
        vision_text = self._tier3_gemini_vision(jpeg_bytes, label=label)
        if vision_text and len(vision_text.strip()) >= 10:
            return vision_text.strip(), "tier3_gemini_vision"

        if text:
            return text, "tier2_rapidocr"
        return "", "none"

    def extract_text_from_image_bytes(self, image_bytes: bytes, label: str = "embedded_image") -> str:
        """Extract text from raw image bytes using RapidOCR -> Gemini Vision."""
        extracted, _ = self._extract_image_bytes_with_tier(image_bytes, label=label)
        return extracted

    def extract_text_from_image(self, image_path: Path) -> str:
        """Extract text from a standalone image file (.png, .jpg, .jpeg, .webp) using the 3-tier pipeline."""
        with log_latency(
            stage="ocr",
            event="ocr_extract_image",
            meta={"tier": "none", "file_ext": image_path.suffix.lower(), "char_count": 0},
        ) as log_meta:
            if not image_path.exists():
                raise FileNotFoundError(f"Image file not found at: {image_path}")

            label = image_path.name
            try:
                raw_bytes = image_path.read_bytes()
                extracted, tier_used = self._extract_image_bytes_with_tier(raw_bytes, label=label)
                log_meta["tier"] = tier_used
                log_meta["char_count"] = len(extracted)
                return extracted
            except Exception as exc:
                logger.error("Failed to extract text from image '%s': %s", image_path, exc, exc_info=True)
                return ""

    # =========================================================================
    # TIER 1: NATIVE TEXT EXTRACTION (PYPDF & PYTHON-DOCX)
    # =========================================================================

    def extract_text_from_pdf(self, file_path: Path) -> str:
        """Tier 1 native text extraction for PDF with automated OCR fallback for scanned pages.

        Args:
            file_path: Path to the target PDF file.

        Returns:
            str: Extracted text formatted with page boundaries.
        """
        with log_latency(
            stage="ocr",
            event="ocr_extract_pdf",
            meta={"tier": "tier1_pypdf", "file_ext": file_path.suffix.lower() or ".pdf", "char_count": 0},
        ) as log_meta:
            if not file_path.exists():
                raise FileNotFoundError(f"PDF file not found at: {file_path}")

            extracted_text_pages: List[str] = []
            scanned_page_bytes: List[bytes] = []

            try:
                reader = PdfReader(str(file_path))
                total_pages = len(reader.pages)
                logger.info("Tier 1: Reading PDF '%s' (%d pages)", file_path.name, total_pages)

                for page_idx, page in enumerate(reader.pages, start=1):
                    page_text = page.extract_text() or ""
                    cleaned = page_text.strip()

                    if len(cleaned) >= 50:
                        # Native text layer present
                        extracted_text_pages.append(f"--- [Trang {page_idx}] ---\n{cleaned}")
                    else:
                        # Page appears to be scanned or contains image text
                        found_image = False
                        try:
                            for img_file in page.images:
                                with Image.open(io.BytesIO(img_file.data)) as pil_img:
                                    proc = ImageOps.exif_transpose(pil_img)
                                    if proc.mode != "RGB":
                                        proc = proc.convert("RGB")
                                    buf = io.BytesIO()
                                    proc.save(buf, format="JPEG", quality=85)
                                    scanned_page_bytes.append(buf.getvalue())
                                    found_image = True
                                    break
                        except Exception as img_err:
                            logger.warning("Could not extract image from page %d: %s", page_idx, img_err)

                        if not found_image and cleaned:
                            extracted_text_pages.append(f"--- [Trang {page_idx}] ---\n{cleaned}")

            except Exception as exc:
                logger.error("Failed to read PDF '%s' with pypdf: %s", file_path, exc, exc_info=True)
                raise IOError(f"Error reading PDF document: {exc}") from exc

            combined_text = "\n\n".join(extracted_text_pages).strip()
            if len(combined_text) >= 100 or not scanned_page_bytes:
                log_meta["char_count"] = len(combined_text)
                return combined_text

            # Run OCR on scanned page images (Tier 2 RapidOCR -> Tier 3 Gemini Vision)
            logger.info("Executing OCR fallback for %d scanned pages in PDF '%s'", len(scanned_page_bytes), file_path.name)
            ocr_texts: List[str] = []
            ocr_tiers: List[str] = []
            for idx, p_bytes in enumerate(scanned_page_bytes, 1):
                t, tier_used = self._extract_image_bytes_with_tier(
                    p_bytes, label=f"{file_path.name} (Trang {idx})"
                )
                if t and t.strip():
                    ocr_texts.append(f"--- [Trang {idx} (OCR)] ---\n{t.strip()}")
                    if tier_used != "none":
                        ocr_tiers.append(tier_used)

            if ocr_texts:
                if "tier3_gemini_vision" in ocr_tiers:
                    log_meta["tier"] = "tier3_gemini_vision"
                elif ocr_tiers:
                    log_meta["tier"] = ocr_tiers[0]
                ocr_combined = "\n\n".join(ocr_texts)
                log_meta["char_count"] = len(ocr_combined)
                return ocr_combined

            log_meta["char_count"] = len(combined_text)
            return combined_text

    def extract_text_from_docx(self, file_path: Path) -> Dict[str, Any]:
        """Tier 1 native extraction for Microsoft Word (.docx/.doc) with outline, tables, and image OCR.

        Returns:
            Dict[str, Any]:
                - 'text': Full unified Markdown text content.
                - 'outline': List of heading outline items with level and character offsets.
                - 'tables_count': Count of tables parsed.
                - 'images_count': Count of embedded images transcribed via OCR.
        """
        with log_latency(
            stage="ocr",
            event="ocr_extract_docx",
            meta={"tier": "tier1_python_docx", "file_ext": file_path.suffix.lower() or ".docx", "char_count": 0},
        ) as log_meta:
            if not file_path.exists():
                raise FileNotFoundError(f"Word document not found at: {file_path}")

            # Fallback for binary .doc files
            if not zipfile.is_zipfile(str(file_path)):
                log_meta["tier"] = "tier1_binary_doc"
                logger.info("Legacy binary .doc file detected for '%s'; applying binary text extraction", file_path.name)
                try:
                    raw_bytes = file_path.read_bytes()
                    matches = re.findall(rb"[\x20-\x7E\xC2-\xF4][\x20-\x7E\x80-\xBF]{3,}", raw_bytes)
                    lines = [m.decode("utf-8", errors="ignore").strip() for m in matches if len(m.strip()) >= 4]
                    fallback_text = "\n\n".join(lines).strip()
                    log_meta["char_count"] = len(fallback_text)
                    return {"text": fallback_text, "outline": [], "tables_count": 0, "images_count": 0}
                except Exception as bin_err:
                    logger.warning("Legacy binary doc extraction error: %s", bin_err)
                    return {"text": "", "outline": [], "tables_count": 0, "images_count": 0}

            try:
                import docx
                from docx.table import Table
                from docx.text.paragraph import Paragraph

                doc = docx.Document(str(file_path))
            except Exception as docx_open_err:
                logger.error("Failed to open docx with python-docx: %s", docx_open_err)
                raise IOError(f"Error opening Word file: {docx_open_err}") from docx_open_err

            output_blocks: List[str] = []
            outline: List[Dict[str, Any]] = []
            tables_count: int = 0
            images_count: int = 0
            processed_media_set: Set[str] = set()

            # Parse relationships for embedded images
            rels_map: Dict[str, str] = {}
            zip_namelist: List[str] = []
            try:
                with zipfile.ZipFile(str(file_path), "r") as z:
                    zip_namelist = z.namelist()
                    if "word/_rels/document.xml.rels" in zip_namelist:
                        rels_xml = z.read("word/_rels/document.xml.rels")
                        rels_root = ET.fromstring(rels_xml)
                        for r in rels_root:
                            r_id = r.attrib.get("Id")
                            target = r.attrib.get("Target")
                            if r_id and target:
                                rels_map[r_id] = target
            except Exception as z_err:
                logger.debug("Docx relationships read notice: %s", z_err)

            # 1. Header extraction
            header_lines: List[str] = []
            try:
                for section in doc.sections:
                    if section.header and section.header.paragraphs:
                        for hp in section.header.paragraphs:
                            ht = hp.text.strip()
                            if ht and ht not in header_lines:
                                header_lines.append(ht)
            except Exception as hdr_err:
                logger.debug("Header extraction notice: %s", hdr_err)

            if header_lines:
                output_blocks.append("\n".join(header_lines))

            # 2. Sequential traversal of w:body (Paragraphs interleaved with Tables)
            W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

            def _process_paragraph(child_elem) -> None:
                nonlocal images_count
                p = Paragraph(child_elem, doc)
                raw_text = p.text.strip()

                # Textboxes (w:txbxContent)
                txbx_texts: List[str] = []
                for txbx in child_elem.iter():
                    if txbx.tag.endswith("txbxContent"):
                        parts = [t.text for t in txbx.iter() if t.tag.endswith("}t") and t.text]
                        txt = "".join(parts).strip()
                        if txt and txt not in txbx_texts:
                            txbx_texts.append(txt)

                # Embedded images in paragraph (blip/imagedata)
                img_ocr_blocks: List[str] = []
                for elem in child_elem.iter():
                    target_rel = None
                    if elem.tag.endswith("blip"):
                        for attr_k, attr_v in elem.attrib.items():
                            if attr_k.endswith("embed"):
                                target_rel = attr_v
                                break
                    elif elem.tag.endswith("imagedata"):
                        for attr_k, attr_v in elem.attrib.items():
                            if attr_k.endswith("id") or attr_k.endswith("href"):
                                target_rel = attr_v
                                break

                    if target_rel and target_rel in rels_map:
                        media_target = rels_map[target_rel]
                        norm_media = media_target if media_target.startswith("word/") else f"word/{media_target}"
                        if norm_media in zip_namelist and norm_media not in processed_media_set:
                            processed_media_set.add(norm_media)
                            try:
                                with zipfile.ZipFile(str(file_path), "r") as z:
                                    raw_bytes = z.read(norm_media)
                                if len(raw_bytes) > 2048:
                                    img_ocr = self.extract_text_from_image_bytes(raw_bytes, label=norm_media)
                                    if img_ocr:
                                        img_ocr_blocks.append(f"[Nội dung ảnh đính kèm trong Word]:\n{img_ocr}")
                                        images_count += 1
                            except Exception as img_ocr_err:
                                logger.warning("OCR failed on embedded image %s: %s", norm_media, img_ocr_err)

                combined_p = (raw_text + "\n" + "\n".join(txbx_texts)).strip() if txbx_texts else raw_text
                if not combined_p and not img_ocr_blocks:
                    return

                # Heading level detection
                style_name = (p.style.name.lower() if p.style and p.style.name else "")
                heading_level = 0
                if combined_p.startswith("#### "):
                    heading_level = 4
                elif combined_p.startswith("### "):
                    heading_level = 3
                elif combined_p.startswith("## "):
                    heading_level = 2
                elif combined_p.startswith("# "):
                    heading_level = 1
                elif "heading 1" in style_name or style_name in ["tiêu đề 1", "title"]:
                    heading_level = 1
                elif "heading 2" in style_name or style_name == "tiêu đề 2":
                    heading_level = 2
                elif "heading 3" in style_name or style_name == "tiêu đề 3":
                    heading_level = 3
                elif "heading 4" in style_name or style_name == "tiêu đề 4":
                    heading_level = 4
                elif combined_p:
                    if re.match(r"^(?:PHẦN|CHƯƠNG)\s+[IVXLCDM\d]+", combined_p, re.IGNORECASE):
                        heading_level = 1
                    elif re.match(r"^(?:Điều\s+\d+|[IVXLCDM]+\.\s+\S+)", combined_p, re.IGNORECASE):
                        heading_level = 2
                    elif re.match(r"^\d+\.\s+\S+", combined_p):
                        heading_level = 3
                    elif re.match(r"^\d+\.\d+\.?\s+\S+", combined_p):
                        heading_level = 4

                if heading_level > 0 and combined_p:
                    clean_title = combined_p.lstrip("#").strip()
                    formatted_line = f"{'#' * heading_level} {clean_title}"
                    curr_char_start = sum(len(b) + 2 for b in output_blocks)
                    outline.append({
                        "title": clean_title,
                        "level": heading_level,
                        "char_start": curr_char_start,
                        "char_end": curr_char_start + len(formatted_line),
                    })
                    output_blocks.append(formatted_line)
                elif combined_p:
                    output_blocks.append(combined_p)

                if img_ocr_blocks:
                    output_blocks.extend(img_ocr_blocks)

            def _process_table(child_elem) -> None:
                nonlocal tables_count
                tbl = Table(child_elem, doc)
                matrix: List[List[str]] = []

                for row in tbl.rows:
                    row_vals: List[str] = []
                    seen_tc_ids: Set[int] = set()

                    for cell in row.cells:
                        tc = cell._tc
                        tc_id = id(tc)

                        # Deduplicate merged cells horizontally (gridSpan)
                        if tc_id in seen_tc_ids:
                            row_vals.append("")
                            continue
                        seen_tc_ids.add(tc_id)

                        # Check vertical merge continuation (vMerge)
                        is_vmerge_cont = False
                        for vm in tc.iter():
                            if vm.tag.endswith("vMerge"):
                                val = vm.attrib.get(f"{{{W_NS}}}val") or vm.attrib.get("val")
                                if val != "restart":
                                    is_vmerge_cont = True
                                    break
                        if is_vmerge_cont:
                            row_vals.append("")
                            continue

                        cell_raw = cell.text.strip()
                        cleaned_cell = " ".join(cell_raw.split()).replace("|", "\\|")
                        row_vals.append(cleaned_cell)

                    if any(v.strip() for v in row_vals):
                        matrix.append(row_vals)

                if matrix:
                    col_count = max(len(r) for r in matrix)
                    if col_count > 0:
                        h_row = matrix[0] + [""] * (col_count - len(matrix[0]))
                        header_str = "| " + " | ".join(h_row) + " |"
                        sep_str = "| " + " | ".join(["---"] * col_count) + " |"
                        tbl_lines = [header_str, sep_str]
                        for r in matrix[1:]:
                            padded_r = r + [""] * (col_count - len(r))
                            tbl_lines.append("| " + " | ".join(padded_r) + " |")
                        output_blocks.append("\n".join(tbl_lines))
                        tables_count += 1

            for child in doc.element.body:
                tag = child.tag.split("}")[-1]
                if tag == "p":
                    _process_paragraph(child)
                elif tag == "tbl":
                    _process_table(child)
                elif tag == "sdt":
                    sdt_content = None
                    for elem in child:
                        if elem.tag.split("}")[-1] == "sdtContent":
                            sdt_content = elem
                            break
                    target_container = sdt_content if sdt_content is not None else child
                    for sub_child in target_container:
                        sub_tag = sub_child.tag.split("}")[-1]
                        if sub_tag == "p":
                            _process_paragraph(sub_child)
                        elif sub_tag == "tbl":
                            _process_table(sub_child)

            # 3. Process remaining embedded media
            for name in zip_namelist:
                if name.startswith("word/media/") and name not in processed_media_set:
                    ext = Path(name).suffix.lower()
                    if ext in {".png", ".jpg", ".jpeg", ".webp"}:
                        processed_media_set.add(name)
                        try:
                            with zipfile.ZipFile(str(file_path), "r") as z:
                                raw_img = z.read(name)
                            if len(raw_img) > 2048:
                                ocr_res = self.extract_text_from_image_bytes(raw_img, label=name)
                                if ocr_res:
                                    output_blocks.append(f"[Nội dung ảnh đính kèm trong Word]:\n{ocr_res}")
                                    images_count += 1
                        except Exception as extra_img_err:
                            logger.debug("Additional docx media OCR skipped for %s: %s", name, extra_img_err)

            full_markdown_text = "\n\n".join(output_blocks).strip()
            if images_count > 0:
                log_meta["tier"] = "tier1_python_docx+ocr"
            log_meta["char_count"] = len(full_markdown_text)
            logger.info(
                "Extracted docx '%s': %d chars, %d outline items, %d tables, %d images",
                file_path.name,
                len(full_markdown_text),
                len(outline),
                tables_count,
                images_count,
            )

            return {
                "text": full_markdown_text,
                "outline": outline,
                "tables_count": tables_count,
                "images_count": images_count,
            }

    # =========================================================================
    # MASTER UNIFIED EXTRACTION ENTRYPOINT
    # =========================================================================

    def extract_document(self, file_path: Path) -> Dict[str, Any]:
        """Unified document extraction orchestrating across the 3-tier pipeline.

        Args:
            file_path: Path to the target document.

        Returns:
            Dict[str, Any]: Extracted content with keys 'text', 'outline', 'tables_count', 'images_count'.
        """
        suffix = file_path.suffix.lower()

        if suffix == ".pdf":
            text = self.extract_text_from_pdf(file_path)
            return {"text": text, "outline": [], "tables_count": 0, "images_count": 0}

        elif suffix in (".docx", ".doc"):
            return self.extract_text_from_docx(file_path)

        elif suffix in (".png", ".jpg", ".jpeg", ".webp"):
            text = self.extract_text_from_image(file_path)
            return {"text": text, "outline": [], "tables_count": 0, "images_count": 1 if text else 0}

        elif suffix in (".txt", ".md", ".csv", ".json"):
            with log_latency(
                stage="ocr",
                event="ocr_extract_text",
                meta={"tier": "tier1_native_text", "file_ext": suffix, "char_count": 0},
            ) as log_meta:
                text = file_path.read_text(encoding="utf-8", errors="replace").strip()
                log_meta["char_count"] = len(text)
            return {"text": text, "outline": [], "tables_count": 0, "images_count": 0}

        else:
            logger.warning("Unrecognized file format '%s' for OCR pipeline", suffix)
            return {"text": "", "outline": [], "tables_count": 0, "images_count": 0}

    async def preprocess_image_bytes_async(self, image_input: Union[Path, str, bytes]) -> bytes:
        """Offload CPU-heavy Pillow image preprocessing to a worker thread."""
        return await asyncio.to_thread(self.preprocess_image_bytes, image_input)

    async def extract_text_from_image_async(self, image_path: Path) -> str:
        """Offload image OCR extraction to a worker thread."""
        return await asyncio.to_thread(self.extract_text_from_image, image_path)

    async def extract_text_from_image_bytes_async(self, image_bytes: bytes, label: str = "inline_image") -> str:
        """Offload inline image-bytes OCR extraction to a worker thread."""
        return await asyncio.to_thread(self.extract_text_from_image_bytes, image_bytes, label)

    async def extract_text_from_pdf_async(self, file_path: Path) -> str:
        """Offload PDF text extraction and fallback OCR to a worker thread."""
        return await asyncio.to_thread(self.extract_text_from_pdf, file_path)

    async def extract_text_from_docx_async(self, file_path: Path) -> Dict[str, Any]:
        """Offload DOCX parsing and embedded image OCR to a worker thread."""
        return await asyncio.to_thread(self.extract_text_from_docx, file_path)

    async def extract_document_async(self, file_path: Path) -> Dict[str, Any]:
        """Offload unified synchronous document extraction to a worker thread."""
        return await asyncio.to_thread(self.extract_document, file_path)


# Singleton OCR service instance
ocr_service: OCRService = OCRService()
