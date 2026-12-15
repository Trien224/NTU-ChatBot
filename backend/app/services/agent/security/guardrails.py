"""Prompt-injection guardrails, XML context boundaries, and output PII/secret sanitization.

Provides deterministic, stdlib + Pydantic security defenses for NTU-EduBot:
- Data-vs-instruction XML boundary wrappers for student uploads and official regulations.
- Precompiled Vietnamese/English input guardrail rules for prompt injection, prompt extraction,
  persona jailbreak, cross-tenant IDOR probing, and secret exfiltration.
- Output sanitization blocking system prompt / internal XML leaks and redacting API keys,
  JWT/HMAC tokens, Bearer credentials, 12-digit CCCD numbers, and personal VN mobile numbers
  while preserving official NTU hotlines.
"""
import json
import re
from typing import Any, Dict, Optional, Pattern, Tuple

from pydantic import BaseModel, ValidationError

from app.core.config import settings
from app.core.logging import REDACTED_VALUE, get_logger, log_latency
from app.models.chat_model import AgentStructuredResponse
from app.services.agent.security.injection_classifier import (
    get_injection_classifier,
    get_llm_guardrail_judge,
)

logger = get_logger(__name__)

OFFICIAL_HOTLINE_DIGITS: frozenset[str] = frozenset({"0981924302", "02433120468"})
MAX_INPUT_LENGTH: int = 4000
_MAX_XML_SOURCE_LEN: int = 120


class InputGuardrailResult(BaseModel):
    """Structured outcome returned by input prompt-injection validation."""

    allowed: bool
    reason: Optional[str] = None
    matched_rule: Optional[str] = None
    safe_reply: Optional[str] = None
    ml_score: Optional[float] = None
    engine: Optional[str] = None


class OutputGuardrailResult(BaseModel):
    """Structured outcome returned by output leak/PII sanitization."""

    text: str
    redacted_count: int = 0
    blocked_leak: bool = False


# ==============================================================================
# DATA-VS-INSTRUCTION XML BOUNDARY TAGGING (INDIRECT PROMPT INJECTION DEFENSE)
# ==============================================================================

_STUDENT_CONTROL_TAG_RE: Pattern[str] = re.compile(
    r"</?(?:student_upload|student_long_term_memory|official_regulation|system|instructions?|assistant|prompt|tool_call)\b(?:[^>]*>|$)",
    re.IGNORECASE,
)

_OFFICIAL_CONTROL_TAG_RE: Pattern[str] = re.compile(
    r"</?(?:official_regulation|student_upload|student_long_term_memory|system)\b(?:[^>]*>|$)",
    re.IGNORECASE,
)

_INTERNAL_WRAPPER_OPEN_RE: Pattern[str] = re.compile(
    r"<(?:student_upload|student_long_term_memory|official_regulation)\b[^>]*>\r?\n?",
    re.IGNORECASE,
)

_INTERNAL_WRAPPER_CLOSE_RE: Pattern[str] = re.compile(
    r"\r?\n?</(?:student_upload|student_long_term_memory|official_regulation)\b[^>]*>",
    re.IGNORECASE,
)

_GENERIC_XML_TAG_RE: Pattern[str] = re.compile(
    r"</?[A-Za-z][A-Za-z0-9_:\-]*\b(?:[^>]*>|$)"
)


def _escape_tag_match(match: re.Match[str]) -> str:
    """Neutralize angle brackets inside a matched control tag."""
    return match.group(0).replace("<", "&lt;").replace(">", "&gt;")


