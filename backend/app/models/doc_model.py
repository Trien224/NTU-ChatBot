"""Document and vector retrieval schemas for regulatory and student uploaded texts."""
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class DocumentMetadata(BaseModel):
    """Metadata attributes associated with an ingested document or chunk."""

    doc_id: str = Field(..., description="Unique identifier for the parent document")
    filename: str = Field(..., description="Original filename of the ingested document")
    title: Optional[str] = Field(default=None, description="Document title or section headline")
    article: Optional[str] = Field(default=None, description="Regulatory article identifier (e.g., Điều 5)")
    clause: Optional[str] = Field(default=None, description="Specific clause or subsection (e.g., Khoản 2)")
    page_number: Optional[int] = Field(default=None, description="Page number where the chunk is located")
    scope: Literal["official", "student"] = Field(
        default="official",
        description="Document visibility scope: 'official' or 'student'",
    )
    category: Literal["rules", "datn", "dlib", "general"] = Field(
        default="rules",
        description="Official document category for 4-tab scoped retrieval",
    )
    student_id: Optional[str] = Field(default=None, description="Owner student ID if scope is 'student'")
    section_path: Optional[str] = Field(default=None, description="Đường dẫn mục lục phân cấp của đoạn văn bản")
    chunk_index: int = Field(default=0, description="Sequential index of chunk within the document (0-based)")
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Timestamp when the chunk was created",
    )


class DocumentChunk(BaseModel):
    """Segment of document content prepared for vector embedding and retrieval."""

    chunk_id: str = Field(..., description="Unique identifier for this specific chunk")
    text: str = Field(..., description="Extracted textual content of the chunk")
    embedding: Optional[List[float]] = Field(
        default=None,
        description="Vector representation of the chunk text",
    )
    metadata: DocumentMetadata = Field(..., description="Associated document metadata")


class SearchQuery(BaseModel):
    """Schema representing a search query for vector and hybrid retrieval."""

    query: str = Field(
        ...,
        min_length=1,
        description="Natural language search query or regulatory question",
        examples=["Điều kiện xét học bổng khuyến khích học tập là gì?"],
    )
    top_k: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Maximum number of candidate chunks to retrieve",
    )
    scope: Optional[Literal["official", "student", "all"]] = Field(
        default="official",
        description="Retrieval scope: 'official' regulations, 'student' uploaded files, or 'all'",
    )
    student_id: Optional[str] = Field(
        default=None,
        description="Optional student identifier to isolate student-uploaded documents",
    )
    doc_ids: Optional[List[str]] = Field(
        default=None,
        description="Optional list of specific document IDs to restrict the search",
    )
    score_threshold: Optional[float] = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Minimum similarity score threshold for retrieved results",
    )


class UploadResponse(BaseModel):
    """API response model after uploading and processing a document."""

    success: bool = Field(default=True, description="Indicates whether ingestion succeeded")
    message: str = Field(..., description="Descriptive status message")
    doc_id: str = Field(..., description="Unique document ID assigned to the uploaded file")
    filename: str = Field(..., description="Original filename")
    total_chunks: int = Field(default=0, description="Total chunks extracted and stored")
    extra_info: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Optional diagnostics or processing metrics",
    )
