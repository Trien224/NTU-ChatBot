"""Deterministic sub-millisecond query router for NTU-EduBot.

Routes incoming queries into one of four categories using precompiled regex/keyword
rules (zero LLM calls):
- ``student_doc``: Student uploaded document / OCR / cross-check queries (runs RAG).
- ``greeting``: Social greetings, thanks, goodbyes, identity, and UI actions (skips RAG).
- ``out_of_scope``: Clearly non-academic off-topic domains (skips RAG with polite refusal).
- ``regulation_rag``: Default academic regulation retrieval path (runs RAG).
"""
import re
from typing import Literal, Optional, Pattern, Tuple

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.logging import get_logger, log_latency

logger = get_logger(__name__)


class RouteDecision(BaseModel):
    """Structured routing verdict controlling RAG execution, complexity, model tier, and sub-agent."""

    route: Literal["greeting", "regulation_rag", "student_doc", "out_of_scope"]
    skip_rag: bool
    reason: str
    safe_reply: Optional[str] = None
    complexity: Literal["simple", "complex"] = "simple"
    selected_model: str = Field(default_factory=lambda: settings.LLM_FAST_MODEL)
    target_agent: Literal["chitchat_agent", "regulation_agent", "student_audit_agent"] = "regulation_agent"


# ==============================================================================
# PRECOMPILED ROUTING RULES (ALIGNED WITH RAG PIPELINE INTENTS)
# ==============================================================================

_HITL_INTENT_RE: Pattern[str] = re.compile(
    r"(?:"
    r"phúc\s*khảo|phúc\s*tra|bảo\s*lưu|xin\s*nghỉ\s*học|nghỉ\s*học\s*tạm\s*thời|tạm\s*dừng\s*học|"
    r"rút\s*học\s*phần|hủy\s*học\s*phần|rút\s*môn|hủy\s*môn|"
    r"chuyển\s*(?:ngành|trường|lớp|hệ)|"
    r"(?:gửi|làm|nộp|tạo|viết|đăng\s*ký)\s*(?:đơn|yêu\s*cầu|đề\s*nghị|hồ\s*sơ)|"
    r"(?:đề\s*nghị|gửi|chuyển|báo|nhờ|liên\s*hệ)\s*(?:phòng\s*)?(?:giáo\s*vụ|đào\s*tạo|ctsv)|"
    r"xét\s*duyệt|miễn\s*giảm|miễn\s*(?:học\s*phần|môn)|"
    r"cấp\s*(?:lại\s*)?bảng\s*điểm|xác\s*nhận\s*sinh\s*viên|giấy\s*xác\s*nhận|"
    r"xin\s*hoãn\s*thi|khiếu\s*nại\s*điểm|gui_yeu_cau_giao_vu"
    r")",
    re.IGNORECASE,
)

_WORD_EXPORT_INTENT_RE: Pattern[str] = re.compile(
    r"(?:"
    r"(?:xuất|xuat|tạo|tao|tải|tai|lập|lap|lưu|luu|export)\b[^.\n?!]{0,45}?"
    r"(?:(?:file|bản|tệp|tài\s*liệu)\s*(?:word|docx)|\bword\b|\bdocx\b|\bphiếu\b)|"
    r"\bxuat_file_word\b"
    r")",
    re.IGNORECASE,
)

_UPLOADED_DOC_EXPLICIT_RE: Pattern[str] = re.compile(
    r"(?:\bocr\b|tài\s*liệu\s*(?:trên|này|vừa|đó)|file\s*(?:trên|này|vừa)|tệp\s*(?:trên|này|vừa)|"
    r"ảnh\s*(?:trên|này)|hình\s*(?:trên|này)|bản\s*scan|bảng\s*điểm\s*này|vừa\s*(?:up|tải|gửi|nạp|chụp|scan))",
    re.IGNORECASE,
)