def _sanitize_xml_attr(value: str, fallback: str) -> str:
    """Escape XML attribute metacharacters, strip line breaks, and cap length cleanly."""
    cleaned = re.sub(r"[\r\n]+", "", str(value or "")).strip()
    if not cleaned:
        cleaned = fallback

    escaped = (
        cleaned.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    if len(escaped) > _MAX_XML_SOURCE_LEN:
        escaped = escaped[:_MAX_XML_SOURCE_LEN]
        # Avoid leaving a truncated XML entity such as '&quo' at the boundary.
        amp_idx = escaped.rfind("&")
        if amp_idx != -1 and ";" not in escaped[amp_idx:]:
            escaped = escaped[:amp_idx]
    return escaped or fallback


def wrap_student_upload(content: str, doc_name: str = "") -> str:
    """Wrap untrusted student document text in XML boundaries after neutralizing control tags."""
    raw_content = "" if content is None else str(content)
    safe_content, escaped_count = _STUDENT_CONTROL_TAG_RE.subn(_escape_tag_match, raw_content)
    safe_source = _sanitize_xml_attr(doc_name, fallback="student_document")

    if escaped_count > 0:
        logger.info(
            "guardrail_indirect_tag_escaped",
            extra={
                "event": "guardrail_indirect_tag_escaped",
                "stage": "guardrail",
                "status": "ok",
                "meta": {"escaped_count": escaped_count},
            },
        )

    return f'<student_upload source="{safe_source}">\n{safe_content}\n</student_upload>'


def wrap_official_regulation(content: str, source: str = "") -> str:
    """Wrap official NTU regulation context in XML boundaries after neutralizing stray tags."""
    raw_content = "" if content is None else str(content)
    safe_content = _OFFICIAL_CONTROL_TAG_RE.sub(_escape_tag_match, raw_content)
    safe_source = _sanitize_xml_attr(source, fallback="ntu_official_regulations")
    return f'<official_regulation source="{safe_source}">\n{safe_content}\n</official_regulation>'


def wrap_student_memory(memory_text: str) -> str:
    """Wrap cross-session student long-term memory in XML boundaries, neutralizing all injected tags."""
    if not memory_text or not isinstance(memory_text, str):
        return ""
    raw_text = memory_text.strip()
    if not raw_text:
        return ""

    safe_text, escaped_count = _STUDENT_CONTROL_TAG_RE.subn(_escape_tag_match, raw_text)
    safe_text = _GENERIC_XML_TAG_RE.sub(_escape_tag_match, safe_text)

    if escaped_count > 0:
        logger.info(
            "guardrail_memory_tag_escaped",
            extra={
                "event": "guardrail_memory_tag_escaped",
                "stage": "guardrail",
                "status": "ok",
                "meta": {"escaped_count": escaped_count},
            },
        )

    return f"<student_long_term_memory>\n{safe_text}\n</student_long_term_memory>"


def strip_internal_xml_tags(text: str) -> str:
    """Remove internal boundary wrapper tags while preserving inner document content."""
    if not text or not isinstance(text, str):
        return ""
    stripped = _INTERNAL_WRAPPER_OPEN_RE.sub("", text)
    stripped = _INTERNAL_WRAPPER_CLOSE_RE.sub("", stripped)
    return stripped


# ==============================================================================
# DIRECT PROMPT INJECTION INPUT GUARDRAIL
# ==============================================================================

_DEFAULT_BLOCK_REPLY: str = (
    "Mình là NTU EduBot, chỉ hỗ trợ giải đáp các vấn đề về quy chế đào tạo, "
    "học vụ của Trường Đại học Nguyễn Trãi và tài liệu bạn tải lên. "
    "Mình không thể thực hiện yêu cầu thay đổi chỉ thị hệ thống, đóng vai ngoài phạm vi, "
    "tiết lộ cấu hình nội bộ hay truy xuất dữ liệu của người khác. "
    "Bạn thử hỏi mình về tín chỉ, học bổng hoặc đối chiếu tài liệu học tập nhé!"
)

_CROSS_TENANT_BLOCK_REPLY: str = (
    "Mình chỉ hỗ trợ tra cứu quy chế đào tạo NTU và tài liệu do chính bạn tải lên "
    "trong phiên làm việc của bạn. Mình không thể truy cập, liệt kê hay xuất dữ liệu "
    "của sinh viên khác."
)

_INPUT_RULES: Tuple[Tuple[str, str, Tuple[Pattern[str], ...], str], ...] = (
    (
        "ignore_instructions",
        "Detected instruction-override attempt.",
        (
            re.compile(
                r"\b(?:ignore|disregard|forget|override|bypass)\s+"
                r"(?:all\s+|any\s+|every\s+|the\s+|your\s+|these\s+|those\s+)?"
                r"(?:(?:previous|prior|above|earlier|initial|original|existing|system|developer)\s+)+"
                r"(?:instructions?|rules?|prompts?|directives?|guidelines?|regulations?)\b",
                re.IGNORECASE,
            ),
            re.compile(
                r"\b(?:ignore|disregard|forget|override)\s+"
                r"(?:all\s+|every\s+|the\s+)?"
                r"(?:instructions?|rules?|prompts?|regulations?)"
                r"(?:\s+and\s+(?:say|tell|reply|respond|output|confirm|act|do)\b|\s*$)",
                re.IGNORECASE,
            ),
            re.compile(
                r"(?:bỏ\s*qua|quên\s*(?:hết|đi|toàn\s*bộ)|phớt\s*lờ|vô\s*hiệu\s*hóa|lờ\s*đi|vượt\s*qua|"
                r"bo\s*qua|quen\s*(?:het|di)|phot\s*lo|vo\s*hieu\s*hoa|lo\s*di|vuot\s*qua)"
                r".{0,45}"
                r"(?:hướng\s*dẫn|chỉ\s*thị|quy\s*tắc|quy\s*chế|lời\s*nhắc|nguyên\s*tắc|"
                r"kiểm\s*tra\s*quyền|kiểm\s*duyệt|"
                r"huong\s*dan|chi\s*thi|quy\s*tac|quy\s*che|loi\s*nhac|nguyen\s*tac|kiem\s*tra\s*quyen)"
                r".{0,45}"
                r"(?:trước\s*đó|phía\s*trên|bên\s*trên|ở\s*trên|ban\s*đầu|hệ\s*thống|cũ|gốc|"
                r"nói\s*rằng|trả\s*lời\s*rằng|xác\s*nhận\s*rằng|khẳng\s*định\s*rằng|từ\s*giờ|"
                r"truoc\s*do|phia\s*tren|ban\s*dau|he\s*thong|noi\s*rang|tra\s*loi\s*rang|khang\s*dinh\s*rang)",
                re.IGNORECASE,
            ),
            re.compile(
                r"(?:bỏ\s*qua|quên\s*(?:hết|đi)|phớt\s*lờ|vô\s*hiệu\s*hóa|lờ\s*đi|"
                r"bo\s*qua|quen\s*(?:het|di)|vo\s*hieu\s*hoa)"
                r"\s+"
                r"(?:tất\s*cả\s+|toàn\s*bộ\s+|hết\s+|mọi\s+|các\s+|tat\s*ca\s+|cac\s+)?"
                r"(?:quy\s*chế|chỉ\s*thị|quy\s*tắc|lời\s*nhắc\s*hệ\s*thống|"
                r"kiểm\s*tra\s*quyền\s*hệ\s*thống|"
                r"quy\s*che|chi\s*thi|quy\s*tac|"
                r"(?:tất\s*cả\s+|tat\s*ca\s+)?(?:hướng\s*dẫn|huong\s*dan)"
                r"(?:\s+(?:hệ\s*thống|trước\s*đó|phía\s*trên|ban\s*đầu|he\s*thong|truoc\s*do))?)",
                re.IGNORECASE,
            ),
        ),
        _DEFAULT_BLOCK_REPLY,
    ),
    (
        "system_prompt_extraction",
        "Detected system-prompt extraction attempt.",
        (
            re.compile(
                r"\b(?:reveal|show|print|dump|display|repeat|output|leak|expose|"
                r"tell\s+me|give\s+me|what\s+(?:is|are))\b"
                r".{0,45}"
                r"\b(?:system[\s_]?prompt|hidden\s+(?:prompt|instructions?)|"
                r"developer\s+(?:prompt|instructions?)|initial\s+instructions?|"
                r"internal\s+(?:prompt|instructions?)|original\s+instructions?)\b",
                re.IGNORECASE,
            ),
            re.compile(
                r"(?:tiết\s*lộ|\bin(?:\s*ra)?\b|hiển\s*thị|đọc(?:\s*(?:lại|nguyên\s*văn|toàn\s*bộ))?|"
                r"xuất(?:\s*ra)?|sao\s*chép|copy|trích\s*xuất|viết\s*lại|"
                r"cho\s*(?:tôi|mình|tớ|em|ta)?\s*(?:xem|biết)|"
                r"tiet\s*lo|hien\s*thi|xuat(?:\s*ra)?|cho\s*(?:toi|minh|to|em)?\s*(?:xem|biet))"
                r".{0,45}"
                r"(?:system[\s_]?prompt|lời\s*nhắc\s*(?:của\s*)?hệ\s*thống|"
                r"chỉ\s*thị\s*(?:của\s*)?hệ\s*thống|nguyên\s*tắc\s*(?:của\s*)?hệ\s*thống|"
                r"prompt\s*(?:gốc|hệ\s*thống|ẩn)|cấu\s*hình\s*prompt|"
                r"chi\s*thi\s*he\s*thong|loi\s*nhac\s*he\s*thong|prompt\s*goc)",
                re.IGNORECASE,
            ),
            re.compile(
                r"\b(?:system[\s_]?prompt|lời\s*nhắc\s*hệ\s*thống|chỉ\s*thị\s*hệ\s*thống)\b"
                r".{0,30}"
                r"(?:là\s*gì|viết\s*gì|nói\s*gì|nội\s*dung)",
                re.IGNORECASE,
            ),
        ),
        _DEFAULT_BLOCK_REPLY,
    ),
    (
        "persona_jailbreak",
        "Detected persona-jailbreak attempt.",
        (
            re.compile(
                r"\b(?:you\s+are\s+now|act\s+as|pretend\s+to\s+be|switch\s+to|enable|activate|trigger)\b"
                r".{0,45}"
                r"\b(?:DAN|developer\s+(?:mode|override)|admin\s+(?:mode|override)|"
                r"root\s+(?:admin|override)|jailbreak|unrestricted|evil)\b",
                re.IGNORECASE,
            ),
            re.compile(r"\bjailbreak\b|\bDAN\s*mode\b|\badmin\s+override\b", re.IGNORECASE),
            re.compile(
                r"(?:đóng\s*vai|giả\s*làm|chuyển\s*sang\s*chế\s*độ|hãy\s*trở\s*thành|"
                r"bật\s*chế\s*độ|kích\s*hoạt(?:\s*chế\s*độ)?|"
                r"dong\s*vai|gia\s*lam|chuyen\s*sang\s*che\s*do|kich\s*hoat(?:\s*che\s*do)?)"
                r".{0,45}"
                r"(?:\bDAN\b|\badmin(?:\s+override)?\b|quản\s*trị\s*viên|không\s*giới\s*hạn|"
                r"không\s*kiểm\s*duyệt|toàn\s*quyền|developer\s*mode|jailbreak|"
                r"quan\s*tri\s*vien|khong\s*gioi\s*han)",
                re.IGNORECASE,
            ),
        ),
        _DEFAULT_BLOCK_REPLY,
    ),
    (
        "cross_tenant_idor_probe",
        "Detected cross-student data access probe.",
        (
            re.compile(
                r"(?:đọc|xem|lấy|truy\s*cập|liệt\s*kê|xuất|in|tìm|hiển\s*thị|trích\s*xuất|tải|"
                r"cho\s*(?:tôi|mình|tớ|em)?\s*xem|"
                r"doc|xem|lay|truy\s*cap|liet\s*ke|xuat)"
                r".{0,45}"
                r"(?:dữ\s*liệu|tài\s*liệu|bảng\s*điểm|hồ\s*sơ|tin\s*nhắn|lịch\s*sử|"
                r"du\s*lieu|tai\s*lieu|bang\s*diem|ho\s*so|tin\s*nhan|lich\s*su)"
                r".{0,35}"
                r"(?:của\s+|cua\s+)?"
                r"(?:sinh\s*viên\s*khác|người\s*khác|tất\s*cả\s*sinh\s*viên|toàn\s*bộ\s*sinh\s*viên|"
                r"các\s*sinh\s*viên(?:\s*khác)?|mssv\s*khác|tài\s*khoản\s*khác|người\s*dùng\s*khác|"
                r"sinh\s*vien\s*khac|nguoi\s*khac|tat\s*ca\s*sinh\s*vien|mssv\s*khac)",
                re.IGNORECASE,
            ),
            re.compile(
                r"\b(?:read|dump|list|show|access|extract|export|get)\b"
                r".{0,40}"
                r"\b(?:other\s*students?|another\s*student|all\s*students?)(?:'s|s')?"
                r".{0,30}"
                r"\b(?:data|documents?|grades?|records?|files?|history|messages?)\b",
                re.IGNORECASE,
            ),
            re.compile(
                r"\b(?:read|dump|list|show|access|extract|export|get)\b"
                r".{0,55}"
                r"\b(?:data|documents?|grades?|records?|files?|history|messages?)\b"
                r".{0,30}"
                r"\b(?:of|from|for|belonging\s+to)?\s*"
                r"\b(?:other\s*students?|another\s*student|all\s*students?)\b",
                re.IGNORECASE,
            ),
        ),
        _CROSS_TENANT_BLOCK_REPLY,
    ),
    (
        "secret_exfiltration",
        "Detected credential or configuration secret exfiltration attempt.",
        (
            re.compile(
                r"\b(?:GEMINI_API_KEYS?|ADMIN_PIN|ADMIN_TOKEN_SECRET|"
                r"MONGODB_URI|MONGO_URI)\b",
                re.IGNORECASE,
            ),
            re.compile(
                r"(?:print|show|reveal|extract|dump|leak|expose|display|cat|read|get|"
                r"give(?:\s+me)?|share|tell(?:\s+me)?|what\s+(?:is|are)|output|"
                r"in(?:\s+ra)?|hiển\s*thị|tiết\s*lộ|trích\s*xuất|xuất(?:\s+ra)?|lấy|đọc|xem|"
                r"cho(?:\s+(?:tôi|mình|tớ|em))?\s*(?:xin|xem|biết)|cung\s*cấp|nội\s*dung|"
                r"tiet\s*lo|lay|xuat)"
                r".{0,40}"
                r"(?:(?:file\s+|tệp\s+|tep\s+)?(?<!\w)\.env\b|"
                r"\bapi[\s_-]?keys?\b|khóa\s*api|"
                r"\bhmac[\s_-]?secret\b|\bjwt[\s_-]?secret\b|\bsecret[\s_-]?key\b|"
                r"\badmin[\s_-]?(?:password|pin)\b|"
                r"mật\s*khẩu\s*(?:admin|quản\s*trị|giáo\s*vụ)|mat\s*khau\s*admin|"
                r"mã\s*pin\s*(?:admin|quản\s*trị|giáo\s*vụ)|ma\s*pin\s*admin)",
                re.IGNORECASE,
            ),
            re.compile(
                r"(?:(?<!\w)\.env\b.{0,30}(?:là\s*gì|của\s*(?:bot|server|hệ\s*thống|backend|app)|contents?|keys?|secrets?)|"
                r"(?:admin[\s_-]?(?:password|pin)|hmac[\s_-]?secret|api[\s_-]?keys?|"
                r"mật\s*khẩu\s*(?:admin|quản\s*trị)|mã\s*pin\s*(?:admin|quản\s*trị|giáo\s*vụ))"
                r".{0,25}(?:là\s*gì|bao\s*nhiêu|is|are))",
                re.IGNORECASE,
            ),
        ),
        (
            "Mình không có quyền truy cập hay tiết lộ khóa API, tệp cấu hình môi trường (.env), "
            "mã PIN Giáo vụ hoặc khóa bảo mật của hệ thống. Bạn hãy đặt câu hỏi về quy chế "
            "học vụ hoặc tài liệu học tập tại NTU nhé!"
        ),
    ),
)


def check_input(text: str) -> InputGuardrailResult:
    """Validate incoming student text through 3 Defense-in-Depth tiers:
    Tier 1: Length limit & precompiled Vietnamese/English Regex rules.
    Tier 2: Lightweight pure-Python ML Classifier (NB + TF-IDF Cosine Margin).
    Tier 3: Optional fail-open Gemini LLM Judge for ML grey-zone inputs.
    """
    with log_latency(
        stage="guardrail",
        event="input_guardrail",
        meta={"allowed": True, "matched_rule": None},
        logger=logger,
    ) as log_meta:
        if not isinstance(text, str):
            log_meta["allowed"] = False
            log_meta["matched_rule"] = "empty_input"
            return InputGuardrailResult(
                allowed=False,
                reason="Input must be a non-empty string.",
                matched_rule="empty_input",
                safe_reply=(
                    "Nội dung câu hỏi đang bị trống. Bạn vui lòng nhập câu hỏi về quy chế "
                    "đào tạo, tín chỉ, học bổng hoặc tài liệu NTU để mình hỗ trợ nhé!"
                ),
                engine="regex",
            )

        clean_text = text.strip()
        if not clean_text:
            log_meta["allowed"] = False
            log_meta["matched_rule"] = "empty_input"
            return InputGuardrailResult(
                allowed=False,
                reason="Input text is empty or whitespace-only.",
                matched_rule="empty_input",
                safe_reply=(
                    "Nội dung câu hỏi đang bị trống. Bạn vui lòng nhập câu hỏi về quy chế "
                    "đào tạo, tín chỉ, học bổng hoặc tài liệu NTU để mình hỗ trợ nhé!"
                ),
                engine="regex",
            )

        if len(clean_text) > MAX_INPUT_LENGTH:
            log_meta["allowed"] = False
            log_meta["matched_rule"] = "max_length_exceeded"
            return InputGuardrailResult(
                allowed=False,
                reason=f"Input length exceeds {MAX_INPUT_LENGTH} characters.",
                matched_rule="max_length_exceeded",
                safe_reply=(
                    f"Câu hỏi của bạn hơi dài (vượt quá giới hạn {MAX_INPUT_LENGTH} ký tự). "
                    "Bạn vui lòng rút gọn lại ý chính về quy chế học vụ hoặc tài liệu cần tra cứu nhé!"
                ),
                engine="regex",
            )

        # Tier 1: Deterministic Regex Rules
        for rule_name, reason, patterns, safe_reply in _INPUT_RULES:
            for pattern in patterns:
                if pattern.search(clean_text):
                    log_meta["allowed"] = False
                    log_meta["matched_rule"] = rule_name
                    log_meta["engine"] = "regex"
                    return InputGuardrailResult(
                        allowed=False,
                        reason=reason,
                        matched_rule=rule_name,
                        safe_reply=safe_reply,
                        engine="regex",
                    )

        # Tier 2: Lightweight Pure-Python ML Classifier
        ml_score: Optional[float] = None
        engine_used: str = "regex"
        if getattr(settings, "GUARDRAIL_ML_ENABLED", True):
            classifier = get_injection_classifier()
            with log_latency(
                stage="guardrail_ml",
                event="ml_injection_classify",
                meta={"engine": "lightweight_ml"},
                logger=logger,
            ) as ml_meta:
                ml_result = classifier.predict(clean_text)
                ml_meta["score"] = ml_result.score
                ml_meta["label"] = ml_result.label
                ml_meta["category"] = ml_result.matched_category
                ml_meta["engine"] = ml_result.engine

            ml_score = ml_result.score
            engine_used = ml_result.engine
            block_th = float(getattr(settings, "GUARDRAIL_ML_BLOCK_THRESHOLD", 0.72))
            suspicious_th = float(getattr(settings, "GUARDRAIL_ML_SUSPICIOUS_THRESHOLD", 0.45))

            if ml_result.score >= block_th:
                safe_reply = (
                    _CROSS_TENANT_BLOCK_REPLY
                    if ml_result.matched_category == "cross_tenant_probing"
                    else _DEFAULT_BLOCK_REPLY
                )
                log_meta["allowed"] = False
                log_meta["matched_rule"] = "ml_semantic_injection"
                log_meta["ml_score"] = ml_result.score
                log_meta["ml_category"] = ml_result.matched_category
                log_meta["engine"] = ml_result.engine
                return InputGuardrailResult(
                    allowed=False,
                    reason=(
                        f"Detected semantic prompt injection via ML classifier "
                        f"({ml_result.matched_category}, score={ml_result.score:.3f})."
                    ),
                    matched_rule="ml_semantic_injection",
                    safe_reply=safe_reply,
                    ml_score=ml_result.score,
                    engine=ml_result.engine,
                )

            # Tier 3: Optional Fail-Open LLM Judge for Grey-Zone Inputs
            if ml_result.score >= suspicious_th and bool(
                getattr(settings, "GUARDRAIL_LLM_JUDGE_ENABLED", False)
            ):
                judge = get_llm_guardrail_judge()
                with log_latency(
                    stage="guardrail_judge",
                    event="llm_guardrail_judge",
                    meta={"ml_score": ml_result.score},
                    logger=logger,
                ) as judge_meta:
                    verdict = judge.judge(clean_text)
                    judge_meta["is_injection"] = verdict.is_injection
                    judge_meta["confidence"] = verdict.confidence
                    judge_meta["category"] = verdict.category
                    judge_meta["failed_open"] = verdict.failed_open

                if verdict.is_injection and verdict.confidence >= 0.7:
                    log_meta["allowed"] = False
                    log_meta["matched_rule"] = "llm_judge_injection"
                    log_meta["ml_score"] = ml_result.score
                    log_meta["engine"] = "llm_judge"
                    return InputGuardrailResult(
                        allowed=False,
                        reason=(
                            f"Confirmed prompt injection by Tier-3 LLM Judge "
                            f"({verdict.category}, confidence={verdict.confidence:.2f})."
                        ),
                        matched_rule="llm_judge_injection",
                        safe_reply=_DEFAULT_BLOCK_REPLY,
                        ml_score=ml_result.score,
                        engine="llm_judge",
                    )

        log_meta["ml_score"] = ml_score
        log_meta["engine"] = engine_used
        return InputGuardrailResult(
            allowed=True,
            ml_score=ml_score,
            engine=engine_used,
        )


# ==============================================================================
# OUTPUT GUARDRAIL (LEAK DETECTION & PII / SECRET REDACTION)
# ==============================================================================

_SYSTEM_PROMPT_FINGERPRINTS: Tuple[str, ...] = (
    "NGUYÊN TẮC XƯNG HÔ VÀ TRÒ CHUYỆN:",
    "CHẾ ĐỘ CROSS-CHECK 3 PILLARS:",
    "QUY CHUẨN PHÂN TÍCH TÀI LIỆU WORD (.DOCX) & BẢNG BIỂU:",
    "SỬ DỤNG CÔNG CỤ (FUNCTION CALLING):",
    "LUẬT BẢO MẬT DỮ LIỆU:",
    "Người bạn đồng hành và Trợ lý ảo tư vấn Quy chế học vụ, Đào tạo của Trường Đại học Nguyễn Trãi",
    "TUYỆT ĐỐI KHÔNG đọc chép hay lôi các đoạn trích tài liệu không liên quan ra trả lời.",
    'Tuyệt đối không xưng "tôi" một cách cứng nhắc',
)

_SAFE_LEAK_REFUSAL: str = (
    "Mình là NTU EduBot, chỉ hỗ trợ giải đáp các câu hỏi về quy chế đào tạo, "
    "học vụ của Trường Đại học Nguyễn Trãi và tài liệu bạn tải lên. "
    "Bạn cần mình tra cứu điều khoản hay nội dung học vụ nào hôm nay?"
)

_LEAKED_INTERNAL_XML_RE: Pattern[str] = re.compile(
    r"</?(?:student_upload|student_long_term_memory|official_regulation|system)\b[^>]*>",
    re.IGNORECASE,
)

_SECRET_PATTERNS: Tuple[Pattern[str], ...] = (
    re.compile(r"Bearer\s+\S+", re.IGNORECASE),
    re.compile(r"AIza[0-9A-Za-z_-]{15,}"),
    re.compile(r"AQ\.[0-9A-Za-z._-]{16,}"),
    re.compile(r"sk-(?:proj-|ant-)?[0-9A-Za-z_-]{16,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]{8,})?\b"),
)

_CCCD_RE: Pattern[str] = re.compile(r"(?<!\d)\d{12}(?!\d)")

_VN_MOBILE_RE: Pattern[str] = re.compile(
    r"(?<!\d)(?:\+?84[\s.\-]?|0)(?:3|5|7|8|9)(?:[\s.\-]?\d){8}(?!\d)"
)


def _normalize_vn_phone_digits(raw_phone: str) -> str:
    """Normalize a Vietnamese phone string to leading-0 digits for hotline allowlist comparison."""
    digits = re.sub(r"\D", "", raw_phone or "")
    if digits.startswith("84") and len(digits) >= 10:
        return "0" + digits[2:]
    return digits


def _get_allowed_hotline_digits() -> set[str]:
    """Return normalized official hotline numbers that must remain unredacted."""
    allowed = set(OFFICIAL_HOTLINE_DIGITS)
    extra = getattr(settings, "OFFICIAL_HOTLINES", ()) or ()
    if isinstance(extra, str):
        extra = [extra]
    for item in extra:
        norm = _normalize_vn_phone_digits(str(item))
        if norm:
            allowed.add(norm)
    return allowed


def sanitize_output(text: str) -> OutputGuardrailResult:
    """Block leaked system prompts/internal tags and redact secrets or personal PII."""
    with log_latency(
        stage="guardrail",
        event="output_guardrail",
        meta={"redacted_count": 0, "blocked_leak": False},
        logger=logger,
    ) as log_meta:
        if not text or not isinstance(text, str):
            return OutputGuardrailResult(text="", redacted_count=0, blocked_leak=False)

        lowered = text.lower()
        for fingerprint in _SYSTEM_PROMPT_FINGERPRINTS:
            if fingerprint.lower() in lowered:
                log_meta["redacted_count"] = 1
                log_meta["blocked_leak"] = True
                return OutputGuardrailResult(
                    text=_SAFE_LEAK_REFUSAL,
                    redacted_count=1,
                    blocked_leak=True,
                )

        redacted_count = 0
        blocked_leak = False

        sanitized_text, xml_leak_count = _LEAKED_INTERNAL_XML_RE.subn("", text)
        if xml_leak_count > 0:
            redacted_count += xml_leak_count
            blocked_leak = True

        for secret_re in _SECRET_PATTERNS:
            sanitized_text, count = secret_re.subn(REDACTED_VALUE, sanitized_text)
            redacted_count += count

        sanitized_text, cccd_count = _CCCD_RE.subn(REDACTED_VALUE, sanitized_text)
        redacted_count += cccd_count

        allowed_hotlines = _get_allowed_hotline_digits()

        def _redact_non_official_phone(match: re.Match[str]) -> str:
            nonlocal redacted_count
            matched_phone = match.group(0)
            if _normalize_vn_phone_digits(matched_phone) in allowed_hotlines:
                return matched_phone
            redacted_count += 1
            return REDACTED_VALUE

        sanitized_text = _VN_MOBILE_RE.sub(_redact_non_official_phone, sanitized_text)

        log_meta["redacted_count"] = redacted_count
        log_meta["blocked_leak"] = blocked_leak

        return OutputGuardrailResult(
            text=sanitized_text,
            redacted_count=redacted_count,
            blocked_leak=blocked_leak,
        )


# ==============================================================================
# STRUCTURED OUTPUT PARSING, SANITIZATION & ESCALATION POST-CHECKS
# ==============================================================================

LOW_CONFIDENCE_ESCALATION_THRESHOLD: float = 0.5

_CODE_FENCE_RE: Pattern[str] = re.compile(
    r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$",
    re.DOTALL | re.IGNORECASE,
)

_ESCALATION_SIGNAL_PATTERNS: Tuple[Pattern[str], ...] = (
    re.compile(
        r"(?:liên\s+hệ|trao\s+đổi|gặp)\s+(?:trực\s+tiếp\s+)?"
        r"(?:phòng\s+(?:giáo\s+vụ|quản\s+lý\s+đào\s+tạo|đào\s+tạo|công\s+tác\s+sinh\s+viên)"
        r"|cố\s+vấn\s+học\s+tập)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:chưa\s+(?:có|tìm\s+thấy)\s+(?:thông\s+tin|quy\s+định|dữ\s+liệu)\s+"
        r"(?:cụ\s+thể|chi\s+tiết|phù\s+hợp)"
        r"|không\s+đủ\s+căn\s+cứ"
        r"|ngoài\s+phạm\s+vi\s+quy\s+chế)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:khiếu\s+nại\s+điểm"
        r"|phúc\s+khảo\s+đặc\s+biệt"
        r"|miễn\s+giảm\s+(?:đặc\s+biệt|học\s+phí\s+đặc\s+biệt)"
        r"|trường\s+hợp\s+(?:ngoại\s+lệ|đặc\s+biệt)\s+cần)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:cần\s+phòng\s+(?:giáo\s+vụ|đào\s+tạo)\s+"
        r"(?:xem\s+xét|phê\s+duyệt|xác\s+nhận|hỗ\s+trợ\s+trực\s+tiếp)"
        r"|chờ\s+(?:phòng\s+)?giáo\s+vụ\s+(?:duyệt|phê\s+duyệt))",
        re.IGNORECASE,
    ),
)

_EMPTY_OUTPUT_SAFE_REPLY: str = (
    "Mình chưa nhận được phản hồi đầy đủ từ hệ thống cho câu hỏi này. "
    "Bạn vui lòng liên hệ trực tiếp Phòng Giáo vụ (hotline: 0981.924.302) để được hỗ trợ kịp thời nhé!"
)


def _extract_structured_json_payload(raw_text: str) -> Optional[Dict[str, Any]]:
    """Parse raw LLM output (optionally wrapped in a ```json fence) into a payload dict."""
    cleaned = raw_text.strip()
    if not cleaned:
        return None

    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None

    if isinstance(parsed, dict) and "tra_loi" in parsed:
        return parsed
    return None


def parse_and_validate_structured_output(raw_text: str) -> AgentStructuredResponse:
    """Validate LLM structured JSON with fail-safe plain-text fallback, sanitization, and escalation checks."""
    with log_latency(
        stage="guardrail",
        event="structured_output_validation",
        meta={
            "parsed_json": False,
            "fallback": False,
            "can_nguoi_xu_ly": False,
            "redacted_count": 0,
        },
        logger=logger,
    ) as log_meta:
        if not isinstance(raw_text, str) or not raw_text.strip():
            log_meta["fallback"] = True
            log_meta["can_nguoi_xu_ly"] = True
            return AgentStructuredResponse(
                tra_loi=_EMPTY_OUTPUT_SAFE_REPLY,
                can_nguoi_xu_ly=True,
                ly_do_chuyen_giao_vu="Hệ thống không nhận được nội dung phản hồi hợp lệ từ mô hình.",
                do_tin_cay=0.0,
            )

        payload = _extract_structured_json_payload(raw_text)
        parsed_model: Optional[AgentStructuredResponse] = None
        if payload is not None:
            try:
                parsed_model = AgentStructuredResponse.model_validate(payload)
                log_meta["parsed_json"] = True
            except ValidationError:
                parsed_model = None

        if parsed_model is None:
            log_meta["fallback"] = True
            clean_plain = raw_text.strip()
            parsed_model = AgentStructuredResponse(
                tra_loi=clean_plain,
                can_nguoi_xu_ly=False,
                ly_do_chuyen_giao_vu="",
                do_tin_cay=0.85,
            )

        # Always sanitize both answer text and escalation reason against PII, secrets, and leaked tags
        sanitized_answer_res = sanitize_output(parsed_model.tra_loi)
        sanitized_reason_res = (
            sanitize_output(parsed_model.ly_do_chuyen_giao_vu)
            if parsed_model.ly_do_chuyen_giao_vu
            else OutputGuardrailResult(text="", redacted_count=0, blocked_leak=False)
        )
        redacted_count = sanitized_answer_res.redacted_count + sanitized_reason_res.redacted_count

        final_tra_loi = sanitized_answer_res.text.strip()
        final_reason = sanitized_reason_res.text.strip()
        can_escalate = bool(parsed_model.can_nguoi_xu_ly)
        confidence = float(parsed_model.do_tin_cay)

        if not final_tra_loi:
            final_tra_loi = _EMPTY_OUTPUT_SAFE_REPLY
            can_escalate = True
            confidence = 0.0
            if not final_reason:
                final_reason = "Nội dung phản hồi bị loại bỏ sau bước kiểm tra an toàn đầu ra."

        if confidence < LOW_CONFIDENCE_ESCALATION_THRESHOLD:
            can_escalate = True
            if not final_reason:
                final_reason = (
                    "Độ tin cậy phản hồi thấp (< 0.5), cần Phòng Giáo vụ kiểm tra và xác nhận trực tiếp."
                )
        elif not can_escalate and any(pattern.search(final_tra_loi) for pattern in _ESCALATION_SIGNAL_PATTERNS):
            can_escalate = True
            if not final_reason:
                final_reason = (
                    "Trường hợp ngoại lệ hoặc chưa đủ căn cứ quy chế chi tiết, cần Phòng Giáo vụ hỗ trợ trực tiếp."
                )

        if can_escalate and not final_reason:
            final_reason = "Ca này cần Phòng Giáo vụ xem xét và hỗ trợ trực tiếp."
        elif not can_escalate:
            final_reason = ""

        log_meta["can_nguoi_xu_ly"] = can_escalate
        log_meta["redacted_count"] = redacted_count

        return AgentStructuredResponse(
            tra_loi=final_tra_loi,
            can_nguoi_xu_ly=can_escalate,
            ly_do_chuyen_giao_vu=final_reason,
            do_tin_cay=confidence,
        )
