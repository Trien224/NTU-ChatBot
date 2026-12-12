"""Tool registry, Gemini FunctionDeclarations, Pydantic validation, and dispatch."""
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Sequence, Type

from google.genai import types
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
)

from app.core.logging import get_logger
from app.services.agent.tools.context import ToolContext
from app.services.agent.tools.handlers import (
    doc_file_sinh_vien,
    gui_yeu_cau_giao_vu,
    tra_cuu_cau_hinh_gpa,
    tra_quy_che,
    xuat_file_word,
)

__all__ = [
    "TraQuyCheArgs",
    "DocFileSinhVienArgs",
    "XuatFileWordArgs",
    "TraCuuCauHinhGpaArgs",
    "GuiYeuCauGiaoVuArgs",
    "TOOL_DECLARATIONS",
    "get_gemini_tools",
    "dispatch_tool",
]

logger = get_logger(__name__)


class TraQuyCheArgs(BaseModel):
    """Validated argument schema for tra_quy_che."""

    model_config = ConfigDict(extra="ignore")

    query: str = Field(..., min_length=1)
    category: Literal["all", "rules", "datn", "dlib", "general"] = "all"

    @field_validator("query", mode="after")
    @classmethod
    def _validate_query(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("Từ khóa tra cứu quy chế không được để trống")
        return clean

    @field_validator("category", mode="before")
    @classmethod
    def _normalize_category(cls, value: Any) -> Any:
        if value is None:
            return "all"
        if isinstance(value, str):
            return value.strip().lower()
        return value


class DocFileSinhVienArgs(BaseModel):
    """Validated argument schema for doc_file_sinh_vien."""

    model_config = ConfigDict(extra="ignore")

    query: str = Field(..., min_length=1)
    doc_id: Optional[str] = None

    @field_validator("query", mode="after")
    @classmethod
    def _validate_query(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("Nội dung truy vấn tài liệu không được để trống")
        return clean

    @field_validator("doc_id", mode="before")
    @classmethod
    def _normalize_doc_id(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, str):
            clean = value.strip()
            return clean or None
        return value


class XuatFileWordArgs(BaseModel):
    """Validated argument schema for xuat_file_word."""

    model_config = ConfigDict(extra="ignore")

    title: str = Field(..., min_length=1)
    content_markdown: str = Field(..., min_length=1)

    @field_validator("title", "content_markdown", mode="after")
    @classmethod
    def _validate_non_empty(cls, value: str, info: ValidationInfo) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError(f"Trường '{info.field_name}' không được để trống")
        return clean


class TraCuuCauHinhGpaArgs(BaseModel):
    """Validated argument schema for tra_cuu_cau_hinh_gpa."""

    model_config = ConfigDict(extra="ignore")


class GuiYeuCauGiaoVuArgs(BaseModel):
    """Validated argument schema for gui_yeu_cau_giao_vu (student_id comes strictly from ToolContext)."""

    model_config = ConfigDict(extra="ignore")

    action_type: str = Field(..., min_length=1, max_length=64)
    summary: str = Field(..., min_length=3, max_length=500)
    details: str = Field(default="", max_length=3000)

    @field_validator("action_type", "summary", mode="after")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError(f"Trường '{info.field_name}' không được để trống")
        return clean

    @field_validator("details", mode="before")
    @classmethod
    def _normalize_details(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()


TOOL_DECLARATIONS: List[types.FunctionDeclaration] = [
    types.FunctionDeclaration(
        name="tra_quy_che",
        description=(
            "Tra cứu quy chế đào tạo đại học, học bổng, cảnh báo học vụ, "
            "quy định đồ án tốt nghiệp (ĐATN) và hướng dẫn thư viện số (DLib) "
            "chính thức của Trường Đại học Nguyễn Trãi (NTU)."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "query": types.Schema(
                    type=types.Type.STRING,
                    description=(
                        "Từ khóa hoặc câu hỏi cụ thể cần tra cứu trong văn bản "
                        "quy chế chính thức của NTU."
                    ),
                ),
                "category": types.Schema(
                    type=types.Type.STRING,
                    enum=["all", "rules", "datn", "dlib", "general"],
                    description=(
                        "Phạm vi danh mục tài liệu: 'all' (tất cả), 'rules' (quy chế "
                        "đào tạo), 'datn' (đồ án tốt nghiệp), 'dlib' (thư viện số), "
                        "'general' (thông tin chung). Mặc định là 'all'."
                    ),
                ),
            },
            required=["query"],
        ),
    ),
    types.FunctionDeclaration(
        name="doc_file_sinh_vien",
        description=(
            "Tìm kiếm và đọc nội dung các tài liệu, bảng điểm, đề cương hoặc "
            "báo cáo cá nhân do chính sinh viên hiện tại đã tải lên hệ thống "
            "để đối chiếu hoặc tóm tắt."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "query": types.Schema(
                    type=types.Type.STRING,
                    description=(
                        "Nội dung hoặc từ khóa cần tìm trong tài liệu cá nhân "
                        "của sinh viên."
                    ),
                ),
                "doc_id": types.Schema(
                    type=types.Type.STRING,
                    description=(
                        "Mã định danh tài liệu cụ thể nếu chỉ muốn đọc từ một tệp "
                        "đã tải lên; bỏ trống để tìm trên toàn bộ tài liệu hiện có."
                    ),
                ),
            },
            required=["query"],
        ),
    ),
    types.FunctionDeclaration(
        name="xuat_file_word",
        description=(
            "Xuất nội dung báo cáo, kế hoạch học tập, bảng tính GPA hoặc bản "
            "đối chiếu quy chế từ định dạng Markdown ra tệp Word (.docx) để "
            "sinh viên tải về."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "title": types.Schema(
                    type=types.Type.STRING,
                    description=(
                        "Tiêu đề chính của tài liệu Word cần xuất (dùng để đặt tên "
                        "tệp và tiêu đề đầu trang)."
                    ),
                ),
                "content_markdown": types.Schema(
                    type=types.Type.STRING,
                    description=(
                        "Nội dung tài liệu định dạng Markdown (hỗ trợ tiêu đề #, ##, "
                        "###, danh sách gạch đầu dòng, chữ đậm **...** và bảng |...|)."
                    ),
                ),
            },
            required=["title", "content_markdown"],
        ),
    ),
    types.FunctionDeclaration(
        name="tra_cuu_cau_hinh_gpa",
        description=(
            "Tra cứu cấu hình công thức tính điểm học phần, thang quy đổi điểm "
            "chữ/thang 4 (GPA), ngưỡng xét học bổng khuyến khích học tập và "
            "ngưỡng cảnh báo học vụ hiện hành của Trường Đại học Nguyễn Trãi."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={},
        ),
    ),
    types.FunctionDeclaration(
        name="gui_yeu_cau_giao_vu",
        description=(
            "Gửi yêu cầu xử lý thủ tục học vụ quan trọng không thể hoàn tác tới "
            "Phòng Giáo vụ để xét duyệt (Human-in-the-Loop), ví dụ: phúc khảo bài thi "
            "(phuc_khao), bảo lưu kết quả học tập (bao_luu), xin cấp bảng điểm "
            "(cap_bang_diem), hoãn thi hoặc miễn học phần. Yêu cầu luôn ở trạng thái "
            "chờ phê duyệt, không tự động duyệt."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "action_type": types.Schema(
                    type=types.Type.STRING,
                    description=(
                        "Loại thủ tục cần gửi Giáo vụ duyệt, ví dụ: 'phuc_khao', "
                        "'bao_luu', 'cap_bang_diem', 'hoan_thi', 'mien_hoc_phan'."
                    ),
                ),
                "summary": types.Schema(
                    type=types.Type.STRING,
                    description="Tóm tắt ngắn gọn nội dung yêu cầu học vụ cần Giáo vụ phê duyệt.",
                ),
                "details": types.Schema(
                    type=types.Type.STRING,
                    description=(
                        "Thông tin chi tiết bổ sung (tên môn học, mã học phần, học kỳ, "
                        "lý do hoặc số lượng bản sao cần cấp)."
                    ),
                ),
            },
            required=["action_type", "summary"],
        ),
    ),
]