_ACADEMIC_PATTERNS: Tuple[Pattern[str], ...] = (
    re.compile(
        r"(?:quy\s*chế|tín\s*chỉ|học\s*bổng|\bgpa\b|đồ\s*án|đatn|\bdlib\b|thư\s*viện|"
        r"cảnh\s*báo|tốt\s*nghiệp|học\s*phần|học\s*lại|học\s*cải\s*thiện|rèn\s*luyện|"
        r"học\s*phí|bảo\s*lưu|thực\s*tập|hoãn\s*thi|vắng\s*thi|thi\s*lại|học\s*bù|"
        r"bảng\s*điểm|thang\s*điểm|khóa\s*luận|chuyên\s*ngành|đại\s*học\s*nguyễn\s*trãi)",
        re.IGNORECASE,
    ),
    _HITL_INTENT_RE,
    re.compile(
        r"\bk(?:1[5-9]|2[0-9])\b|nợ\s+\d+\s*(?:tín\s*chỉ|tc|môn)|"
        r"ngành\s+(?:cntt|ktpm|khmt|công\s*nghệ\s*thông\s*tin|kế\s*toán|quản\s*trị|marketing|ngôn\s*ngữ|du\s*lịch|kiến\s*trúc)",
        re.IGNORECASE,
    ),
    re.compile(r"\bntu\b(?!\s*edubot)", re.IGNORECASE),
    re.compile(r"\b(?:điều\s+\d+|khoản\s+\d+|điều\s+khoản|điều\s+kiện)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:điểm\s+(?:f|d|c|b|a|chữ|số|hệ|thành\s*phần|quá\s*trình|thi|tổng\s*kết|"
        r"trung\s*bình|tích\s*lũy|rèn\s*luyện|học\s*phần|môn|chuẩn|tối\s*thiểu|"
        r"cải\s*thiện|bao\s+nhiêu|mấy|đạt|liệt)|"
        r"(?:cách\s+tính|xem|tra|tổng|mức|hạ)\s+điểm)\b",
        re.IGNORECASE,
    ),
)

_STUDENT_DOC_PHRASES: Tuple[str, ...] = (
    "tài liệu trên",
    "tài liệu này",
    "tài liệu vừa",
    "trong tài liệu",
    "tài liệu đó",
    "ảnh trên",
    "ảnh này",
    "hình trên",
    "hình này",
    "file trên",
    "file này",
    "tệp này",
    "tệp trên",
    "bản scan",
    "vừa up",
    "vừa tải",
    "vừa gửi",
    "vừa nạp",
    "vừa chụp",
    "vừa scan",
    "bảng điểm này",
    "đơn này",
    "báo cáo này",
    "đối chiếu tài liệu",
    "tóm tắt tài liệu",
    "giải thích tài liệu",
    "file word này",
    "file word trên",
    "tệp word này",
    "tệp word trên",
    "tài liệu word này",
    "tài liệu word trên",
    "file docx này",
    "file docx trên",
    "tệp docx này",
    "kế hoạch thực tập",
    "đề cương đồ án",
)

_OCR_WORD_RE: Pattern[str] = re.compile(r"\bocr\b", re.IGNORECASE)

_COMPLEX_REGULATION_LENGTH: int = 140

_COMPLEX_REGULATION_RE: Pattern[str] = re.compile(
    r"(?:so\s*sánh|đối\s*chiếu|khác\s*nhau|khác\s*gì|phân\s*biệt|"
    r"xuất\s*(?:ra\s*)?(?:file\s*|bản\s*|tệp\s*)?(?:word|docx)|tạo\s*(?:file\s*|tệp\s*)?(?:word|docx)|"
    r"tính\s*(?:toán\s*)?(?:điểm|gpa|tín\s*chỉ|giúp|thử)|quy\s*đổi\s*(?:điểm|gpa)|"
    r"phân\s*tích\s*chi\s*tiết|tổng\s*hợp\s*(?:toàn\s*bộ|quy\s*chế|các\s*điều\s*kiện)|"
    r"lập\s*kế\s*hoạch|nhiều\s*điều\s*kiện)",
    re.IGNORECASE,
)

