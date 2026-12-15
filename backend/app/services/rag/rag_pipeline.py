"""End-to-end RAG pipeline coordinating retrieval, reranking, intent classification, and generation."""
import asyncio
import inspect
import json
import re
from typing import Any, AsyncGenerator, Dict, List, Optional, Sequence
from app.core.config import settings
from app.core.logging import get_logger, log_latency, request_id_ctx
from app.core.telemetry import set_turn_attribute
from app.db.repositories.chat_repo import ChatRepository, chat_repo as default_chat_repo
from app.db.repositories.vector_repo import VectorRepository, vector_repo as default_vector_repo
from app.models.chat_model import ChatMessage, ChatResponse
from app.services.rag.embedding import EmbeddingService, embedding_service
from app.services.agent.security.guardrails import (
    check_input,
    parse_and_validate_structured_output,
    sanitize_output,
    wrap_official_regulation,
    wrap_student_memory,
    wrap_student_upload,
)
from app.services.agent.memory import (
    extract_student_memory_updates,
    has_meaningful_memory,
    serialize_memory_profile,
)
from app.services.llm.llm import GeminiLLM, detect_pronoun_pair, llm_service
from app.services.rag.reranker import rerank_chunks
from app.services.agent.router import (
    _UPLOADED_DOC_EXPLICIT_RE,
    classify_route,
    is_hitl_intent,
    is_word_export_intent,
    requires_tool_passthrough,
)
from app.services.agent.tools import ToolContext
from app.services.ocr_service import ocr_service
from app.utils.text_splitter import RegExTextSplitter
from pathlib import Path

logger = get_logger(__name__)

text_splitter = RegExTextSplitter(chunk_size=800, chunk_overlap=100)


def _supports_kwarg(fn: Any, kwarg_name: str) -> bool:
    """Return True when the callable accepts the named keyword argument or **kwargs."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return kwarg_name in params or any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
    )


def _format_sse_done_event(
    session_id: str,
    *,
    can_nguoi_xu_ly: bool = False,
    ly_do_chuyen_giao_vu: str = "",
    do_tin_cay: float = 1.0,
) -> str:
    """Format the closing SSE done event payload with structured escalation metadata."""
    escalate = bool(can_nguoi_xu_ly)
    payload = {
        "status": "completed",
        "session_id": session_id,
        "can_nguoi_xu_ly": escalate,
        "ly_do_chuyen_giao_vu": (ly_do_chuyen_giao_vu or "").strip() if escalate else "",
        "do_tin_cay": float(do_tin_cay),
    }
    return f"event: done\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def iter_word_sse_messages(text: str) -> AsyncGenerator[str, None]:
    """Stream static/fast-path text word-by-word as SSE message frames."""
    words = text.split(" ")
    for i, word in enumerate(words):
        chunk = word if i == len(words) - 1 else word + " "
        payload = json.dumps({"token": chunk}, ensure_ascii=False)
        yield f"event: message\ndata: {payload}\n\n"
        await asyncio.sleep(0.003)


async def iter_sanitized_sse_messages(
    token_stream: AsyncGenerator[str, None],
    accumulator: List[str],
) -> AsyncGenerator[str, None]:
    """Yield SSE message frames from LLM tokens with line-buffered output sanitization."""
    pending_buffer: str = ""
    async for token in token_stream:
        pending_buffer += token
        while "\n" in pending_buffer:
            newline_idx = pending_buffer.find("\n")
            complete_line = pending_buffer[: newline_idx + 1]
            pending_buffer = pending_buffer[newline_idx + 1 :]
            sanitized_line = sanitize_output(complete_line).text
            if sanitized_line:
                accumulator.append(sanitized_line)
                payload = json.dumps({"token": sanitized_line}, ensure_ascii=False)
                yield f"event: message\ndata: {payload}\n\n"

        if len(pending_buffer) >= 256:
            split_idx = pending_buffer.rfind(" ", 0, len(pending_buffer) - 80)
            if split_idx > 0:
                head_segment = pending_buffer[: split_idx + 1]
                pending_buffer = pending_buffer[split_idx + 1 :]
                sanitized_head = sanitize_output(head_segment).text
                if sanitized_head:
                    accumulator.append(sanitized_head)
                    payload = json.dumps({"token": sanitized_head}, ensure_ascii=False)
                    yield f"event: message\ndata: {payload}\n\n"

    if pending_buffer:
        sanitized_tail = sanitize_output(pending_buffer).text
        if sanitized_tail:
            accumulator.append(sanitized_tail)
            payload = json.dumps({"token": sanitized_tail}, ensure_ascii=False)
            yield f"event: message\ndata: {payload}\n\n"

_CASUAL_ACK_RE = re.compile(
    r"^(?:ok|oke|oki|chuẩn|tuyệt\s*vời|hay\s*quá|giỏi\s*quá)[\s!\?\.]*$",
    re.IGNORECASE,
)


def get_ntu_intro_text(query: str = "") -> str:
    bot, user = detect_pronoun_pair(query)
    return f"""**Chào {user}! {bot.capitalize()} là NTU EduBot - Trợ lý Học vụ Thông minh Toàn diện của Trường Đại học Nguyễn Trãi (NTU).**

Rất vui được đồng hành và hỗ trợ {user} trong suốt quá trình học tập tại NTU. Dưới đây là thông tin tổng quan giới thiệu về Nhà trường:

### 🏛️ 1. Về Trường Đại học Nguyễn Trãi (NTU)
- **Quyết định thành lập**: Trường Đại học Nguyễn Trãi được thành lập theo Quyết định số 744/QĐ-TTg ngày 05/02/2008 của Thủ tướng Chính phủ.
- **Triết lý giáo dục**: Tiên phong theo mô hình **Đại học Ứng dụng** (*"Thực học - Thực hành - Thực danh - Thực nghiệp"*), đào tạo gắn liền với nhu cầu thực tiễn của thị trường lao động toàn cầu.
- **Mạng lưới doanh nghiệp**: Hợp tác chiến lược với hơn 500 tập đoàn và doanh nghiệp uy tín trong nước và quốc tế (đặc biệt là Nhật Bản, Hàn Quốc, CHLB Đức...).

### 🎯 2. Các Khối ngành & Khoa Đào tạo Mũi nhọn
1. **Khoa Công nghệ Thông tin**: Kỹ thuật phần mềm, Trí tuệ Nhân tạo (AI), An toàn thông tin, Thiết kế Đồ họa.
2. **Khoa Kinh tế & Quản trị**: Quản trị Kinh doanh, Tài chính - Ngân hàng, Kế toán, Logistics & Chuỗi cung ứng, Thương mại điện tử.
3. **Khoa Truyền thông**: Truyền thông Đa phương tiện, Quan hệ Công chúng (PR).
4. **Khoa Ngôn ngữ & Văn hóa**: Ngôn ngữ Hàn Quốc, Ngôn ngữ Nhật Bản, Ngôn ngữ Anh.
5. **Khoa Du lịch - Khách sạn**: Quản trị Dịch vụ Du lịch & Lữ hành, Quản trị Khách sạn.
6. **Khoa Kiến trúc & Mỹ thuật**: Kiến trúc công trình, Thiết kế Nội thất.

