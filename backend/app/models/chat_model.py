"""Data models and Pydantic schemas for chat sessions, messages, streaming chunks, and academic metrics."""
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Union
from pydantic import BaseModel, Field, field_validator


class ChatMessage(BaseModel):
    """Schema representing an individual conversational exchange."""

    role: Literal["user", "assistant"] = Field(
        ...,
        description="Originator role of the message (either 'user' or 'assistant')",
    )
    content: str = Field(..., description="Textual body of the message")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when the message was recorded",
    )
    sources: Optional[List[Dict[str, Any]]] = Field(
        default_factory=list,
        description="References, retrieved citations, and chunk scores",
    )
    needs_human_review: bool = Field(
        default=False,
        description="Whether this assistant reply requires Academic Office follow-up",
    )
    escalation_reason: str = Field(
        default="",
        description="Short reason explaining why Academic Office follow-up is needed",
    )
    do_tin_cay: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Confidence score recorded for this assistant reply",
    )


class SourceCitation(BaseModel):
    """Standardized citation metadata returned alongside RAG answers."""

    chunk_id: Optional[str] = Field(default=None)
    title: Optional[str] = Field(default=None)
    doc_title: Optional[str] = Field(default=None)
    article: Optional[str] = Field(default=None)
    clause: Optional[str] = Field(default=None)
    content: str = Field(default="")
    filename: Optional[str] = Field(default=None)
    page_number: Optional[int] = Field(default=None)
    score: float = Field(default=0.0)
    source_type: Literal["official", "student", "student_upload"] = Field(default="official")


class ChatRequest(BaseModel):
    """Payload sent by the client to query the RAG chatbot."""

    session_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Unique session identifier for contextual memory",
        examples=["session_abc123"],
    )
    question: str = Field(
        ...,
        min_length=1,
        max_length=4000,
        description="User's natural language question regarding regulations",
        examples=["Điều kiện để được xét học bổng khuyến khích học tập là gì?"],
    )
    top_k: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Number of relevant chunks to retrieve before reranking",
    )
    student_id: Optional[str] = Field(
        default=None,
        description="Optional student identifier for personalized context & multi-tenant security",
        examples=["22DTH1234"],
    )
    active_doc_ids: Optional[List[str]] = Field(
        default_factory=list,
        description="Danh sách doc_id sinh viên vừa tải lên trong phiên hiện tại — dùng cho Dual-Source Retrieval và Cross-Check 3 Pillars",
    )
    search_mode: Literal["rules", "datn", "dlib", "docs"] = Field(
        default="rules",
        description="Phạm vi tìm kiếm RAG tương ứng 4 tab trên giao diện Sinh viên",
    )


class AgentStructuredResponse(BaseModel):
    """Structured output schema enforced via google-genai response_schema and post-checks."""

    tra_loi: str = Field(
        ...,
        min_length=1,
        description="Nội dung trả lời chính bằng Markdown tiếng Việt, không rỗng.",
    )
    can_nguoi_xu_ly: bool = Field(
        default=False,
        description=(
            "True khi câu hỏi là ca khó, ngoại lệ cần Phòng Giáo vụ can thiệp trực tiếp "
            "(khiếu nại điểm, miễn giảm đặc biệt, chưa có trong quy chế, hoặc thiếu căn cứ)."
        ),
    )
    ly_do_chuyen_giao_vu: str = Field(
        default="",
        description="Lý do ngắn gọn khi can_nguoi_xu_ly=True; để rỗng nếu False.",
    )
    do_tin_cay: float = Field(
        default=0.85,
        ge=0.0,
        le=1.0,
        description="Mức độ tin cậy của câu trả lời trong khoảng [0.0, 1.0].",
    )

    @field_validator("tra_loi")
    @classmethod
    def _validate_non_empty_tra_loi(cls, value: str) -> str:
        stripped = (value or "").strip()
        if not stripped:
            raise ValueError("tra_loi must not be empty")
        return stripped


class ChatResponse(BaseModel):
    """Standardized response delivered to the client following RAG synthesis."""

    session_id: str = Field(..., description="Active session identifier")
    answer: str = Field(..., description="Generated answer from the AI assistant")
    sources: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Cited articles, clauses, and document references",
    )
    can_nguoi_xu_ly: bool = Field(
        default=False,
        description="Cờ đánh dấu ca khó/ngoại lệ cần Phòng Giáo vụ hỗ trợ trực tiếp",
    )
    ly_do_chuyen_giao_vu: str = Field(
        default="",
        description="Lý do chuyển Phòng Giáo vụ xử lý trực tiếp (nếu có)",
    )
    do_tin_cay: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Độ tin cậy của câu trả lời tổng hợp [0.0, 1.0]",
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Timestamp of response generation",
    )