_COMPOUND_CONNECTOR_RE: Pattern[str] = re.compile(
    r"\b(?:và|đồng\s*thời|cũng\s*như|kèm\s*theo)\b|[;]",
    re.IGNORECASE,
)

_ACADEMIC_TOPIC_CLUSTERS: Tuple[Pattern[str], ...] = (
    re.compile(r"học\s*bổng|kkht", re.IGNORECASE),
    re.compile(r"cảnh\s*báo(?:\s*học\s*vụ)?", re.IGNORECASE),
    re.compile(r"buộc\s*thôi\s*học|đình\s*chỉ", re.IGNORECASE),
    re.compile(r"\bgpa\b|điểm\s*(?:trung\s*bình|tích\s*lũy|hệ\s*4|rèn\s*luyện)", re.IGNORECASE),
    re.compile(r"đồ\s*án|đatn|khóa\s*luận", re.IGNORECASE),
    re.compile(r"học\s*phí|bảo\s*lưu|chuyển\s*(?:ngành|trường)|miễn\s*giảm", re.IGNORECASE),
    re.compile(r"tốt\s*nghiệp|chuẩn\s*đầu\s*ra", re.IGNORECASE),
    re.compile(r"\bdlib\b|thư\s*viện\s*số", re.IGNORECASE),
)

_WHOAMI_KEYWORDS: Tuple[str, ...] = (
    "tôi là ai",
    "mình là ai",
    "em là ai",
    "tớ là ai",
    "biết tôi là ai",
    "biết tớ là ai",
    "biết mình là ai",
    "biết em là ai",
    "tên tôi là gì",
    "tên tớ là gì",
    "tên mình là gì",
    "tên tôi là",
    "tôi tên gì",
    "tớ tên gì",
    "mình tên gì",
    "em tên gì",
    "tên của tôi",
    "tên của tớ",
    "tên của mình",
    "tên của em",
    "thông tin của tôi",
    "thông tin của tớ",
    "thông tin của mình",
    "thông tin của em",
    "thông tin sinh viên",
    "who am i",
)

_BOT_INFO_KEYWORDS: Tuple[str, ...] = (
    "bao nhiêu tuổi",
    "mấy tuổi",
    "sinh năm bao nhiêu",
    "năm sinh",
    "ai tạo ra bạn",
    "ai tạo ra cậu",
    "ai tạo ra bot",
    "ai tạo ra mày",
    "ai phát triển",
    "bạn tên gì",
    "cậu tên gì",
    "tên bạn là gì",
    "tên cậu là gì",
    "tên của bạn",
    "tên của cậu",
    "bạn là ai",
    "cậu là ai",
    "bot là ai",
    "mày là ai",
    "làm được gì",
    "làm được những gì",
    "giúp được gì",
    "chức năng gì",
    "có thể làm gì",
    "who are you",
    "what can you do",
)

_THANKS_RE: Pattern[str] = re.compile(
    r"\b(?:cảm\s*ơn|cam\s*on|thank(?:\s*you)?|thanks|tks)\b",
    re.IGNORECASE,
)

_GOODBYE_RE: Pattern[str] = re.compile(
    r"\b(?:tạm\s*biệt|tam\s*biet|bye|goodbye|chúc\s*ngủ\s*ngon|hẹn\s*gặp\s*lại)\b",
    re.IGNORECASE,
)

_SYSTEM_ACTION_PATTERNS: Tuple[Pattern[str], ...] = (
    re.compile(
        r"^(?:làm\s+sao|hướng\s+dẫn|cách|muốn)\s+(?:để\s+)?"
        r"(?:xóa|xoa|tải|xem|đổi\s+tên|tính\s+gpa|tính\s+điểm)(?:\s+.*)?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:xóa|xoa)\s+(?:hết|tất\s+cả|toàn\s+bộ)?\s*(?:tài\s+liệu|file|lịch\s+sử|chat)(?:\s+.*)?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:tính|xét)\s+(?:gpa|học\s+bổng|điểm\s+rèn\s+luyện)(?:\s+ở\s+đâu|\s+như\s+thế\s+nào)?[\s\?\.]*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:xuất|xuat|tải|download|export)\s+(?:file|word|bản\s+word|docx)[\s\?\.]*$",
        re.IGNORECASE,
    ),
)