@dataclass(frozen=True)
class _ToolSpec:
    """Internal binding between a tool's Pydantic schema and async handler."""

    args_model: Type[BaseModel]
    handler: Callable[..., Awaitable[Dict[str, Any]]]


_TOOL_REGISTRY: Dict[str, _ToolSpec] = {
    "tra_quy_che": _ToolSpec(args_model=TraQuyCheArgs, handler=tra_quy_che),
    "doc_file_sinh_vien": _ToolSpec(
        args_model=DocFileSinhVienArgs,
        handler=doc_file_sinh_vien,
    ),
    "xuat_file_word": _ToolSpec(args_model=XuatFileWordArgs, handler=xuat_file_word),
    "tra_cuu_cau_hinh_gpa": _ToolSpec(
        args_model=TraCuuCauHinhGpaArgs,
        handler=tra_cuu_cau_hinh_gpa,
    ),
    "gui_yeu_cau_giao_vu": _ToolSpec(
        args_model=GuiYeuCauGiaoVuArgs,
        handler=gui_yeu_cau_giao_vu,
    ),
}


def get_gemini_tools(allowed_tools: Optional[Sequence[str]] = None) -> List[types.Tool]:
    """Return Gemini Tool objects filtered to allowed_tools (all tools when None)."""
    if allowed_tools is None:
        return [types.Tool(function_declarations=list(TOOL_DECLARATIONS))]

    allowed_set = {name.strip() for name in allowed_tools if isinstance(name, str) and name.strip()}
    if not allowed_set:
        return []

    filtered = [decl for decl in TOOL_DECLARATIONS if decl.name in allowed_set]
    if not filtered:
        return []
    return [types.Tool(function_declarations=filtered)]