class StreamChunk(BaseModel):
    """Schema representing an individual streamed chunk payload in Server-Sent Events (SSE)."""

    event: Literal["message", "sources", "done", "error"] = Field(
        default="message",
        description="Type of the SSE event: 'message' for token chunks, 'sources' for citations, 'done' for completion, 'error' for failures",
    )
    data: Union[str, Dict[str, Any], List[Any]] = Field(
        ...,
        description="Payload content for the event (token string, list of citations, or completion status)",
    )
    session_id: Optional[str] = Field(
        default=None,
        description="Active conversational session ID",
    )
    index: Optional[int] = Field(
        default=None,
        description="Sequential index of the streamed chunk",
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when the chunk was generated",
    )


class ChatHistoryResponse(BaseModel):
    """Response returned when fetching historical interactions of a session."""

    session_id: str = Field(..., description="Queried session identifier")
    total_messages: int = Field(default=0, description="Total count of retrieved messages")
    messages: List[ChatMessage] = Field(
        default_factory=list,
        description="Chronological list of conversation messages",
    )


class SessionMeta(BaseModel):
    """Metadata schema representing a conversational session."""

    session_id: str = Field(..., description="Unique session identifier")
    title: str = Field(default="Cuộc trò chuyện mới", description="Title or summary of session")
    is_pinned: bool = Field(default=False, description="Whether this session is pinned at top")
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Session creation timestamp",
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Session last updated timestamp",
    )
    message_count: int = Field(default=0, description="Total number of messages in session")
    student_id: Optional[str] = Field(None, description="Student ID for session ownership (MSSV)")
    is_deleted: bool = Field(default=False, description="Whether this session is soft-deleted (in Trash)")
    deleted_at: Optional[datetime] = Field(None, description="Timestamp when moved to Trash")
    days_remaining: Optional[int] = Field(None, description="Days remaining before permanent deletion in trash (max 30 days)")


# Backward-compatible alias
SessionMetadata = SessionMeta


class SessionUpdateRequest(BaseModel):
    """Request payload to rename or pin/unpin a session."""

    title: Optional[str] = Field(None, description="New title for the session")
    is_pinned: Optional[bool] = Field(None, description="Pinned status")


class SessionListResponse(BaseModel):
    """Response returned when listing available chat sessions."""

    total_sessions: int = Field(default=0, description="Total count of sessions")
    sessions: List[SessionMeta] = Field(default_factory=list, description="List of sessions")


class StudentModel(BaseModel):
    """Schema representing student profile in the students collection."""

    student_id: str = Field(..., description="Mã số sinh viên (MSSV)")
    full_name: str = Field(..., description="Họ và tên sinh viên")
    faculty: Optional[str] = Field("Công nghệ Thông tin", description="Khoa / Ngành đào tạo")
    role: Literal["student", "admin"] = Field("student", description="Vai trò ('student' hoặc 'admin')")
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Thời điểm khởi tạo hồ sơ",
    )
    last_active: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Thời điểm hoạt động gần nhất",
    )


class StudentLoginRequest(BaseModel):
    """Payload sent when student logs in to identify themselves (role always forced to 'student')."""

    student_id: str = Field(..., min_length=1, max_length=64, description="Mã số sinh viên (MSSV)")
    full_name: Optional[str] = Field(None, description="Họ và tên sinh viên")
    faculty: Optional[str] = Field(None, description="Khoa / Ngành đào tạo")
    role: Optional[str] = Field("student", description="Bị bỏ qua ở backend; luôn ép cứng 'student'")


class AdminLoginRequest(BaseModel):
    """Payload sent to authenticate Academic Office Admin via PIN."""

    pin: str = Field(default="", description="Mã PIN giáo vụ cấu hình trong .env")


class StudentAuthLoginRequest(BaseModel):
    """Payload sent to authenticate a student via MSSV and PIN."""

    student_id: str = Field(..., min_length=2, max_length=64, description="Mã số sinh viên (MSSV)")
    pin: str = Field(..., min_length=1, max_length=64, description="Mã PIN tài khoản sinh viên")
    full_name: Optional[str] = Field(None, description="Họ và tên sinh viên")
    faculty: Optional[str] = Field(None, description="Khoa / Ngành đào tạo")


class HitlDecisionRequest(BaseModel):
    """Administrative decision payload for a pending HITL approval request."""

    decision: Literal["approved", "rejected"] = Field(
        ...,
        description="Quyết định của Phòng Giáo vụ: 'approved' hoặc 'rejected'",
    )
    review_note: Optional[str] = Field(
        default="",
        max_length=1000,
        description="Ghi chú lý do phê duyệt hoặc từ chối",
    )