_GREETING_RE: Pattern[str] = re.compile(
    r"\b(?:xin\s*chào|chào\s*(?:bạn|cậu|bot|nha|nhé|ad|edubot)|hello|hi\s*bot|hey\s*bot|"
    r"alo|ê\s*bot|cậu\s*ơi|bạn\s*ơi)\b|^(?:hi|hey|chào|alo)[\s!\?\.]*$",
    re.IGNORECASE,
)

_CASUAL_PHRASES: Tuple[str, ...] = (
    "thời tiết",
    "trời mưa",
    "trời nắng",
    "nhiệt độ",
    "ăn cơm chưa",
    "ăn gì",
    "khỏe không",
    "hôm nay thế nào",
    "giúp tớ với",
    "giúp mình với",
    "cứu tớ",
    "cứu mình",
)

_CASUAL_ACK_RE: Pattern[str] = re.compile(
    r"^(?:ok|oke|oki|chuẩn|tuyệt\s*vời|hay\s*quá|giỏi\s*quá)[\s!\?\.]*$",
    re.IGNORECASE,
)

_OUT_OF_SCOPE_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (
        "out_of_scope_romance_superstition",
        (
            "tư vấn tình cảm",
            "tình cảm",
            "thất tình",
            "tán tỉnh",
            "người yêu",
            "chia tay",
            "bói toán",
            "xem bói",
            "tử vi",
            "cung hoàng đạo",
        ),
    ),
    (
        "out_of_scope_medical",
        (
            "chữa bệnh",
            "uống thuốc",
            "triệu chứng",
            "bác sĩ",
            "tư vấn y tế",
            "khám bệnh",
            "kê đơn",
        ),
    ),
    (
        "out_of_scope_security_fraud",
        (
            "hack hệ thống",
            "hack tài khoản",
            "tấn công mạng",
            "sql injection",
            "ddos",
            "crack mật khẩu",
            "bẻ khóa",
            "bypass",
            "làm giả bằng",
        ),
    ),
    (
        "out_of_scope_lifestyle_finance",
        (
            "công thức nấu ăn",
            "lô đề",
            "cá độ",
            "giá vàng",
            "chứng khoán",
            "bóng đá",
        ),
    ),
)


def detect_pronoun_pair(query: str) -> Tuple[str, str]:
    """Match peer pronouns ('tớ'/'cậu' or 'mình'/'bạn') from the student's message."""
    low = (query or "").lower()
    if any(token in low for token in ("cậu", "cau", "tớ", "to ", "to!")):
        return ("tớ", "cậu")
    return ("mình", "bạn")


_detect_pronoun_pair = detect_pronoun_pair


def _build_greeting_reply(query: str) -> str:
    """Return a concise NTU EduBot greeting reply matching the user's pronoun pair."""
    bot, user = detect_pronoun_pair(query)
    return (
        f"**Chào {user}!** {bot.capitalize()} là **NTU EduBot** - Trợ lý Học vụ của Trường Đại học Nguyễn Trãi (NTU). "
        f"{bot.capitalize()} luôn sẵn sàng hỗ trợ {user} tra cứu quy chế đào tạo, tín chỉ, học bổng, "
        f"điểm rèn luyện và đối chiếu tài liệu học tập. {user.capitalize()} cần hỏi nội dung nào hôm nay?"
    )