async def dispatch_tool(
    name: str,
    args: Optional[Dict[str, Any]],
    ctx: ToolContext,
) -> Dict[str, Any]:
    """Validate tool name/arguments and execute the handler with server-side ToolContext."""
    tool_key = name.strip() if isinstance(name, str) else ""
    spec = _TOOL_REGISTRY.get(tool_key)
    if spec is None:
        logger.warning(
            "Unknown tool requested: %s",
            name,
            extra={
                "stage": "tool_call",
                "event": "tool_dispatch_unknown",
                "status": "error",
                "meta": {"tool": str(name), "ok": False},
            },
        )
        return {
            "ok": False,
            "data": None,
            "error": f"Tool không tồn tại: {name}",
        }

    if args is not None and not isinstance(args, dict):
        logger.warning(
            "Non-dict arguments received for tool '%s'",
            tool_key,
            extra={
                "stage": "tool_call",
                "event": "tool_dispatch_invalid_args",
                "status": "error",
                "meta": {
                    "tool": tool_key,
                    "ok": False,
                    "args_type": type(args).__name__,
                },
            },
        )
        return {
            "ok": False,
            "data": None,
            "error": "Tham số tool phải là một object (dict) hợp lệ",
        }

    try:
        validated = spec.args_model.model_validate(args or {})
    except ValidationError as exc:
        err = "; ".join(
            f"{'.'.join(str(loc) for loc in item.get('loc', ())) or 'args'}: "
            f"{item.get('msg', 'invalid')}"
            for item in exc.errors()
        )
        logger.warning(
            "Validation error for tool '%s'",
            tool_key,
            extra={
                "stage": "tool_call",
                "event": "tool_dispatch_validation_error",
                "status": "error",
                "meta": {
                    "tool": tool_key,
                    "ok": False,
                    "error_count": exc.error_count(),
                },
            },
        )
        return {
            "ok": False,
            "data": None,
            "error": f"Tham số không hợp lệ cho tool '{tool_key}': {err}",
        }

    safe_ctx = ctx if isinstance(ctx, ToolContext) else ToolContext()
    try:
        return await spec.handler(**validated.model_dump(), ctx=safe_ctx)
    except Exception as exc:
        logger.error(
            "Unhandled error dispatching tool '%s': %s",
            tool_key,
            exc,
            exc_info=True,
            extra={
                "stage": "tool_call",
                "event": f"tool_{tool_key}_dispatch_error",
                "status": "error",
                "meta": {"tool": tool_key, "ok": False},
            },
        )
        return {"ok": False, "data": None, "error": str(exc)}