class HitlApprovalItem(BaseModel):
    """Human-in-the-Loop (HITL) approval request stored in system_configs."""

    request_id: str = Field(..., description="Mã định danh yêu cầu HITL")
    student_id: str = Field(..., description="MSSV sinh viên gửi yêu cầu")
    action_type: str = Field(..., description="Loại thủ tục học vụ (phuc_khao, bao_luu, cap_bang_diem, ...)")
    summary: str = Field(..., description="Tóm tắt nội dung yêu cầu")
    payload: Dict[str, Any] = Field(default_factory=dict, description="Chi tiết bổ sung của yêu cầu")
    status: Literal["pending_approval", "approved", "rejected"] = Field(
        default="pending_approval",
        description="Trạng thái xử lý bởi Giáo vụ",
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Thời điểm khởi tạo yêu cầu",
    )
    reviewed_by: Optional[str] = Field(default=None, description="Người xử lý phê duyệt")
    reviewed_at: Optional[datetime] = Field(default=None, description="Thời điểm phê duyệt/từ chối")
    review_note: str = Field(default="", description="Ghi chú từ Giáo vụ")


class StudentLoginResponse(BaseModel):
    """Response returned after successful student authentication / registration."""

    success: bool = Field(True, description="Trạng thái đăng nhập")
    message: str = Field("Đăng nhập thành công", description="Thông báo kết quả")
    student: StudentModel = Field(..., description="Thông tin sinh viên")


class AdminStatsResponse(BaseModel):
    """System-wide administration metrics and collection counts."""

    total_documents: int = Field(0, description="Tổng số văn bản quy chế")
    total_chunks: int = Field(0, description="Tổng số vector chunks")
    total_students: int = Field(0, description="Tổng số sinh viên trong bảng students")
    total_sessions: int = Field(0, description="Tổng số phiên hội thoại")
    total_vector_chunks: Optional[int] = Field(None, description="Alias cho total_chunks")
    total_chat_sessions: Optional[int] = Field(None, description="Alias cho total_sessions")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Thời điểm lấy thống kê",
    )


class GradeScaleItem(BaseModel):
    """Schema representing conversion between 10-point scale, 4-point scale, and letter grade."""

    grade: str = Field(..., description="Điểm chữ (A, B+, B, C+, C, D+, D, F)")
    min_score10: float = Field(..., ge=0.0, le=10.0, description="Điểm tối thiểu thang 10")
    max_score10: float = Field(..., ge=0.0, le=10.0, description="Điểm tối đa thang 10")
    gpa4: float = Field(..., ge=0.0, le=4.0, description="Điểm quy đổi thang 4")
    label: str = Field(..., description="Nhãn xếp loại")


class ScholarshipRules(BaseModel):
    """Schema representing academic scholarship and warning conditions according to NTU regulations."""

    min_credits: int = Field(default=15, description="Số tín chỉ tích lũy tối thiểu trong kỳ để xét học bổng")
    xuat_sac_gpa: float = Field(default=3.60, description="Ngưỡng GPA Xuất sắc")
    xuat_sac_drl: int = Field(default=90, description="Ngưỡng Điểm rèn luyện Xuất sắc")
    xuat_sac_reward: str = Field(default="120% học phí", description="Mức khen thưởng Xuất sắc")
    gioi_gpa: float = Field(default=3.20, description="Ngưỡng GPA Giỏi")
    gioi_drl: int = Field(default=80, description="Ngưỡng Điểm rèn luyện Giỏi")
    gioi_reward: str = Field(default="100% học phí", description="Mức khen thưởng Giỏi")
    kha_gpa: float = Field(default=2.50, description="Ngưỡng GPA Khá")
    kha_drl: int = Field(default=80, description="Ngưỡng Điểm rèn luyện Khá")
    kha_reward: str = Field(default="80% học phí", description="Mức khen thưởng Khá")
    trung_binh_gpa: float = Field(default=2.00, description="Ngưỡng GPA Trung bình")
    warning_gpa_sem1: float = Field(default=0.80, description="Ngưỡng GPA cảnh báo học vụ học kỳ 1")
    warning_gpa_next: float = Field(default=1.00, description="Ngưỡng GPA cảnh báo học vụ các học kỳ tiếp theo")
    warning_max_f_credits: int = Field(default=24, description="Số tín chỉ F tối đa bị cảnh báo học vụ")


class GpaConfigModel(BaseModel):
    """Master GPA and Academic standing configuration persisted in MongoDB."""

    config_id: str = Field(default="ntu_gpa_config", description="Mã định danh cấu hình công thức")
    process_weight: int = Field(default=40, ge=0, le=100, description="Trọng số điểm quá trình %")
    final_weight: int = Field(default=60, ge=0, le=100, description="Trọng số điểm thi kết thúc học phần %")
    grade_scale: List[GradeScaleItem] = Field(default_factory=list, description="Danh sách quy đổi thang điểm")
    scholarship_rules: ScholarshipRules = Field(default_factory=ScholarshipRules, description="Quy chế học bổng và cảnh báo")
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Thời điểm cập nhật cấu hình",
    )