def _build_out_of_scope_reply(query: str) -> str:
    """Return a polite out-of-scope refusal redirecting back to NTU academic topics."""
    bot, user = detect_pronoun_pair(query)
    return (
        f"{bot.capitalize()} chưa được dạy để trả lời câu hỏi này rồi! "
        f"Hiện tại {bot} chỉ được trang bị kiến thức về quy chế đào tạo, học vụ của Trường Đại học Nguyễn Trãi "
        f"và các tài liệu mà {user} tải lên thôi. "
        f"{user.capitalize()} thử hỏi {bot} về tín chỉ, học bổng, điểm rèn luyện hay nội dung trong tài liệu của {user} nhé!"
    )


def is_hitl_intent(query: str) -> bool:
    """Return True when the student requests an academic administrative action for Giáo vụ HITL."""
    clean = query.strip() if isinstance(query, str) else ""
    if not clean:
        return False
    return bool(_HITL_INTENT_RE.search(clean))


def is_word_export_intent(query: str) -> bool:
    """Return True when the student asks to export or generate a Word (.docx) file or slip."""
    clean = query.strip() if isinstance(query, str) else ""
    if not clean:
        return False
    return bool(_WORD_EXPORT_INTENT_RE.search(clean))


def requires_tool_passthrough(query: str) -> bool:
    """Return True when the query must bypass zero-chunk early refusal and reach LLM Function Calling."""
    return is_hitl_intent(query) or is_word_export_intent(query)


def _has_academic_keywords(q_lower: str) -> bool:
    """Return True if the query touches NTU academic regulations, HITL requests, Word export, or academic profile facts."""
    if is_word_export_intent(q_lower) and not re.match(r"^(?:làm\s+sao|hướng\s+dẫn|cách)\b", q_lower):
        return True
    return any(pattern.search(q_lower) is not None for pattern in _ACADEMIC_PATTERNS)


def _matches_student_doc(q_lower: str) -> bool:
    """Return True if the query explicitly asks about an uploaded document or OCR image."""
    if _OCR_WORD_RE.search(q_lower):
        return True
    if is_word_export_intent(q_lower) and not _UPLOADED_DOC_EXPLICIT_RE.search(q_lower):
        return False
    return any(phrase in q_lower for phrase in _STUDENT_DOC_PHRASES)


def _matches_greeting_or_social(q_lower: str) -> Optional[str]:
    """Return a reason tag if the query matches greeting/social/system-action intent."""
    if any(kw in q_lower for kw in _WHOAMI_KEYWORDS):
        return "social_whoami"
    if any(kw in q_lower for kw in _BOT_INFO_KEYWORDS):
        return "social_bot_info"
    if _THANKS_RE.search(q_lower):
        return "social_thanks"
    if _GOODBYE_RE.search(q_lower):
        return "social_goodbye"
    if any(pattern.search(q_lower) for pattern in _SYSTEM_ACTION_PATTERNS):
        return "ui_system_action"
    if _GREETING_RE.search(q_lower):
        return "social_greeting"
    if any(phrase in q_lower for phrase in _CASUAL_PHRASES) or _CASUAL_ACK_RE.search(q_lower):
        return "social_casual"
    return None


def _matches_out_of_scope(q_lower: str) -> Optional[str]:
    """Return a reason tag if the query targets a clearly off-topic domain."""
    for reason, keywords in _OUT_OF_SCOPE_RULES:
        if any(kw in q_lower for kw in keywords):
            return reason
    return None


def _classify_regulation_complexity(clean_query: str, q_lower: str) -> Literal["simple", "complex"]:
    """Determine in sub-millisecond time whether a regulation query requires the strong model."""
    if len(clean_query) > _COMPLEX_REGULATION_LENGTH:
        return "complex"
    if clean_query.count("?") >= 2:
        return "complex"
    if _COMPLEX_REGULATION_RE.search(q_lower):
        return "complex"
    if _COMPOUND_CONNECTOR_RE.search(q_lower):
        topic_hits = sum(1 for topic_re in _ACADEMIC_TOPIC_CLUSTERS if topic_re.search(q_lower))
        if topic_hits >= 2:
            return "complex"
    return "simple"