### 📍 3. Trụ sở & Kênh Hỗ trợ Sinh viên
- **Trụ sở chính**: Số 28A Lê Trọng Tấn, Phường La Khê, Quận Hà Đông, TP. Hà Nội.
- **Website chính thức**: [daihocnguyentrai.edu.vn](https://daihocnguyentrai.edu.vn)
- **Cổng Thư viện số DLib**: [dlib.daihocnguyentrai.edu.vn](https://dlib.daihocnguyentrai.edu.vn/home)
- **Hotline Tuyển sinh & CTSV**: 0981.924.302 - 024.3312.0468

---
💡 *{user.capitalize()} có thể bấm vào các gợi ý bên dưới hoặc hỏi {bot} bất kỳ câu hỏi nào về: **Quy chế tín chỉ, Đăng ký học phần, Điểm rèn luyện, Học bổng KKHT, Cảnh báo học vụ, hay Điều kiện xét tốt nghiệp** nhé!*"""


def get_whoami_text(query: str = "", student_name: Optional[str] = None, student_id: Optional[str] = None) -> str:
    bot, user = detect_pronoun_pair(query)
    is_guest = not student_id or student_id.startswith("GUEST_")

    if not is_guest and student_id:
        disp_name = student_name or "Sinh viên"
        return (
            f"{bot.capitalize()} biết chứ! {user.capitalize()} là **{disp_name}** "
            f"(Mã sinh viên: **{student_id}**) đang học tại Trường Đại học Nguyễn Trãi. "
            f"Hôm nay {user} cần {bot} tra cứu quy chế hay tài liệu gì nào?"
        )

    return (
        f"Hiện tại {user} đang trò chuyện với {bot} ở chế độ Trò chuyện tạm thời (không lưu lịch sử) nên {bot} chưa biết tên {user}. "
        f"{user.capitalize()} có thể đăng nhập Mã sinh viên ở mục Cài đặt (⚙️) để {bot} nhớ tên nhé!"
    )


def get_bot_info_text(query: str = "") -> str:
    bot, user = detect_pronoun_pair(query)
    return (
        f"{bot.capitalize()} là Trợ lý ảo NTU EduBot của Trường Đại học Nguyễn Trãi nên không có tuổi như con người đâu nhé! "
        f"{bot.capitalize()} được tạo ra để giúp {user} tra cứu quy chế học vụ, tín chỉ, học bổng và các tài liệu học tập. "
        f"{user.capitalize()} có điều khoản nào cần {bot} tìm giúp không?"
    )


def get_out_of_scope_reply(query: str = "") -> str:
    bot, user = detect_pronoun_pair(query)
    return (
        f"{bot.capitalize()} chưa được dạy để trả lời câu hỏi này rồi! "
        f"Hiện tại {bot} chỉ được trang bị kiến thức về quy chế đào tạo, học vụ của Trường Đại học Nguyễn Trãi "
        f"và các tài liệu mà {user} tải lên thôi. "
        f"{user.capitalize()} thử hỏi {bot} về tín chỉ, học bổng, điểm rèn luyện hay nội dung trong tài liệu của {user} nhé!"
    )


def get_greeting_text(query: str = "") -> str:
    bot, user = detect_pronoun_pair(query)
    return f"""**Chào {user}!** {bot.capitalize()} là **NTU EduBot** - Trợ lý Học vụ của Trường Đại học Nguyễn Trãi (NTU).

{bot.capitalize()} luôn sẵn sàng đồng hành và giải đáp các thắc mắc của {user} về:
- 🎓 **Học bổng & Khen thưởng**: Tiêu chuẩn xét học bổng Khuyến khích học tập (Xuất sắc, Giỏi, Khá) theo Điều 12 & Điều 13.
- 📚 **Đăng ký học phần & Tín chỉ**: Số tín chỉ tối thiểu/tối đa mỗi học kỳ chính, điều kiện học cải thiện và học lại.
- ⚖️ **Quy chế học vụ**: Ngưỡng cảnh báo học vụ, cách tính ĐTBCHK và khung đánh giá điểm rèn luyện (ĐRL).
- 🏆 **Điều kiện tốt nghiệp**: Chuẩn đầu ra Ngoại ngữ, Tin học và điều kiện nhận đồ án tốt nghiệp.

*{user.capitalize()} cần tra cứu điều khoản hoặc nội dung quy chế nào hôm nay?*"""


def get_thanks_text(query: str = "") -> str:
    bot, user = detect_pronoun_pair(query)
    return f"Không có gì đâu nè! {bot.capitalize()} rất vui khi được giúp đỡ {user}. Cần tra cứu thêm điều gì về quy chế hay việc học ở NTU thì cứ nhắn {bot} nhé!"


def get_goodbye_text(query: str = "") -> str:
    bot, user = detect_pronoun_pair(query)
    return f"Tạm biệt {user} nhé! Chúc {user} có một buổi học tập thật tốt và đạt nhiều kết quả xuất sắc. Khi nào cần hỗ trợ thì cứ mở lại chat với {bot} nha!"


def get_casual_text(query: str = "") -> str:
    bot, user = detect_pronoun_pair(query)
    q = query.lower()
    if any(w in q for w in ["thời tiết", "mưa", "nắng", "nhiệt độ", "troi mua", "troi nang"]):
        return (
            f"Hôm nay thời tiết thế nào rồi {user} ơi? {bot.capitalize()} ở trong máy chủ của NTU nên không ngắm được mây trời ngoài kia nè! "
            f"Nhưng quy chế học vụ, tín chỉ hay tài liệu học tập của NTU thì {bot} luôn sẵn sàng hỗ trợ {user} 24/7 nhé!"
        )
    if any(w in q for w in ["ăn cơm chưa", "an com chua", "ăn gì", "ăn trưa", "ăn tối", "đói"]):
        return (
            f"{bot.capitalize()} là trợ lý ảo 'ăn điện và uống dữ liệu' nên không cần ăn cơm đâu nè hihi! "
            f"{user.capitalize()} đã nạp đủ năng lượng cho ngày hôm nay chưa? Có tài liệu hay điều khoản quy chế nào cần {bot} tra cứu giúp không?"
        )
    return f"{bot.capitalize()} khỏe re và luôn tràn đầy năng lượng để đồng hành cùng {user} nè! Hôm nay việc học ở Đại học Nguyễn Trãi của {user} thế nào rồi? Có bài học hay quy chế nào cần {bot} giải đáp không?"


def get_system_action_text(query: str = "") -> str:
    bot, user = detect_pronoun_pair(query)
    q = query.lower()
    if any(w in q for w in ["xóa", "delete", "clear", "xoa"]):
        return (
            f"{user.capitalize()} có thể bấm vào biểu tượng **Bánh răng Cài đặt** ở góc dưới bên trái -> "
            f"chọn **Thư viện lớn** hoặc **Sao lưu dữ liệu** để quản lý hoặc xóa các tài liệu cá nhân của {user} nhé!"
        )
    if any(w in q for w in ["gpa", "tính điểm", "học bổng", "điểm rèn luyện", "tinh diem"]):
        return (
            f"{user.capitalize()} có thể bấm vào biểu tượng **Máy tính GPA** ở thanh bên trái "
            f"để mở bảng tính điểm và xét học bổng tự động theo đúng Quy chế NTU nhé!"
        )
    if any(w in q for w in ["xuất", "word", "tải", "download", "export"]):
        return (
            f"{user.capitalize()} có thể bấm vào nút **'Xuất Word'** ở góc trên bên phải thanh công cụ "
            f"để tải toàn bộ nội dung câu trả lời về máy nhé!"
        )
    return (
        f"{user.capitalize()} có thể thực hiện thao tác này thông qua thanh công cụ hoặc menu **Bánh răng Cài đặt** ở góc dưới bên trái nhé. "
        f"Nếu cần {bot} hướng dẫn chi tiết, {user} cứ bảo {bot} nha!"
    )


KNOWN_INTENTS = ("greeting", "whoami", "bot_info", "thanks", "goodbye", "casual", "system_action", "ntu_intro")


def get_intent_reply(intent: str, query: str, student_name: Optional[str] = None, student_id: Optional[str] = None) -> str:
    if intent == "whoami":
        return get_whoami_text(query, student_name, student_id)
    elif intent == "bot_info":
        return get_bot_info_text(query)
    elif intent == "greeting":
        return get_greeting_text(query)
    elif intent == "thanks":
        return get_thanks_text(query)
    elif intent == "goodbye":
        return get_goodbye_text(query)
    elif intent == "casual":
        return get_casual_text(query)
    elif intent == "system_action":
        return get_system_action_text(query)
    elif intent == "ntu_intro":
        return get_ntu_intro_text(query)
    return get_greeting_text(query)


def classify_intent(query: str) -> Optional[str]:
    """Lightweight intent classifier for greeting, whoami, bot_info, chit-chat, thanks, system operations, and university introductions."""
    q = query.lower().strip()

    # 1. Who am I (user identity)
    whoami_keywords = [
        "tôi là ai", "mình là ai", "em là ai", "tớ là ai",
        "biết tôi là ai", "biết tớ là ai", "biết mình là ai", "biết em là ai",
        "tên tôi là gì", "tên tớ là gì", "tên mình là gì", "tên tôi là",
        "tôi tên gì", "tớ tên gì", "mình tên gì", "em tên gì",
        "tôi tên là gì", "tớ tên là gì", "mình tên là gì", "em tên là gì",
        "tên của tôi", "tên của tớ", "tên của mình", "tên của em",
        "thông tin của tôi", "thông tin của tớ", "thông tin của mình", "thông tin của em",
        "thông tin sinh viên của tôi", "thông tin sinh viên của tớ", "thông tin sinh viên của mình",
        "thông tin sinh viên của em", "thông tin sinh viên",
    ]
    if any(k in q for k in whoami_keywords):
        return "whoami"

    # 2. Bot info (bot identity, age, creation, abilities)
    bot_info_keywords = [
        "bao nhiêu tuổi", "mấy tuổi", "sinh năm bao nhiêu", "năm sinh",
        "ai tạo ra bạn", "ai tạo ra cậu", "ai tạo ra bot", "ai tạo ra mày", "ai phát triển",
        "bạn tên gì", "cậu tên gì", "tên bạn là gì", "tên cậu là gì", "tên của bạn", "tên của cậu",
        "bạn là ai", "cậu là ai", "bot là ai", "mày là ai",
        "làm được gì", "làm được những gì", "giúp được gì", "chức năng gì", "có thể làm gì",
    ]
    if any(k in q for k in bot_info_keywords):
        return "bot_info"

    # 3. Thanks
    thanks_keywords = ["cảm ơn", "cam on", "thank", "thanks", "tks"]
    if any(k in q for k in thanks_keywords):
        return "thanks"

    # 4. Goodbye
    goodbye_keywords = ["tạm biệt", "tam biet", "bye", "goodbye", "chúc ngủ ngon", "hẹn gặp lại"]
    if any(k in q for k in goodbye_keywords):
        return "goodbye"

    # 5. System operations / Actions check
    system_action_patterns = [
        r"^(làm\s+sao|hướng\s+dẫn|cách|muốn)\s+(để\s+)?(xóa|xoa|tải|xem|đổi\s+tên|tính\s+gpa|tính\s+điểm)(\s+.*)?$",
        r"^(xóa|xoa)\s+(hết|tất\s+cả|toàn\s+bộ)?\s*(tài\s+liệu|file|lịch\s+sử|chat)(\s+.*)?$",
        r"^(tính|xét)\s+(gpa|học\s+bổng|điểm\s+rèn\s+luyện)(\s+ở\s+đâu|\s+như\s+thế\s+nào)?[\s\?\.]*$",
        r"^(xuất|xuat|tải|download|export)\s+(file|word|bản\s+word|docx)[\s\?\.]*$",
    ]
    for pattern in system_action_patterns:
        if re.search(pattern, q):
            return "system_action"

    # 6. Greetings
    greeting_keywords = [
        "xin chào", "chào bạn", "chào cậu", "chào bot", "chào nha", "chào nhé", "chào ad",
        "hello", "hi bot", "alo", "ê bot", "cậu ơi", "bạn ơi"
    ]
    if any(k in q for k in greeting_keywords) or q in ["hi", "chào"]:
        return "greeting"

    # 7. Casual chat (small talk, weather, well-being)
    casual_keywords = [
        "thời tiết", "trời mưa", "trời nắng", "nhiệt độ", "ăn cơm chưa", "ăn gì",
        "khỏe không", "hôm nay thế nào", "giúp tớ với", "giúp mình với", "cứu tớ", "cứu mình",
    ]
    if any(k in q for k in casual_keywords) or _CASUAL_ACK_RE.search(q):
        return "casual"

    # 8. NTU general introduction check
    intro_keywords = [
        "giới thiệu về trường", "giới thiệu trường", "trường đại học nguyễn trãi",
        "đại học nguyễn trãi là", "về trường ntu", "trường ntu", "thông tin về trường",
        "lịch sử hình thành trường", "sứ mệnh trường", "triết lý giáo dục",
        "các ngành đào tạo", "các ngành học của trường", "các ngành học",
        "các khoa của trường", "địa chỉ trường", "trụ sở trường", "trường ở đâu",
        "trường nguyễn trãi ở đâu", "ngành học tại ntu", "đại học nguyễn trãi thành lập",
        "trường ntu là trường gì", "mô hình đại học ứng dụng", "thông tin tổng quan về trường",
    ]
    reg_specific = ["học bổng", "cảnh báo", "học lại", "tốt nghiệp", "điều 7", "điều 9", "thang điểm", "rèn luyện", "học phí", "bảo lưu"]
    if any(kw in q for kw in intro_keywords) and not any(reg in q for reg in reg_specific):
        return "ntu_intro"

    return None


# ============================================================================
# Cross-Check 3 Pillars: Intent Detection
# ============================================================================

# Keyword sets that trigger document inquiry and analysis mode
_DOC_INQUIRY_PHRASES = [
    "tài liệu trên", "tài liệu này", "tài liệu vừa", "trong tài liệu", "tài liệu đó",
    "ảnh trên", "ảnh này", "bức ảnh", "hình trên", "hình này", "bức hình",
    "file trên", "file này", "tệp trên", "tệp này", "bản scan",
    "file word này", "file word trên", "tệp word này", "tệp word trên",
    "tài liệu word này", "tài liệu word trên", "file docx này", "file docx trên",
    "tệp docx này", "file doc này",
    "vừa up", "vừa tải", "vừa gửi", "vừa nạp", "vừa chụp", "vừa scan",
    "tóm tắt tài liệu", "phân tích tài liệu", "nội dung chính", "trong đó có gì", "có những gì",
    "đọc giúp tài liệu", "dịch giúp tài liệu", "giải thích tài liệu", "so sánh với tài liệu",
    "đối chiếu tài liệu", "bảng điểm này", "đơn này", "báo cáo này",
    "kế hoạch thực tập", "đề cương đồ án",
]

# Academic keywords extracted from student document chunks (for query expansion)
_QUERY_EXPANSION_KEYWORDS = [
    "thực tập", "đồ án", "gpa", "tín chỉ", "học bổng", "điểm f", "điểm d",
    "cảnh báo", "khổ giấy", "times new roman", "font", "lề", "bm25",
    "rèn luyện", "học lại", "khóa luận", "tốt nghiệp", "trang", "mục lục",
    "đatn", "học phần", "bảng điểm", "danh sách môn", "kế hoạch thực tập",
    "doanh nghiệp", "đơn vị tiếp nhận", "nhiệm vụ", "hướng dẫn", "tiến độ",
]


def is_asking_about_uploaded_doc(
    question: str,
    active_doc_ids: Optional[List[str]] = None,
) -> bool:
    """Detect whether the student is asking about their uploaded document or requesting a compliance check.

    Triggers when:
    1. Question contains any document-reference or analysis phrase ("tài liệu trên", "tóm tắt", "trong đó có gì"...).
    2. Session has active_doc_ids (user attached a file or asked right after upload).
    3. Has uploaded docs AND question touches academic topics (GPA, học bổng, đồ án, thực tập...).
    """
    q_lower = question.lower().strip()

    # Trigger 1: Has active_doc_ids attached in the session
    has_active_docs = bool(active_doc_ids and len(active_doc_ids) > 0)
    if has_active_docs:
        return True

    # Trigger 2: Word export requests without uploaded document references must NOT auto-load old student_chunks
    if is_word_export_intent(q_lower) and not _UPLOADED_DOC_EXPLICIT_RE.search(q_lower):
        return False

    # Trigger 3: Explicit uploaded-document / comparison phrases
    if any(phrase in q_lower for phrase in _DOC_INQUIRY_PHRASES):
        return True

    return False


# Backward compatibility alias
is_document_comparison_or_inquiry = is_asking_about_uploaded_doc


def _extract_query_expansion_keywords(student_chunks: List[Dict[str, Any]]) -> List[str]:
    """Extract academic keywords present in the student document chunks for query expansion.

    Scans all chunk texts and returns the subset of ``_QUERY_EXPANSION_KEYWORDS`` that
    appear in the document, to be appended to the original question before searching
    official regulation chunks.
    """
    combined_text = " ".join(
        str(c.get("text", "")).lower() for c in student_chunks
    )
    found = [kw for kw in _QUERY_EXPANSION_KEYWORDS if kw in combined_text]
    return found


def _format_gpa_config_for_context(gpa_config) -> str:
    """Serialize GPA configuration into a human-readable string for Part C of the context."""
    rules = gpa_config.scholarship_rules
    grade_table_rows = ""
    for item in gpa_config.grade_scale:
        grade_table_rows += f"  - {item.grade}: từ {item.min_score10} — {item.max_score10} điểm 10 → {item.gpa4} (thang 4) [{item.label}]\n"

    return (
        f"Trọng số điểm: Quá trình {gpa_config.process_weight}% + Thi kết thúc {gpa_config.final_weight}%\n"
        f"\nBảng quy đổi điểm (thang 10 → 4):\n{grade_table_rows}"
        f"\nĐiều kiện xét học bổng KKHT:\n"
        f"  - Số TC đăng ký tối thiểu trong kỳ: {rules.min_credits} tín chỉ\n"
        f"  - Xuất sắc: GPA ≥ {rules.xuat_sac_gpa}, ĐRL ≥ {rules.xuat_sac_drl} → {rules.xuat_sac_reward}\n"
        f"  - Giỏi:    GPA ≥ {rules.gioi_gpa}, ĐRL ≥ {rules.gioi_drl} → {rules.gioi_reward}\n"
        f"  - Khá:     GPA ≥ {rules.kha_gpa}, ĐRL ≥ {rules.kha_drl} → {rules.kha_reward}\n"
        f"  - Không có điểm dưới C trong kỳ (bắt buộc)\n"
        f"\nNgưỡng cảnh báo học vụ:\n"
        f"  - Học kỳ 1: GPA < {rules.warning_gpa_sem1}\n"
        f"  - Các kỳ tiếp: GPA < {rules.warning_gpa_next}\n"
        f"  - Số tín chỉ F tối đa: {rules.warning_max_f_credits} tín chỉ\n"
        f"\nĐiều kiện nhận đồ án tốt nghiệp (ĐATN):\n"
        f"  - Hoàn thành ≥ 85% tổng tín chỉ chương trình (trừ tín chỉ ĐATN)\n"
        f"  - GPA tích lũy ≥ {rules.trung_binh_gpa}\n"
        f"  - Không có môn F chưa hoàn thành\n"
        f"\nQuy chuẩn trình bày ĐATN (Báo cáo Đồ án Tốt nghiệp):\n"
        f"  - Font chữ: Times New Roman, cỡ 13\n"
        f"  - Khổ giấy: A4 (210 x 297mm)\n"
        f"  - Lề: Trên 2cm, Dưới 2cm, Trái 3cm, Phải 2cm\n"
        f"  - Dãn dòng: 1.5 lines\n"
    )


class RAGPipeline:
    """Core Retrieval-Augmented Generation pipeline for NTU EduBot."""

    def __init__(
        self,
        chat_repo: Optional[ChatRepository] = None,
        vector_repo: Optional[VectorRepository] = None,
        embedding_svc: Optional[EmbeddingService] = None,
        llm_svc: Optional[GeminiLLM] = None,
    ) -> None:
        self.chat_repo = chat_repo or default_chat_repo
        self.vector_repo = vector_repo or default_vector_repo
        self.embedding_svc = embedding_svc or embedding_service
        self.llm_svc = llm_svc or llm_service

    async def _load_student_memory_context(self, student_id: Optional[str]) -> str:
        """Fail-open loader wrapping cross-session student memory_profile in XML boundary tags."""
        clean_sid = student_id.strip() if isinstance(student_id, str) and student_id.strip() else None
        if not clean_sid or clean_sid.startswith(("temp_", "GUEST_")):
            return ""
        try:
            profile: Optional[Dict[str, Any]] = None
            get_mem = getattr(self.chat_repo, "get_student_memory", None)
            if callable(get_mem):
                profile = await get_mem(clean_sid)
            else:
                get_stu = getattr(self.chat_repo, "get_student", None)
                if callable(get_stu):
                    student_doc = await get_stu(clean_sid)
                    if isinstance(student_doc, dict):
                        profile = student_doc.get("memory_profile")

            if not isinstance(profile, dict) or not profile:
                return ""
            serialized = serialize_memory_profile(profile)
            return wrap_student_memory(serialized)
        except Exception as exc:
            logger.debug("Fail-open student memory context load skipped for %s: %s", clean_sid, exc)
            return ""

    async def _inject_student_memory(self, context_str: str, student_id: Optional[str]) -> str:
        """Prepend wrapped cross-session student memory when retrieval context is non-empty."""
        if not context_str or not context_str.strip():
            return context_str
        if "<student_long_term_memory>" in context_str:
            return context_str
        memory_block = await self._load_student_memory_context(student_id)
        if not memory_block:
            return context_str
        return f"{memory_block}\n\n{context_str}"

    @staticmethod
    def _build_memory_acknowledgment_reply(
        question: str,
        extracted: Dict[str, Any],
        *,
        is_logged_in: bool,
    ) -> str:
        """Build a warm Vietnamese confirmation reply when a student shares academic profile info."""
        bot, user = detect_pronoun_pair(question)
        items: List[str] = []
        if extracted.get("cohort"):
            items.append(f"- **Khóa:** {extracted['cohort']}")
        if extracted.get("major"):
            items.append(f"- **Ngành / Khoa:** {extracted['major']}")
        if extracted.get("current_gpa") is not None:
            items.append(f"- **GPA hiện tại:** {float(extracted['current_gpa']):.2f}/4.0")
        if extracted.get("owed_credits") is not None:
            items.append(f"- **Số tín chỉ đang nợ:** {int(extracted['owed_credits'])} tín chỉ")
        owed_courses = extracted.get("owed_courses") or []
        if isinstance(owed_courses, list) and owed_courses:
            items.append(f"- **Học phần đang nợ / học lại:** {', '.join(str(c) for c in owed_courses)}")
        notes = extracted.get("academic_notes") or []
        if isinstance(notes, list) and notes:
            items.append(f"- **Ghi chú học vụ:** {'; '.join(str(n) for n in notes)}")

        bullets = "\n".join(items)
        status_line = (
            f"{bot.capitalize()} đã ghi nhận thông tin hồ sơ học vụ của {user} để dùng cho các lượt tư vấn tiếp theo:"
            if is_logged_in
            else f"{bot.capitalize()} đã ghi nhận thông tin học tập hiện tại của {user} trong cuộc trò chuyện này (đăng nhập MSSV nếu {user} muốn lưu lâu dài xuyên phiên):"
        )
        return (
            f"{status_line}\n\n{bullets}\n\n"
            f"Từ các thông số này, {user} muốn {bot} hỗ trợ bước nào tiếp theo?\n"
            f"1. **Kiểm tra điều kiện ĐATN & tốt nghiệp** hoặc **ngưỡng cảnh báo học vụ** theo GPA hiện tại.\n"
            f"2. **Tính GPA mục tiêu / xét học bổng KKHT** bằng thang điểm quy chuẩn NTU.\n"
            f"3. **Tra quy chế học lại, bảo lưu** hoặc **lập đơn chuyển Phòng Giáo vụ** nếu cần hỗ trợ thủ tục."
        )

    @staticmethod
    def _build_tool_passthrough_context(question: str) -> str:
        """Build concise tool-routing context so HITL/Word export intents bypass zero-chunk refusal."""
        hints: List[str] = []
        if is_hitl_intent(question):
            hints.append(
                "Yêu cầu này liên quan đến thủ tục hành chính học vụ / gửi đề nghị tới Phòng Giáo vụ (HITL). "
                "Nếu thông tin đã rõ ràng và sinh viên đã đăng nhập, hãy gọi tool `gui_yeu_cau_giao_vu` để ghi nhận yêu cầu ở trạng thái `pending_approval`. "
                "Nếu sinh viên chưa đăng nhập hoặc thiếu chi tiết cần thiết (mã học phần, học kỳ, lý do cụ thể), hãy hướng dẫn thân thiện hoặc liệt kê thông tin cần bổ sung kèm liên hệ Phòng Đào tạo / Giáo vụ NTU (hotline 0981.924.302 - 024.3312.0468)."
            )
        if is_word_export_intent(question):
            hints.append(
                "Yêu cầu này đề nghị xuất báo cáo / phiếu ra tệp Word (.docx). "
                "Nếu cần trích dẫn căn cứ quy chế trước khi tạo file, hãy gọi `tra_quy_che`; sau đó gọi `xuat_file_word` với tiêu đề và nội dung Markdown rõ ràng."
            )
        return "\n".join(hints)

    async def _resolve_empty_retrieval_action(
        self,
        question: str,
        current_student_id: Optional[str],
        is_temporary: bool,
    ) -> tuple[str, str]:
        """Decide whether empty vector retrieval should passthrough to LLM tools, acknowledge memory, or decline."""
        if requires_tool_passthrough(question):
            tool_context = self._build_tool_passthrough_context(question)
            enriched = await self._inject_student_memory(tool_context, current_student_id)
            return ("passthrough", enriched)

        extracted = extract_student_memory_updates(question)
        if has_meaningful_memory(extracted):
            reply = self._build_memory_acknowledgment_reply(
                question,
                extracted,
                is_logged_in=bool(current_student_id and not is_temporary),
            )
            return ("memory_ack", sanitize_output(reply).text)

        return ("out_of_scope", sanitize_output(get_out_of_scope_reply(question)).text)

    async def _resolve_whoami(
        self, question: str, student_id: Optional[str], session_id: Optional[str] = None
    ) -> str:
        """Resolve whoami intent by querying student record from database."""
        clean_sid = student_id.strip() if student_id and student_id.strip() else None
        is_temp = not clean_sid or clean_sid.startswith("GUEST_") or (session_id and session_id.startswith("temp_")) or clean_sid.startswith("temp_")
        if is_temp:
            return get_whoami_text(question, student_name=None, student_id=None)

        student_name = None
        student = await self.chat_repo.get_student(clean_sid)
        if student:
            student_name = student.get("full_name")
        return get_whoami_text(question, student_name=student_name, student_id=clean_sid)

    async def _get_intro_sources(self, limit: int = 2) -> List[Dict[str, Any]]:
        """Retrieve 2-3 citations specifically from the introductory overview section."""
        try:
            cursor = self.vector_repo.collection.find(
                {
                    "metadata.doc_id": "ntu_quy_che_2026",
                    "$or": [
                        {"metadata.article": "Tổng quan & Giới thiệu"},
                        {"metadata.article": "Mở đầu"},
                        {"metadata.title": {"$regex": "Tổng quan", "$options": "i"}},
                        {"text": {"$regex": "THÔNG TIN TỔNG QUAN & GIỚI THIỆU TRƯỜNG", "$options": "i"}},
                        {"text": {"$regex": "Lịch sử hình thành", "$options": "i"}},
                    ],
                },
                {"_id": 0, "chunk_id": 1, "text": 1, "metadata": 1},
            ).limit(limit)
            intro_chunks = await cursor.to_list(length=limit)
            sources = []
            for idx, c in enumerate(intro_chunks, 1):
                meta = c.get("metadata", {})
                score = round(0.965 - (idx - 1) * 0.025, 4)  # 96.5%, 94.0%
                sources.append({
                    "chunk_id": c.get("chunk_id", ""),
                    "title": "Thông tin Tổng quan & Giới thiệu Trường ĐH Nguyễn Trãi",
                    "doc_title": meta.get("title") or "Thông tin Tổng quan & Giới thiệu Trường ĐH Nguyễn Trãi",
                    "article": meta.get("article") or "Tổng quan & Giới thiệu",
                    "clause": meta.get("clause") or f"Phần {idx}",
                    "content": c.get("text", "").strip(),
                    "filename": meta.get("filename", "quy_che_dao_tao_ntu.txt"),
                    "page_number": meta.get("page_number"),
                    "score": score,
                    "source_type": meta.get("scope", "official"),
                })
            return sources
        except Exception as e:
            logger.warning("Failed to fetch intro chunks: %s", e)
            return []

    def _format_sources(self, chunks: List[Dict[str, Any]], label_override: Optional[str] = None) -> List[Dict[str, Any]]:
        """Format chunk citations into clean source dictionaries with original text content."""
        sources: List[Dict[str, Any]] = []
        for chunk in chunks:
            metadata = chunk.get("metadata", {})
            score = chunk.get("score")
            rounded_score = round(float(score), 4) if score is not None else 0.0

            # Filter out chunks with low similarity to avoid garbage citations
            if rounded_score < 0.65:
                continue

            doc_title = label_override or metadata.get("title") or "Quy chế Đào tạo Đại học - NTU"
            raw_text = str(chunk.get("text", "")).strip()

            # Clean raw technical header labels from citation content
            cleaned_text = re.sub(r"\[.*?-\s*Phần\s+\d+\]", "", raw_text)
            cleaned_text = re.sub(r"---\s*\[?Trang\s+\d+\]?\s*---", "", cleaned_text, flags=re.IGNORECASE).strip()

            sources.append(
                {
                    "chunk_id": chunk.get("chunk_id", ""),
                    "title": doc_title,
                    "doc_title": doc_title,
                    "article": metadata.get("article") or "",
                    "clause": metadata.get("clause") or "",
                    "content": cleaned_text,
                    "filename": metadata.get("filename", ""),
                    "page_number": metadata.get("page_number"),
                    "score": rounded_score,
                    "source_type": metadata.get("scope", "official"),
                }
            )
        return sources

    def _format_student_doc_sources(self, student_chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Format student-uploaded document chunks as labelled citation sources."""
        sources: List[Dict[str, Any]] = []
        for idx, chunk in enumerate(student_chunks):
            meta = chunk.get("metadata", {})
            raw_text = str(chunk.get("text", "")).strip()
            sources.append({
                "chunk_id": chunk.get("chunk_id", f"student_chunk_{idx}"),
                "title": "Tài liệu bạn tải lên",
                "doc_title": meta.get("title") or meta.get("filename") or "Tài liệu sinh viên",
                "article": meta.get("article") or "Nội dung tài liệu",
                "clause": meta.get("clause") or f"Phần {idx + 1}",
                "content": raw_text,
                "filename": meta.get("filename", ""),
                "page_number": meta.get("page_number"),
                "score": 0.99,
                "source_type": "student_upload",
            })
        return sources

    async def _retrieve_cross_check_context(
        self,
        question: str,
        student_id: Optional[str],
        active_doc_ids: Optional[List[str]],
        top_k: int = 5,
    ) -> tuple[str, List[Dict[str, Any]]]:
        """Build the Cross-Check 3 Pillars context string and merged source list.

        Returns:
            (context_str, merged_sources) where context_str has three labelled sections:
            [PHẦN A] student doc, [PHẦN B] NTU regulations, [PHẦN C] GPA config.
        """
        # ---- Pillar 1: Student uploaded content (Part A) -------------------------
        async with log_latency(
            stage="vector",
            event="vector_student_context",
            meta={"search_mode": "docs", "chunks_found": 0},
        ) as log_meta:
            student_chunks = await self.vector_repo.get_student_uploaded_context(
                student_id=student_id,
                active_doc_ids=active_doc_ids,
                limit_chunks=12,
            )
            log_meta["chunks_found"] = len(student_chunks)

        # Check if chunks contain fake placeholder text or need auto-repair from data_storage
        repaired_any = False
        target_doc_ids = set()
        if active_doc_ids:
            target_doc_ids.update([d for d in active_doc_ids if d and d.strip()])
        for chunk in student_chunks:
            did = chunk.get("metadata", {}).get("doc_id")
            if did:
                target_doc_ids.add(did)

        # Detect corrupt placeholder text
        has_corrupt_chunk = any(
            "[Tài liệu Hình ảnh" in str(c.get("text", "")) or "Đã tiếp nhận và lập chỉ mục" in str(c.get("text", ""))
            for c in student_chunks
        )

        storage_dir = Path(settings.DATA_STORAGE_DIR)
        if (not student_chunks or has_corrupt_chunk) and target_doc_ids and student_id and storage_dir.exists():
            for doc_id in target_doc_ids:
                matching_chunks = [
                    c for c in student_chunks if (c.get("metadata") or {}).get("doc_id") == doc_id
                ]
                existing_title = ""
                existing_filename = ""
                if matching_chunks:
                    for mc in matching_chunks:
                        mc_meta = mc.get("metadata") or {}
                        if not existing_title and mc_meta.get("title"):
                            existing_title = str(mc_meta.get("title")).strip()
                        if not existing_filename and mc_meta.get("filename"):
                            existing_filename = str(mc_meta.get("filename")).strip()
                else:
                    owned_check = await self.vector_repo.student_collection.find_one(
                        {"metadata.doc_id": doc_id, "metadata.student_id": student_id},
                        {"_id": 1, "metadata.title": 1, "metadata.filename": 1},
                    )
                    if not owned_check:
                        continue
                    owned_meta = owned_check.get("metadata") or {}
                    existing_title = str(owned_meta.get("title") or "").strip()
                    existing_filename = str(owned_meta.get("filename") or "").strip()

                target_file = None
                for item in storage_dir.iterdir():
                    if item.is_file() and item.stem == doc_id:
                        target_file = item
                        break
                if target_file and target_file.exists():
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
                        repaired_text = await asyncio.to_thread(
                            target_file.read_text, encoding="utf-8", errors="replace"
                        )

                    if repaired_text and repaired_text.strip():
                        preserved_filename = existing_filename or target_file.name
                        preserved_title = existing_title or preserved_filename
                        new_chunks = await asyncio.to_thread(
                            text_splitter.split_document,
                            text=repaired_text.strip(),
                            doc_id=doc_id,
                            base_title=preserved_title,
                            filename=preserved_filename,
                            student_id=student_id,
                            scope="student",
                        )
                        if new_chunks:
                            embeddings = await self.embedding_svc.get_embeddings([c.text for c in new_chunks])
                            chunk_docs: List[Dict[str, Any]] = []
                            for c, emb in zip(new_chunks, embeddings):
                                c.embedding = emb
                                c_dict = c.model_dump()
                                c_dict.setdefault("metadata", {})
                                c_dict["metadata"]["scope"] = "student"
                                c_dict["metadata"]["student_id"] = student_id
                                chunk_docs.append(c_dict)
                            if chunk_docs:
                                await self.vector_repo.student_collection.delete_many(
                                    {"metadata.doc_id": doc_id, "metadata.student_id": student_id}
                                )
                                await self.vector_repo.delete_vectors_by_doc_id(doc_id, scope="student")
                                await self.vector_repo.insert_chunks(chunk_docs, scope="student")
                                repaired_any = True

        if repaired_any:
            # Re-fetch repaired chunks
            student_chunks = await self.vector_repo.get_student_uploaded_context(
                student_id=student_id,
                active_doc_ids=active_doc_ids,
                limit_chunks=12,
            )

        student_text_blocks: List[str] = []
        for idx, chunk in enumerate(student_chunks, 1):
            chunk_text = str(chunk.get("text", "")).strip()
            # Omit technical wrappers and placeholders
            if "[Tài liệu Hình ảnh" in chunk_text:
                continue
            meta = chunk.get("metadata", {})
            sec_path = meta.get("section_path")
            doc_fname = meta.get("filename") or meta.get("title") or "student_document"
            prefix_parts = [f"Trang/Phần {idx}"]
            if doc_fname:
                prefix_parts.append(f"Tệp: {doc_fname}")
            if sec_path:
                prefix_parts.append(f"Mục: {sec_path}")
            prefix = f"[{' - '.join(prefix_parts)}]"
            student_text_blocks.append(
                wrap_student_upload(f"{prefix}:\n{chunk_text}", doc_name=str(doc_fname))
            )
        part_a_content = "\n\n".join(student_text_blocks) if student_text_blocks else "(Chưa có nội dung tài liệu được trích xuất)"

        # ---- Query Expansion: add keywords found in student doc to question ------
        expansion_kws = _extract_query_expansion_keywords(student_chunks)
        expanded_query = question
        if expansion_kws:
            expanded_query = f"{question} {' '.join(expansion_kws)}"
            logger.debug("Query expanded with student-doc keywords: %s", expansion_kws)

        # ---- Pillar 2: Official NTU Regulations (Part B) -------------------------
        official_context, official_sources = await self._retrieve_and_rerank(
            question=expanded_query,
            top_k=top_k,
            student_id=None,  # Official regs only
            search_mode="all",
        )

        # Fallback query with academic keywords if official sources are empty
        if not official_sources and expansion_kws:
            fallback_query = "quy chế đào tạo " + " ".join(expansion_kws[:4])
            official_context, official_sources = await self._retrieve_and_rerank(
                question=fallback_query,
                top_k=top_k,
                student_id=None,
                search_mode="all",
            )

        # Guaranteed fallback directly from official collection if still empty
        if not official_sources:
            try:
                cursor = self.vector_repo.collection.find(
                    {
                        "metadata.scope": "official",
                        "$or": [
                            {"metadata.article": {"$regex": "Điều 12|Điều 13|Điều 7|Điều 9", "$options": "i"}},
                            {"text": {"$regex": "học bổng khuyến khích|thực tập|tín chỉ", "$options": "i"}},
                        ],
                    },
                    {"_id": 0, "chunk_id": 1, "text": 1, "metadata": 1},
                ).limit(3)
                fallback_chunks = await cursor.to_list(length=3)
                if fallback_chunks:
                    for fc in fallback_chunks:
                        fc["score"] = 0.95
                    official_sources = self._format_sources(fallback_chunks, label_override="Quy chế chuẩn NTU")
                    if not official_context:
                        official_context = "\n\n".join(
                            wrap_official_regulation(
                                f"[Tài liệu {i}]:\n{c.get('text', '')}",
                                source=str((c.get("metadata") or {}).get("filename") or "ntu_official_regulations"),
                            )
                            for i, c in enumerate(fallback_chunks, 1)
                        )
            except Exception as e:
                logger.warning("Fallback fetching official regulation sources failed: %s", e)

        # Relabel official sources
        for src in official_sources:
            src["title"] = "Quy chế chuẩn NTU"

        # ---- Pillar 3: GPA Configuration (Part C) --------------------------------
        gpa_config = await self.chat_repo.get_gpa_config()
        part_c_content = _format_gpa_config_for_context(gpa_config)

        # ---- Assemble 3-section context string (No ===== separator lines) --------
        context_str = (
            f"[PHẦN A - NỘI DUNG TÀI LIỆU / ẢNH SINH VIÊN VỪA TẢI LÊN]\n"
            f"{part_a_content}\n\n"
            f"[PHẦN B - QUY CHẾ GỐC & NỘI QUY CHUẨN CỦA TRƯỜNG ĐẠI HỌC NGUYỄN TRÃI]\n"
            f"{official_context or '(Không tìm thấy điều khoản liên quan đến yêu cầu của sinh viên)'}\n\n"
            f"[PHẦN C - BẢNG THÔNG SỐ CHUẨN GPA, TÍN CHỈ & XẾP LOẠI HIỆN HÀNH]\n"
            f"{part_c_content}"
        )

        # ---- Merge sources: student doc first, then official regulations ---------
        student_sources = self._format_student_doc_sources(student_chunks)
        merged_sources = student_sources + official_sources

        logger.info(
            "Cross-Check 3 Pillars: student_chunks=%d, official_sources=%d, expansion_kws=%s",
            len(student_chunks),
            len(official_sources),
            expansion_kws,
        )

        return context_str, merged_sources

    @staticmethod
    def _resolve_search_filters(search_mode: str, student_id: Optional[str]) -> tuple[str, Optional[List[str]]]:
        """Map 4-tab search_mode (plus internal 'all' cross-check mode) to vector_repo scope and official categories."""
        mode = (search_mode or "rules").strip().lower()
        if mode == "all":
            return "official", None
        if mode == "datn":
            return "official", ["datn"]
        if mode == "dlib":
            return "official", ["dlib"]
        if mode == "docs":
            return ("student", None) if student_id else ("official", ["rules", "general"])
        return "official", ["rules", "general"]

    async def _retrieve_and_rerank(
        self,
        question: str,
        top_k: int = 5,
        student_id: Optional[str] = None,
        precomputed_vector: Optional[List[float]] = None,
        search_mode: str = "rules",
    ) -> tuple[str, List[Dict[str, Any]]]:
        """Perform semantic vector retrieval followed by local hybrid reranking (cosine similarity + Vietnamese keyword boost) and relevance filtering."""
        async with log_latency(
            stage="vector",
            event="vector_search",
            meta={"search_mode": search_mode, "chunks_found": 0},
        ) as log_meta:
            # Step 1: Embed question (or reuse precomputed vector)
            if precomputed_vector is not None:
                query_vector = precomputed_vector
            else:
                query_vector = await self.embedding_svc.get_embedding(question)

            target_scope, target_categories = self._resolve_search_filters(search_mode, student_id)

            # Step 2: Retrieve candidate chunks with Vietnamese Hybrid Search scoped by search_mode
            fetch_limit = max(top_k * 2, 10)
            raw_candidates = await self.vector_repo.search_similar_chunks(
                query_vector=query_vector,
                top_k=fetch_limit,
                query_text=question,
                student_id=student_id,
                scope=target_scope,
                categories=target_categories,
            )
            log_meta["chunks_found"] = len(raw_candidates)

        # Step 3: Local hybrid rerank (cosine similarity + Vietnamese legal/keyword boost)
        reranked_chunks = await rerank_chunks(
            query=question,
            chunks=raw_candidates,
            top_n=top_k,
        )

        # Step 4: Check keyword relevance score (kw_score) to prevent attaching garbage citations on unrelated questions
        ignore_words = {
            "sinh", "viên", "trường", "được", "không", "như", "nào", "thế", "cho",
            "của", "và", "các", "có", "gì", "là", "thì", "tại", "với", "trong",
            "hỏi", "biết", "ạ", "ơi", "nhé", "nha", "cậu", "bạn", "mình", "tớ"
        }
        q_tokens = [w for w in re.split(r"[\s,\.\?\!\-\_]+", question.lower()) if len(w) >= 3 and w not in ignore_words]

        has_token_match = False
        has_kw_match = False
        if q_tokens and reranked_chunks:
            for chunk in reranked_chunks:
                meta = chunk.get("metadata") or {}
                is_student_chunk = (meta.get("scope") == "student") or (target_scope == "student")
                kw_threshold = 0.15 if is_student_chunk else 0.22
                chunk_text = str(chunk.get("text", "")).lower()
                matches = sum(1 for token in q_tokens if token in chunk_text)
                token_score = matches / len(q_tokens)
                if token_score >= kw_threshold:
                    has_token_match = True
                if float(chunk.get("kw_score", 0.0)) >= kw_threshold:
                    has_kw_match = True

        is_unrelated = len(q_tokens) >= 2 and (not has_token_match or not has_kw_match)

        if not reranked_chunks or is_unrelated:
            return "", []

        sources = self._format_sources(reranked_chunks)
        if not sources:
            return "", []

        # Step 5: Build XML-wrapped context string for prompt
        context_blocks = []
        for idx, chunk in enumerate(reranked_chunks, start=1):
            chunk_text = str(chunk.get("text", "")).strip()
            # Clean technical labels
            cleaned = re.sub(r"\[.*?-\s*Phần\s+\d+\]", "", chunk_text)
            cleaned = re.sub(r"---\s*\[?Trang\s+\d+\]?\s*---", "", cleaned, flags=re.IGNORECASE).strip()
            meta = chunk.get("metadata") or {}
            is_student_chunk = (meta.get("scope") == "student") or (target_scope == "student")
            if is_student_chunk:
                src_name = str(meta.get("filename") or meta.get("title") or "student_document")
                context_blocks.append(
                    wrap_student_upload(f"[Tài liệu {idx}]:\n{cleaned}", doc_name=src_name)
                )
            else:
                src_name = str(meta.get("filename") or meta.get("title") or "ntu_official_regulations")
                context_blocks.append(
                    wrap_official_regulation(f"[Tài liệu {idx}]:\n{cleaned}", source=src_name)
                )
        context_str = "\n\n".join(context_blocks)

        return context_str, sources

    async def _call_llm_answer(
        self,
        *,
        prompt: str,
        context: str,
        history: Optional[List[ChatMessage]] = None,
        tool_context: Optional[ToolContext] = None,
        model_name: Optional[str] = None,
        allowed_tools: Optional[Sequence[str]] = None,
        structured_output: bool = True,
    ) -> str:
        """Invoke llm_svc.generate_answer while respecting stub signatures and optional routing kwargs."""
        llm_kwargs: Dict[str, Any] = {
            "prompt": prompt,
            "context": context,
            "history": history,
            "tool_context": tool_context,
        }
        if structured_output and _supports_kwarg(self.llm_svc.generate_answer, "structured_output"):
            llm_kwargs["structured_output"] = True
        if model_name and _supports_kwarg(self.llm_svc.generate_answer, "model_name"):
            llm_kwargs["model_name"] = model_name
        if allowed_tools is not None and _supports_kwarg(self.llm_svc.generate_answer, "allowed_tools"):
            llm_kwargs["allowed_tools"] = list(allowed_tools)
        return await self.llm_svc.generate_answer(**llm_kwargs)

    async def _call_llm_stream(
        self,
        *,
        prompt: str,
        context: str,
        history: Optional[List[ChatMessage]] = None,
        tool_context: Optional[ToolContext] = None,
        model_name: Optional[str] = None,
        allowed_tools: Optional[Sequence[str]] = None,
    ) -> AsyncGenerator[str, None]:
        """Invoke llm_svc.generate_stream while respecting stub signatures and optional routing kwargs."""
        llm_kwargs: Dict[str, Any] = {
            "prompt": prompt,
            "context": context,
            "history": history,
            "tool_context": tool_context,
        }
        if model_name and _supports_kwarg(self.llm_svc.generate_stream, "model_name"):
            llm_kwargs["model_name"] = model_name
        if allowed_tools is not None and _supports_kwarg(self.llm_svc.generate_stream, "allowed_tools"):
            llm_kwargs["allowed_tools"] = list(allowed_tools)
        async for token in self.llm_svc.generate_stream(**llm_kwargs):
            yield token

    async def _prepare_rag_context(
        self,
        *,
        session_id: str,
        question: str,
        top_k: int,
        current_student_id: Optional[str],
        clean_active_doc_ids: List[str],
        search_mode: str,
        is_comparison: bool,
        is_temporary: bool,
    ) -> tuple[List[ChatMessage], str, List[Dict[str, Any]]]:
        """Retrieve history, embeddings, and official/student chunks for RAG or 3-pillar audits."""
        history: List[ChatMessage] = []
        if is_comparison:
            logger.info("Cross-Check 3 Pillars mode activated for session %s", session_id)
            if not is_temporary:
                history = await self.chat_repo.get_history(session_id, limit=6)
            context_str, sources = await self._retrieve_cross_check_context(
                question=question,
                student_id=current_student_id,
                active_doc_ids=clean_active_doc_ids,
                top_k=top_k,
            )
            context_str = await self._inject_student_memory(context_str, current_student_id)
            return history, context_str, sources

        if not is_temporary:
            history, precomputed_vector = await asyncio.gather(
                self.chat_repo.get_history(session_id, limit=6),
                self.embedding_svc.get_embedding(question),
            )
        else:
            precomputed_vector = await self.embedding_svc.get_embedding(question)

        context_str, sources = await self._retrieve_and_rerank(
            question=question,
            top_k=top_k,
            student_id=current_student_id,
            precomputed_vector=precomputed_vector,
            search_mode=search_mode,
        )
        if sources and context_str.strip():
            context_str = await self._inject_student_memory(context_str, current_student_id)
        return history, context_str, sources

    @staticmethod
    def is_ntu_intro_query(question: str, is_comparison: bool = False) -> bool:
        """Return True when the query is a direct NTU introduction request."""
        return not is_comparison and classify_intent(question) == "ntu_intro"

    async def _resolve_ntu_intro_reply(self, question: str) -> tuple[str, List[Dict[str, Any]]]:
        """Resolve NTU introduction reply with official intro sources."""
        sources = await self._get_intro_sources(limit=2)
        reply_text = sanitize_output(get_intent_reply("ntu_intro", question)).text
        return reply_text, sources

    async def _resolve_fast_path_reply(
        self,
        route: str,
        question: str,
        safe_reply: Optional[str],
        current_student_id: Optional[str],
        session_id: str,
    ) -> tuple[str, List[Dict[str, Any]]]:
        """Resolve greeting or out-of-scope fast-path responses without invoking RAG or LLM."""
        if route == "out_of_scope":
            return safe_reply or get_out_of_scope_reply(question), []

        intent = classify_intent(question)
        sources: List[Dict[str, Any]] = []
        if intent == "whoami":
            reply_text = await self._resolve_whoami(question, current_student_id, session_id=session_id)
        elif intent == "ntu_intro":
            sources = await self._get_intro_sources(limit=2)
            reply_text = get_intent_reply(intent, question)
        elif intent in KNOWN_INTENTS:
            reply_text = get_intent_reply(intent, question)
        else:
            reply_text = safe_reply or get_greeting_text(question)
        return reply_text, sources

    async def query(
        self,
        session_id: str,
        question: str,
        top_k: int = 5,
        student_id: Optional[str] = None,
        active_doc_ids: Optional[List[str]] = None,
        search_mode: str = "rules",
        is_admin: bool = False,
    ) -> ChatResponse:
        """Execute complete non-streaming RAG pipeline with guardrails and fast routing."""
        current_student_id = student_id.strip() if student_id and student_id.strip() else None

        # Check if temporary chat (unauthenticated or explicit temp session)
        is_temporary = not current_student_id or session_id.startswith("temp_")

        # Step 1: Input Guardrail (Direct Prompt Injection & length defense)
        guard_res = check_input(question)
        if not guard_res.allowed:
            set_turn_attribute("route", "guardrail_blocked")
            blocked_reply = sanitize_output(
                guard_res.safe_reply or get_out_of_scope_reply(question)
            ).text
            return ChatResponse(session_id=session_id, answer=blocked_reply, sources=[], do_tin_cay=1.0)

        # Step 2: Deterministic Fast Router + Cross-Check detection
        clean_active_doc_ids = [d for d in (active_doc_ids or []) if d and d.strip()]
        is_comparison = is_document_comparison_or_inquiry(question, clean_active_doc_ids)
        route_decision = classify_route(question, has_uploaded_doc=bool(clean_active_doc_ids))
        set_turn_attribute("route", route_decision.route)

        if route_decision.skip_rag and not is_comparison:
            reply_text, sources = await self._resolve_fast_path_reply(
                route=route_decision.route,
                question=question,
                safe_reply=route_decision.safe_reply,
                current_student_id=current_student_id,
                session_id=session_id,
            )
            reply_text = sanitize_output(reply_text).text
            if not is_temporary:
                await self.chat_repo.save_message(session_id=session_id, role="user", content=question, student_id=current_student_id, active_doc_ids=clean_active_doc_ids)
                await self.chat_repo.save_message(session_id=session_id, role="assistant", content=reply_text, sources=sources, student_id=current_student_id, active_doc_ids=clean_active_doc_ids)
            return ChatResponse(session_id=session_id, answer=reply_text, sources=sources, do_tin_cay=1.0)

        if not is_comparison and classify_intent(question) == "ntu_intro":
            sources = await self._get_intro_sources(limit=2)
            reply_text = sanitize_output(get_intent_reply("ntu_intro", question)).text
            if not is_temporary:
                await self.chat_repo.save_message(session_id=session_id, role="user", content=question, student_id=current_student_id, active_doc_ids=clean_active_doc_ids)
                await self.chat_repo.save_message(session_id=session_id, role="assistant", content=reply_text, sources=sources, student_id=current_student_id, active_doc_ids=clean_active_doc_ids)
            return ChatResponse(session_id=session_id, answer=reply_text, sources=sources, do_tin_cay=1.0)

        history: List[ChatMessage] = []
        if is_comparison:
            logger.info("Cross-Check 3 Pillars mode activated for session %s", session_id)
            if not is_temporary:
                history = await self.chat_repo.get_history(session_id, limit=6)
            context_str, sources = await self._retrieve_cross_check_context(
                question=question,
                student_id=current_student_id,
                active_doc_ids=clean_active_doc_ids,
                top_k=top_k,
            )
        else:
            # Fetch conversation history and precompute embedding concurrently
            precomputed_vector: Optional[List[float]] = None
            if not is_temporary:
                history, precomputed_vector = await asyncio.gather(
                    self.chat_repo.get_history(session_id, limit=6),
                    self.embedding_svc.get_embedding(question),
                )
            else:
                precomputed_vector = await self.embedding_svc.get_embedding(question)

            # Standard RAG retrieval
            context_str, sources = await self._retrieve_and_rerank(
                question=question,
                top_k=top_k,
                student_id=current_student_id,
                precomputed_vector=precomputed_vector,
                search_mode=search_mode,
            )

        # Intercept out-of-scope queries — passthrough HITL/Word intents and acknowledge self-declared memory
        is_three_pillar = "[PHẦN A" in context_str
        if not is_three_pillar and (not sources or not context_str.strip()):
            action, payload_text = await self._resolve_empty_retrieval_action(
                question=question,
                current_student_id=current_student_id,
                is_temporary=is_temporary,
            )
            if action == "passthrough":
                sources = []
                context_str = payload_text
            else:
                if not is_temporary:
                    await self.chat_repo.save_message(
                        session_id=session_id,
                        role="user",
                        content=question,
                        student_id=current_student_id,
                    )
                    await self.chat_repo.save_message(
                        session_id=session_id,
                        role="assistant",
                        content=payload_text,
                        sources=[],
                        student_id=current_student_id,
                    )
                return ChatResponse(
                    session_id=session_id,
                    answer=payload_text,
                    sources=[],
                    do_tin_cay=1.0,
                )

        context_str = await self._inject_student_memory(context_str, current_student_id)

        # Generate grounded response
        tool_ctx = ToolContext(
            student_id=current_student_id,
            session_id=session_id,
            is_admin=bool(is_admin),
            request_id=request_id_ctx.get(),
        )
        raw_answer = await self._call_llm_answer(
            prompt=question,
            context=context_str,
            history=history,
            tool_context=tool_ctx,
            model_name=route_decision.selected_model,
            structured_output=True,
        )
        structured = parse_and_validate_structured_output(raw_answer)

        # Persist conversation turns to MongoDB only if not temporary chat
        if not is_temporary:
            await self.chat_repo.save_message(
                session_id=session_id,
                role="user",
                content=question,
                student_id=current_student_id,
                active_doc_ids=clean_active_doc_ids,
            )
            await self.chat_repo.save_message(
                session_id=session_id,
                role="assistant",
                content=structured.tra_loi,
                sources=sources,
                student_id=current_student_id,
                active_doc_ids=clean_active_doc_ids,
                needs_human_review=structured.can_nguoi_xu_ly,
                escalation_reason=structured.ly_do_chuyen_giao_vu,
                do_tin_cay=structured.do_tin_cay,
            )

        return ChatResponse(
            session_id=session_id,
            answer=structured.tra_loi,
            sources=sources,
            can_nguoi_xu_ly=structured.can_nguoi_xu_ly,
            ly_do_chuyen_giao_vu=structured.ly_do_chuyen_giao_vu,
            do_tin_cay=structured.do_tin_cay,
        )

    async def query_stream(
        self,
        session_id: str,
        question: str,
        top_k: int = 5,
        student_id: Optional[str] = None,
        active_doc_ids: Optional[List[str]] = None,
        search_mode: str = "rules",
        is_admin: bool = False,
    ) -> AsyncGenerator[str, None]:
        """Execute streaming RAG pipeline yielding Server-Sent Events (SSE) compatible JSON strings."""
        try:
            current_student_id = student_id.strip() if student_id and student_id.strip() else None

            # Check if temporary chat (unauthenticated or explicit temp session)
            is_temporary = not current_student_id or session_id.startswith("temp_")

            # Step 1: Input Guardrail (Direct Prompt Injection & length defense)
            guard_res = check_input(question)
            if not guard_res.allowed:
                set_turn_attribute("route", "guardrail_blocked")
                blocked_reply = sanitize_output(
                    guard_res.safe_reply or get_out_of_scope_reply(question)
                ).text
                yield f"event: sources\ndata: []\n\n"
                words = blocked_reply.split(" ")
                for i, word in enumerate(words):
                    chunk = word if i == len(words) - 1 else word + " "
                    payload = json.dumps({"token": chunk}, ensure_ascii=False)
                    yield f"event: message\ndata: {payload}\n\n"
                    await asyncio.sleep(0.003)
                yield _format_sse_done_event(session_id)
                return

            # Step 2: Deterministic Fast Router + Cross-Check detection
            clean_active_doc_ids = [d for d in (active_doc_ids or []) if d and d.strip()]
            is_comparison = is_document_comparison_or_inquiry(question, clean_active_doc_ids)
            route_decision = classify_route(question, has_uploaded_doc=bool(clean_active_doc_ids))
            set_turn_attribute("route", route_decision.route)

            if route_decision.skip_rag and not is_comparison:
                reply_text, sources = await self._resolve_fast_path_reply(
                    route=route_decision.route,
                    question=question,
                    safe_reply=route_decision.safe_reply,
                    current_student_id=current_student_id,
                    session_id=session_id,
                )
                reply_text = sanitize_output(reply_text).text

                yield f"event: sources\ndata: {json.dumps(sources, ensure_ascii=False)}\n\n"
                words = reply_text.split(" ")
                for i, word in enumerate(words):
                    chunk = word if i == len(words) - 1 else word + " "
                    payload = json.dumps({"token": chunk}, ensure_ascii=False)
                    yield f"event: message\ndata: {payload}\n\n"
                    await asyncio.sleep(0.003)

                if not is_temporary:
                    try:
                        await self.chat_repo.save_message(session_id=session_id, role="user", content=question, student_id=current_student_id, active_doc_ids=clean_active_doc_ids)
                        await self.chat_repo.save_message(session_id=session_id, role="assistant", content=reply_text, sources=sources, student_id=current_student_id, active_doc_ids=clean_active_doc_ids)
                    except Exception as save_err:
                        logger.error("Failed to persist fast-path turn: %s", save_err)

                yield _format_sse_done_event(session_id)
                return

            if not is_comparison and classify_intent(question) == "ntu_intro":
                sources = await self._get_intro_sources(limit=2)
                reply_text = sanitize_output(get_intent_reply("ntu_intro", question)).text

                yield f"event: sources\ndata: {json.dumps(sources, ensure_ascii=False)}\n\n"

                words = reply_text.split(" ")
                for i, word in enumerate(words):
                    chunk = word if i == len(words) - 1 else word + " "
                    payload = json.dumps({"token": chunk}, ensure_ascii=False)
                    yield f"event: message\ndata: {payload}\n\n"
                    await asyncio.sleep(0.003)

                # Persist turns only if not temporary
                if not is_temporary:
                    try:
                        await self.chat_repo.save_message(session_id=session_id, role="user", content=question, student_id=current_student_id, active_doc_ids=clean_active_doc_ids)
                        await self.chat_repo.save_message(session_id=session_id, role="assistant", content=reply_text, sources=sources, student_id=current_student_id, active_doc_ids=clean_active_doc_ids)
                    except Exception as save_err:
                        logger.error("Failed to persist turn: %s", save_err)

                yield _format_sse_done_event(session_id)
                return

            history: List[ChatMessage] = []
            if is_comparison:
                logger.info("Cross-Check 3 Pillars streaming mode activated for session %s", session_id)
                if not is_temporary:
                    history = await self.chat_repo.get_history(session_id, limit=6)
                context_str, sources = await self._retrieve_cross_check_context(
                    question=question,
                    student_id=current_student_id,
                    active_doc_ids=clean_active_doc_ids,
                    top_k=top_k,
                )
            else:
                # Fetch conversation history and precompute embedding concurrently
                precomputed_vector: Optional[List[float]] = None
                if not is_temporary:
                    history, precomputed_vector = await asyncio.gather(
                        self.chat_repo.get_history(session_id, limit=6),
                        self.embedding_svc.get_embedding(question),
                    )
                else:
                    precomputed_vector = await self.embedding_svc.get_embedding(question)

                # Standard RAG retrieval
                context_str, sources = await self._retrieve_and_rerank(
                    question=question,
                    top_k=top_k,
                    student_id=current_student_id,
                    precomputed_vector=precomputed_vector,
                    search_mode=search_mode,
                )

            # Intercept out-of-scope queries — SKIP when 3-pillar mode is active, HITL/Word passthrough, or memory declaration
            is_three_pillar = "[PHẦN A" in context_str
            if not is_three_pillar and (not sources or not context_str.strip()):
                action, payload_text = await self._resolve_empty_retrieval_action(
                    question=question,
                    current_student_id=current_student_id,
                    is_temporary=is_temporary,
                )
                if action == "passthrough":
                    sources = []
                    context_str = payload_text
                else:
                    yield f"event: sources\ndata: []\n\n"
                    words = payload_text.split(" ")
                    for i, word in enumerate(words):
                        chunk = word if i == len(words) - 1 else word + " "
                        payload = json.dumps({"token": chunk}, ensure_ascii=False)
                        yield f"event: message\ndata: {payload}\n\n"
                        await asyncio.sleep(0.003)

                    if not is_temporary:
                        try:
                            await self.chat_repo.save_message(session_id=session_id, role="user", content=question, student_id=current_student_id)
                            await self.chat_repo.save_message(session_id=session_id, role="assistant", content=payload_text, sources=[], student_id=current_student_id)
                        except Exception as save_err:
                            logger.error("Failed to persist out-of-scope turn: %s", save_err)

                    yield _format_sse_done_event(session_id)
                    return

            context_str = await self._inject_student_memory(context_str, current_student_id)

            # Yield metadata event containing sources (with content, doc_title, article, score)
            yield f"event: sources\ndata: {json.dumps(sources, ensure_ascii=False)}\n\n"

            full_answer_accumulator: List[str] = []

            # Stream tokens from Gemini or Smart Fallback with line-aware output sanitization
            tool_ctx = ToolContext(
                student_id=current_student_id,
                session_id=session_id,
                is_admin=bool(is_admin),
                request_id=request_id_ctx.get(),
            )
            async for sse_frame in iter_sanitized_sse_messages(
                self._call_llm_stream(
                    prompt=question,
                    context=context_str,
                    history=history,
                    tool_context=tool_ctx,
                    model_name=route_decision.selected_model,
                ),
                full_answer_accumulator,
            ):
                yield sse_frame

            complete_answer = sanitize_output("".join(full_answer_accumulator)).text.strip()
            structured = parse_and_validate_structured_output(complete_answer)
            if not complete_answer and structured.tra_loi:
                payload = json.dumps({"token": structured.tra_loi}, ensure_ascii=False)
                yield f"event: message\ndata: {payload}\n\n"

            # Persist conversation turns to database only if not temporary chat
            if not is_temporary:
                try:
                    await self.chat_repo.save_message(
                        session_id=session_id,
                        role="user",
                        content=question,
                        student_id=current_student_id,
                        active_doc_ids=clean_active_doc_ids,
                    )
                    await self.chat_repo.save_message(
                        session_id=session_id,
                        role="assistant",
                        content=structured.tra_loi,
                        sources=sources,
                        student_id=current_student_id,
                        active_doc_ids=clean_active_doc_ids,
                        needs_human_review=structured.can_nguoi_xu_ly,
                        escalation_reason=structured.ly_do_chuyen_giao_vu,
                        do_tin_cay=structured.do_tin_cay,
                    )
                except Exception as save_err:
                    logger.error("Failed to persist conversation for session %s: %s", session_id, save_err)

            # Yield completion event with structured escalation metadata
            yield _format_sse_done_event(
                session_id,
                can_nguoi_xu_ly=structured.can_nguoi_xu_ly,
                ly_do_chuyen_giao_vu=structured.ly_do_chuyen_giao_vu,
                do_tin_cay=structured.do_tin_cay,
            )
        except Exception as exc:
            logger.error("Streaming RAG pipeline error for session %s: %s", session_id, exc, exc_info=True)
            err_payload = json.dumps(
                {"message": f"Đã xảy ra lỗi khi xử lý câu trả lời: {str(exc)}", "code": "STREAM_ERROR"},
                ensure_ascii=False,
            )
            yield f"event: error\ndata: {err_payload}\n\n"


# Singleton pipeline instance
rag_pipeline: RAGPipeline = RAGPipeline()

