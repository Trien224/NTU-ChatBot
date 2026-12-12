"""Text splitting utilities tailored for Vietnamese academic regulations and legal documents.

Implements structural regex-based parsing according to Vietnamese legal and administrative hierarchy:
Phần / Chương (Chapter) -> Mục (Section) -> Điều (Article) -> Khoản (Clause) -> Điểm (Point)
and Markdown outline paths (#, ##, ###, ####), with table preservation and fallback to
RecursiveCharacterTextSplitter with overlap for oversized segments.
Ensures full legal context (section_path, article, clause) is enriched on every chunk.
"""
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from app.models.doc_model import DocumentChunk, DocumentMetadata

logger = logging.getLogger(__name__)


def build_docx_outline_and_sections(text: str) -> List[Tuple[str, str, str, str]]:
    """Parse text into structural blocks enriched with outline hierarchy.

    Args:
        text: Raw document text with newlines and markdown formatting.

    Returns:
        List[Tuple[str, str, str, str]]:
            List of (section_path, title, block_type, content) tuples,
            where block_type is either 'table' or 'paragraph'.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    active_hierarchy: Dict[int, str] = {}
    sections: List[Tuple[str, str, str, str]] = []

    in_table = False
    current_table_lines: List[str] = []
    current_para_lines: List[str] = []

    def get_current_path() -> str:
        if not active_hierarchy:
            return ""
        return " > ".join(active_hierarchy[k] for k in sorted(active_hierarchy.keys()))

    def get_current_title() -> str:
        if not active_hierarchy:
            return ""
        max_lvl = max(active_hierarchy.keys())
        return active_hierarchy[max_lvl]

    def flush_para():
        nonlocal current_para_lines
        content = "\n".join(current_para_lines).strip()
        if content:
            sections.append((get_current_path(), get_current_title(), "paragraph", content))
        current_para_lines = []

    def flush_table():
        nonlocal current_table_lines, in_table
        content = "\n".join(current_table_lines).strip()
        if content:
            sections.append((get_current_path(), get_current_title(), "table", content))
        current_table_lines = []
        in_table = False

    for line in lines:
        stripped = line.strip()

        # Markdown table detection: lines enclosed in pipes
        if stripped.startswith("|") and stripped.endswith("|"):
            flush_para()
            in_table = True
            current_table_lines.append(stripped)
            continue
        elif in_table:
            flush_table()

        # Heading detection (# hashes or Vietnamese administrative/academic structure)
        heading_level = 0
        clean_title = ""

        if stripped.startswith("#### "):
            heading_level = 4
            clean_title = stripped[5:].strip()
        elif stripped.startswith("### "):
            heading_level = 3
            clean_title = stripped[4:].strip()
        elif stripped.startswith("## "):
            heading_level = 2
            clean_title = stripped[3:].strip()
        elif stripped.startswith("# "):
            heading_level = 1
            clean_title = stripped[2:].strip()
        elif re.match(r"^(?:PHẦN|CHƯƠNG)\s+[IVXLCDM\d]+", stripped, re.IGNORECASE):
            heading_level = 1
            clean_title = stripped
        elif re.match(r"^MỤC\s+[IVXLCDM\d]+", stripped, re.IGNORECASE):
            heading_level = 2
            clean_title = stripped
        elif re.match(r"^(?:Điều\s+\d+|[IVXLCDM]+\.\s+\S+)", stripped, re.IGNORECASE):
            heading_level = 2
            clean_title = stripped
        elif re.match(r"^\d+\.\s+\S+", stripped):
            heading_level = 3
            clean_title = stripped
        elif re.match(r"^\d+\.\d+\.?\s+\S+", stripped):
            heading_level = 4
            clean_title = stripped

        if heading_level > 0:
            flush_para()
            # Clear lower levels in hierarchy
            keys_to_remove = [k for k in active_hierarchy if k >= heading_level]
            for k in keys_to_remove:
                del active_hierarchy[k]
            active_hierarchy[heading_level] = clean_title
            continue

        if stripped:
            current_para_lines.append(line)
        else:
            flush_para()

    if in_table:
        flush_table()
    flush_para()

    return sections


class RecursiveCharacterTextSplitter:
    """Fallback recursive splitter splitting along semantic Vietnamese separators with overlap."""

    def __init__(
        self,
        chunk_size: int = 800,
        chunk_overlap: int = 100,
        separators: Optional[List[str]] = None,
    ) -> None:
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.separators = separators or ["\n\n", "\n", ". ", "; ", ", ", " ", ""]

    def split_text(self, text: str) -> List[str]:
        """Split text into chunks of at most chunk_size with chunk_overlap."""
        text = text.strip()
        if not text:
            return []

        if len(text) <= self.chunk_size:
            return [text]

        return self._split(text, self.separators)

    def _split(self, text: str, separators: List[str]) -> List[str]:
        final_chunks: List[str] = []
        separator = separators[-1]
        new_separators: List[str] = []

        for i, sep in enumerate(separators):
            if sep == "":
                separator = ""
                break
            if sep in text:
                separator = sep
                new_separators = separators[i + 1 :]
                break

        splits = text.split(separator) if separator else list(text)
        good_splits: List[str] = []

        for piece in splits:
            if not piece:
                continue
            if len(piece) <= self.chunk_size:
                good_splits.append(piece)
            else:
                if new_separators:
                    sub_splits = self._split(piece, new_separators)
                    good_splits.extend(sub_splits)
                else:
                    for start in range(0, len(piece), self.chunk_size - self.chunk_overlap):
                        good_splits.append(piece[start : start + self.chunk_size])

        # Merge good_splits respecting chunk_size and chunk_overlap
        current_chunk: List[str] = []
        current_length = 0

        for piece in good_splits:
            piece_len = len(piece)
            sep_len = len(separator) if separator else 0
            if current_length + piece_len + (sep_len if current_chunk else 0) <= self.chunk_size:
                current_chunk.append(piece)
                current_length += piece_len + (sep_len if len(current_chunk) > 1 else 0)
            else:
                if current_chunk:
                    joined = separator.join(current_chunk).strip()
                    if joined:
                        final_chunks.append(joined)
                    # Preserve overlap
                    overlap_chunk: List[str] = []
                    overlap_len = 0
                    for prev_piece in reversed(current_chunk):
                        if overlap_len + len(prev_piece) <= self.chunk_overlap:
                            overlap_chunk.insert(0, prev_piece)
                            overlap_len += len(prev_piece)
                        else:
                            break
                    current_chunk = overlap_chunk
                    current_length = sum(len(p) for p in current_chunk) + (
                        len(separator) * (len(current_chunk) - 1) if len(current_chunk) > 1 else 0
                    )

                current_chunk.append(piece)
                current_length += piece_len + (sep_len if len(current_chunk) > 1 else 0)

        if current_chunk:
            joined = separator.join(current_chunk).strip()
            if joined:
                final_chunks.append(joined)

        return final_chunks


class RegExTextSplitter:
    """Specialized text splitter for Vietnamese legal and academic regulations.

    Deconstructs documents into semantic legal blocks (Chương, Mục, Điều, Khoản),
    enriches each chunk with its structural hierarchy (section_path), and applies recursive
    sub-splitting with overlap if any section exceeds chunk_size.
    """

    # Regex definitions for regulatory structures in Vietnamese legal documents
    CHAPTER_PATTERN = re.compile(
        r"(?i)(?:^|\n)\s*(CHƯƠNG\s+[IVXLCDM\d]+[^\n]*)",
        re.MULTILINE,
    )
    SECTION_PATTERN = re.compile(
        r"(?i)(?:^|\n)\s*(MỤC\s+[IVXLCDM\d]+[^\n]*)",
        re.MULTILINE,
    )
    ARTICLE_PATTERN = re.compile(
        r"(?i)(?:^|\n)\s*(Điều\s+\d+[\.:]?[^\n]*)",
        re.MULTILINE,
    )
    CLAUSE_PATTERN = re.compile(
        r"(?i)(?:^|\n)\s*(?:Khoản\s+(\d+)[\.:]?|(\d+)[\.:]\s+)([^\n]*)",
        re.MULTILINE,
    )

    def __init__(self, chunk_size: int = 800, chunk_overlap: int = 100) -> None:
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.fallback_splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )

    def split_document(
        self,
        text: str,
        doc_id: str,
        filename: str,
        base_title: Optional[str] = None,
        page_number: Optional[int] = None,
        scope: str = "official",
        student_id: Optional[str] = None,
    ) -> List[DocumentChunk]:
        """Split a regulatory text document into structured, enriched DocumentChunk instances.

        Preserves Vietnamese administrative/academic hierarchy (Chương > Điều > Khoản)
        and Markdown heading outline paths (section_path).

        Args:
            text: Full text content of the document.
            doc_id: Unique document identifier.
            filename: Source filename.
            base_title: Main document title.
            page_number: Optional reference page number.
            scope: Document visibility scope ('official' or 'student').
            student_id: Associated student MSSV if scope is 'student'.

        Returns:
            List[DocumentChunk]: List of enriched document chunks ready for vector indexing.
        """
        clean_text = text.replace("\r\n", "\n").strip()
        if not clean_text:
            return []

        is_docx = filename.lower().endswith((".docx", ".doc"))
        has_markdown_table = bool("|" in clean_text and re.search(r"\|\s*---", clean_text))
        has_markdown_heading = bool(re.search(r"(?:^|\n)#{1,4}\s+\S+", clean_text))
        article_matches = list(self.ARTICLE_PATTERN.finditer(clean_text))

        # If document is Word docx or structured markdown with outline headings/tables and lacks formal 'Điều'
        if is_docx or has_markdown_table or has_markdown_heading or not article_matches:
            return self._split_docx_with_outline_and_tables(
                clean_text=clean_text,
                doc_id=doc_id,
                filename=filename,
                base_title=base_title,
                page_number=page_number,
                scope=scope,
                student_id=student_id,
            )

        # Process structured articles for Vietnamese regulatory documents
        chunks: List[DocumentChunk] = []
        chunk_counter = 1

        # Check preamble text before the first "Điều"
        first_article_start = article_matches[0].start()
        if first_article_start > 0:
            preamble = clean_text[:first_article_start].strip()
            if preamble:
                preamble_splits = self.fallback_splitter.split_text(preamble)
                for p_chunk in preamble_splits:
                    sec_path = f"{base_title or filename} > Tổng quan & Lời mở đầu"
                    enriched_preamble = f"[{sec_path}]\n{p_chunk}"
                    meta = DocumentMetadata(
                        doc_id=doc_id,
                        filename=filename,
                        title=f"{base_title or filename} - Tổng quan",
                        article="Tổng quan",
                        clause=f"Phần {chunk_counter}",
                        page_number=page_number,
                        scope=scope,
                        student_id=student_id,
                        section_path=sec_path,
                        chunk_index=chunk_counter - 1,
                    )
                    chunks.append(
                        DocumentChunk(
                            chunk_id=f"{doc_id}_chunk_{chunk_counter:04d}",
                            text=enriched_preamble,
                            embedding=None,
                            metadata=meta,
                        )
                    )
                    chunk_counter += 1

        # Iterate over each Article block (Điều)
        for i, match in enumerate(article_matches):
            art_start = match.start()
            art_end = (
                article_matches[i + 1].start()
                if i + 1 < len(article_matches)
                else len(clean_text)
            )
            article_full_text = clean_text[art_start:art_end].strip()
            article_header = match.group(1).strip()

            # Identify parent Chapter (Chương) & Section (Mục) by searching backwards
            preceding_text = clean_text[:art_start]
            chapter_matches = list(self.CHAPTER_PATTERN.finditer(preceding_text))
            current_chapter = chapter_matches[-1].group(1).strip() if chapter_matches else ""

            section_matches = list(self.SECTION_PATTERN.finditer(preceding_text))
            current_section = section_matches[-1].group(1).strip() if section_matches else ""

            # Extract article code (e.g., 'Điều 5')
            article_num_match = re.search(r"(?i)(Điều\s+\d+)", article_header)
            article_code = article_num_match.group(1) if article_num_match else article_header

            # Construct enriched context header breadcrumb
            header_components = [c for c in [base_title, current_chapter, current_section, article_header] if c]
            context_prefix = " > ".join(header_components)

            # If article is within chunk_size, keep as single chunk
            if len(article_full_text) <= self.chunk_size:
                enriched_content = f"[{context_prefix}]\n{article_full_text}"
                meta = DocumentMetadata(
                    doc_id=doc_id,
                    filename=filename,
                    title=f"{current_chapter} - {article_header}" if current_chapter else article_header,
                    article=article_code,
                    clause=None,
                    page_number=page_number,
                    scope=scope,
                    student_id=student_id,
                    section_path=context_prefix,
                    chunk_index=chunk_counter - 1,
                )
                chunks.append(
                    DocumentChunk(
                        chunk_id=f"{doc_id}_chunk_{chunk_counter:04d}",
                        text=enriched_content,
                        embedding=None,
                        metadata=meta,
                    )
                )
                chunk_counter += 1
                continue

            # If article exceeds chunk_size, split by Clauses (Khoản)
            lines = article_full_text.split("\n", 1)
            article_body = lines[1].strip() if len(lines) > 1 else ""

            clause_matches = list(self.CLAUSE_PATTERN.finditer(article_body))
            if clause_matches:
                for c_idx, c_match in enumerate(clause_matches):
                    c_start = c_match.start()
                    c_end = (
                        clause_matches[c_idx + 1].start()
                        if c_idx + 1 < len(clause_matches)
                        else len(article_body)
                    )
                    clause_text = article_body[c_start:c_end].strip()
                    clause_num = c_match.group(1) or c_match.group(2) or str(c_idx + 1)
                    clause_title = f"Khoản {clause_num}"
                    clause_header_prefix = f"{context_prefix} > {clause_title}"

                    if len(clause_text) <= self.chunk_size:
                        enriched_clause = f"[{clause_header_prefix}]\n{clause_text}"
                        meta = DocumentMetadata(
                            doc_id=doc_id,
                            filename=filename,
                            title=f"{article_header} - {clause_title}",
                            article=article_code,
                            clause=clause_title,
                            page_number=page_number,
                            scope=scope,
                            student_id=student_id,
                            section_path=clause_header_prefix,
                            chunk_index=chunk_counter - 1,
                        )
                        chunks.append(
                            DocumentChunk(
                                chunk_id=f"{doc_id}_chunk_{chunk_counter:04d}",
                                text=enriched_clause,
                                embedding=None,
                                metadata=meta,
                            )
                        )
                        chunk_counter += 1
                    else:
                        sub_chunks = self.fallback_splitter.split_text(clause_text)
                        for sub_idx, sub_piece in enumerate(sub_chunks, start=1):
                            sub_header = f"{clause_header_prefix} (Phần {sub_idx})"
                            enriched_sub = f"[{sub_header}]\n{sub_piece}"
                            meta = DocumentMetadata(
                                doc_id=doc_id,
                                filename=filename,
                                title=f"{article_header} - {clause_title} (Phần {sub_idx})",
                                article=article_code,
                                clause=clause_title,
                                page_number=page_number,
                                scope=scope,
                                student_id=student_id,
                                section_path=sub_header,
                                chunk_index=chunk_counter - 1,
                            )
                            chunks.append(
                                DocumentChunk(
                                    chunk_id=f"{doc_id}_chunk_{chunk_counter:04d}",
                                    text=enriched_sub,
                                    embedding=None,
                                    metadata=meta,
                                )
                            )
                            chunk_counter += 1
            else:
                # Article has no numbered clauses: split using recursive text splitter
                sub_chunks = self.fallback_splitter.split_text(article_body)
                for sub_idx, sub_piece in enumerate(sub_chunks, start=1):
                    sub_header = f"{context_prefix} (Phần {sub_idx})"
                    enriched_sub = f"[{sub_header}]\n{sub_piece}"
                    meta = DocumentMetadata(
                        doc_id=doc_id,
                        filename=filename,
                        title=f"{article_header} (Phần {sub_idx})",
                        article=article_code,
                        clause=None,
                        page_number=page_number,
                        scope=scope,
                        student_id=student_id,
                        section_path=sub_header,
                        chunk_index=chunk_counter - 1,
                    )
                    chunks.append(
                        DocumentChunk(
                            chunk_id=f"{doc_id}_chunk_{chunk_counter:04d}",
                            text=enriched_sub,
                            embedding=None,
                            metadata=meta,
                        )
                    )
                    chunk_counter += 1

        logger.info(
            "Regulation '%s' (doc_id=%s) split into %d structured chunks with legal hierarchy",
            filename,
            doc_id,
            len(chunks),
        )
        return chunks

    def _split_docx_with_outline_and_tables(
        self,
        clean_text: str,
        doc_id: str,
        filename: str,
        base_title: Optional[str] = None,
        page_number: Optional[int] = None,
        scope: str = "official",
        student_id: Optional[str] = None,
    ) -> List[DocumentChunk]:
        """Split Word (.docx), Markdown, or general documents while preserving outline hierarchy and tables."""
        sections = build_docx_outline_and_sections(clean_text)
        if not sections:
            sections = [("", "", "paragraph", clean_text)]

        chunks: List[DocumentChunk] = []
        chunk_counter = 1

        def emit_chunk(body: str, sec_path: str, sec_title: str):
            nonlocal chunk_counter
            clean_body = body.strip()
            if not clean_body:
                return

            prefix_str = f"[{base_title or filename} > {sec_path}]" if sec_path else f"[{base_title or filename}]"
            enriched = f"{prefix_str}\n{clean_body}"

            meta_title = f"{base_title or filename} - {sec_title}" if sec_title else (base_title or filename)
            meta = DocumentMetadata(
                doc_id=doc_id,
                filename=filename,
                title=meta_title,
                article=None,
                clause=None,
                page_number=page_number,
                scope=scope,
                student_id=student_id,
                section_path=sec_path or None,
                chunk_index=chunk_counter - 1,
            )
            chunks.append(
                DocumentChunk(
                    chunk_id=f"{doc_id}_chunk_{chunk_counter:04d}",
                    text=enriched,
                    embedding=None,
                    metadata=meta,
                )
            )
            chunk_counter += 1

        current_acc: List[str] = []
        current_acc_len = 0
        current_sec_path = ""
        current_title = ""

        def flush_acc():
            nonlocal current_acc, current_acc_len
            if current_acc:
                joined = "\n\n".join(current_acc).strip()
                if joined:
                    emit_chunk(joined, current_sec_path, current_title)
            current_acc = []
            current_acc_len = 0

        for sec_path, title, btype, content in sections:
            if current_acc and current_sec_path != sec_path:
                flush_acc()

            if btype == "table":
                table_len = len(content)
                if table_len <= 2500:
                    # Keep table unbroken
                    if current_acc_len + table_len + 2 <= self.chunk_size:
                        current_acc.append(content)
                        current_acc_len += table_len + 2
                        current_sec_path = sec_path
                        current_title = title
                    else:
                        flush_acc()
                        emit_chunk(content, sec_path, title)
                else:
                    # Oversized table: split rows while preserving table header
                    flush_acc()
                    tbl_lines = [l for l in content.splitlines() if l.strip()]
                    hdr_row = tbl_lines[0] if len(tbl_lines) > 0 else ""
                    sep_row = tbl_lines[1] if len(tbl_lines) > 1 else ""
                    header_block = f"{hdr_row}\n{sep_row}" if sep_row else hdr_row

                    row_group: List[str] = []
                    group_len = len(header_block)

                    for r in tbl_lines[2:]:
                        if group_len + len(r) + 1 <= self.chunk_size or not row_group:
                            row_group.append(r)
                            group_len += len(r) + 1
                        else:
                            sub_tbl = f"{header_block}\n" + "\n".join(row_group)
                            emit_chunk(sub_tbl, sec_path, title)
                            row_group = [r]
                            group_len = len(header_block) + len(r) + 1

                    if row_group:
                        sub_tbl = f"{header_block}\n" + "\n".join(row_group)
                        emit_chunk(sub_tbl, sec_path, title)

            elif btype == "paragraph":
                para_len = len(content)
                if para_len <= self.chunk_size:
                    if current_acc_len + para_len + 2 <= self.chunk_size:
                        current_acc.append(content)
                        current_acc_len += para_len + 2
                        current_sec_path = sec_path
                        current_title = title
                    else:
                        flush_acc()
                        current_acc = [content]
                        current_acc_len = para_len
                        current_sec_path = sec_path
                        current_title = title
                else:
                    flush_acc()
                    sub_splits = self.fallback_splitter.split_text(content)
                    for sp in sub_splits:
                        emit_chunk(sp, sec_path, title)

        flush_acc()

        logger.info(
            "Document '%s' (doc_id=%s) split into %d outline/table-preserved chunks",
            filename,
            doc_id,
            len(chunks),
        )
        return chunks