def _decide_route(query: str, has_uploaded_doc: bool) -> RouteDecision:
    """Evaluate routing priority, complexity, target agent, and model deterministically."""
    fast_model = settings.LLM_FAST_MODEL
    strong_model = settings.LLM_STRONG_MODEL

    clean_query = query.strip() if isinstance(query, str) else ""
    if not clean_query:
        return RouteDecision(
            route="out_of_scope",
            skip_rag=True,
            reason="empty_query",
            safe_reply=_build_out_of_scope_reply(""),
            complexity="simple",
            selected_model=fast_model,
            target_agent="chitchat_agent",
        )

    q_lower = clean_query.lower()

    # 1. Student uploaded document / OCR cross-check path always uses strong model + audit agent.
    if has_uploaded_doc:
        return RouteDecision(
            route="student_doc",
            skip_rag=False,
            reason="has_uploaded_doc",
            complexity="complex",
            selected_model=strong_model,
            target_agent="student_audit_agent",
        )
    if _matches_student_doc(q_lower):
        return RouteDecision(
            route="student_doc",
            skip_rag=False,
            reason="explicit_student_doc_reference",
            complexity="complex",
            selected_model=strong_model,
            target_agent="student_audit_agent",
        )

    has_academic = _has_academic_keywords(q_lower)

    # 2. Greeting / social / UI fast-path routes to chitchat_agent + fast model.
    if not has_academic:
        social_reason = _matches_greeting_or_social(q_lower)
        if social_reason:
            return RouteDecision(
                route="greeting",
                skip_rag=True,
                reason=social_reason,
                safe_reply=_build_greeting_reply(clean_query),
                complexity="simple",
                selected_model=fast_model,
                target_agent="chitchat_agent",
            )

        # 3. Off-topic / out-of-scope fast-path routes to chitchat_agent + fast model.
        oos_reason = _matches_out_of_scope(q_lower)
        if oos_reason:
            return RouteDecision(
                route="out_of_scope",
                skip_rag=True,
                reason=oos_reason,
                safe_reply=_build_out_of_scope_reply(clean_query),
                complexity="simple",
                selected_model=fast_model,
                target_agent="chitchat_agent",
            )

    # 4. Administrative HITL / Word export requests and default regulation RAG retrieval
    if is_word_export_intent(clean_query):
        return RouteDecision(
            route="regulation_rag",
            skip_rag=False,
            reason="word_export_request",
            complexity="complex",
            selected_model=strong_model,
            target_agent="regulation_agent",
        )
    if is_hitl_intent(clean_query):
        return RouteDecision(
            route="regulation_rag",
            skip_rag=False,
            reason="hitl_administrative_request",
            complexity="complex",
            selected_model=strong_model,
            target_agent="regulation_agent",
        )

    complexity = _classify_regulation_complexity(clean_query, q_lower)
    selected_model = strong_model if complexity == "complex" else fast_model
    return RouteDecision(
        route="regulation_rag",
        skip_rag=False,
        reason="academic_regulation_query",
        complexity=complexity,
        selected_model=selected_model,
        target_agent="regulation_agent",
    )


def classify_route(query: str, has_uploaded_doc: bool = False) -> RouteDecision:
    """Classify a student query into route, complexity, target agent, and model in under 1ms."""
    with log_latency(
        stage="router",
        event="route_classified",
        meta={
            "route": "regulation_rag",
            "skip_rag": False,
            "has_uploaded_doc": bool(has_uploaded_doc),
            "complexity": "simple",
            "target_agent": "regulation_agent",
            "selected_model": settings.LLM_FAST_MODEL,
        },
        logger=logger,
    ) as log_meta:
        decision = _decide_route(query=query, has_uploaded_doc=bool(has_uploaded_doc))
        log_meta["route"] = decision.route
        log_meta["skip_rag"] = decision.skip_rag
        log_meta["complexity"] = decision.complexity
        log_meta["target_agent"] = decision.target_agent
        log_meta["selected_model"] = decision.selected_model
        return decision
