"""Deterministic Vietnamese long-term student memory extractor and serializer (0 LLM calls)."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.core.logging import get_logger

logger = get_logger(__name__)

MAX_MEMORY_SERIALIZED_CHARS: int = 600
MAX_OWED_COURSES: int = 8
MAX_ACADEMIC_NOTES: int = 5

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f<>]+")
_MULTI_SPACE_RE = re.compile(r"\s+")

_COHORT_K_RE = re.compile(r"(?<![A-Za-z0-9])K\s*(2[0-9]|1[5-9])(?![A-Za-z0-9])", re.IGNORECASE)
_COHORT_WORD_RE = re.compile(
    r"(?:kh[oó]a|khoa)\s*(?:h[oọ]c\s*)?(?:K\s*)?(2[0-9]|1[5-9])\b",
    re.IGNORECASE,
)

# Longest-first canonical majors / faculties mapping
_CANONICAL_MAJOR_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:công\s+nghệ\s+thông\s+tin|\bcntt\b|(?:ngành|chuyên\s*ngành|khoa|học)\s+it\b)", re.IGNORECASE), "Công nghệ thông tin"),
    (re.compile(r"(?:kỹ\s+thuật\s+phần\s+mềm|\bktpm\b)", re.IGNORECASE), "Kỹ thuật phần mềm"),
    (re.compile(r"(?:khoa\s+học\s+máy\s+tính|\bkhmt\b)", re.IGNORECASE), "Khoa học máy tính"),
    (re.compile(r"(?:thiết\s+kế\s+đồ\s+họa|\bđồ\s+họa\b|\btkđh\b|\btkdh\b)", re.IGNORECASE), "Thiết kế đồ họa"),
    (re.compile(r"(?:thiết\s+kế\s+nội\s+thất|\bnội\s+thất\b)", re.IGNORECASE), "Thiết kế nội thất"),
    (re.compile(r"(?:quản\s+trị\s+kinh\s+doanh|\bqtkd\b)", re.IGNORECASE), "Quản trị kinh doanh"),
    (re.compile(r"(?:tài\s+chính\s*(?:-|và)?\s*ngân\s+hàng|\btcnh\b)", re.IGNORECASE), "Tài chính - Ngân hàng"),
    (re.compile(r"\bkế\s+toán\b", re.IGNORECASE), "Kế toán"),
    (re.compile(r"(?:thương\s+mại\s+điện\s+tử|\btmđt\b|\btmdt\b)", re.IGNORECASE), "Thương mại điện tử"),
    (re.compile(r"(?:truyền\s+thông\s+đa\s+phương\s+tiện|\btruyền\s+thông\b)", re.IGNORECASE), "Truyền thông"),
    (re.compile(r"quan\s+hệ\s+công\s+chúng", re.IGNORECASE), "Quan hệ công chúng"),
    (
        re.compile(
            r"(?:quản\s+trị\s+dịch\s+vụ\s+du\s+lịch|du\s+lịch\s*(?:-|và)?\s*khách\s+sạn|\bdu\s+lịch\b|\bkhách\s+sạn\b)",
            re.IGNORECASE,
        ),
        "Du lịch - Khách sạn",
    ),
    (re.compile(r"\bkiến\s+trúc\b", re.IGNORECASE), "Kiến trúc"),
    (re.compile(r"mỹ\s+thuật\s+ứng\s+dụng", re.IGNORECASE), "Mỹ thuật ứng dụng"),
    (re.compile(r"luật\s+kinh\s+tế", re.IGNORECASE), "Luật kinh tế"),
    (re.compile(r"(?:digital\s+marketing|\bmarketing\b)", re.IGNORECASE), "Marketing"),
    (re.compile(r"(?:ngôn\s+ngữ\s+anh|(?:ngành|khoa|chuyên\s*ngành)\s+tiếng\s+anh)", re.IGNORECASE), "Ngôn ngữ Anh"),
    (re.compile(r"(?:ngôn\s+ngữ\s+nhật|(?:ngành|khoa|chuyên\s*ngành)\s+tiếng\s+nhật|\btiếng\s+nhật\b)", re.IGNORECASE), "Ngôn ngữ Nhật"),
    (re.compile(r"(?:ngôn\s+ngữ\s+hàn|(?:ngành|khoa|chuyên\s*ngành)\s+tiếng\s+hàn|\btiếng\s+hàn\b)", re.IGNORECASE), "Ngôn ngữ Hàn"),
    (re.compile(r"(?:ngôn\s+ngữ\s+trung|(?:ngành|khoa|chuyên\s*ngành)\s+tiếng\s+trung|\btiếng\s+trung\b)", re.IGNORECASE), "Ngôn ngữ Trung"),
    (re.compile(r"(?:chuyên\s*ngành|ngành|khoa)\s+ngôn\s+ngữ\b", re.IGNORECASE), "Ngôn ngữ"),
)

_FALLBACK_MAJOR_RE = re.compile(
    r"(?:chuyên\s*ngành|ngành|khoa)\s+(?:của\s+(?:em|mình|tớ|tôi)\s+là\s+|là\s+)([A-Za-zÀ-ỹ][A-Za-zÀ-ỹ0-9\s\-&]{2,50})",
    re.IGNORECASE,
)
_MAJOR_CLAUSE_STOP_RE = re.compile(
    r"(?:,|;|\.|\?|!|\b(?:nhưng|thì|đang|có|bị|nợ|gpa|khóa|khoa|k2\d)\b)",
    re.IGNORECASE,
)
_MAJOR_QUESTION_WORDS = {"gì", "nào", "bao nhiêu", "không", "sao", "đâu"}

_GPA_RE = re.compile(
    r"(?:gpa|đtbtl|đtb\s*tích\s*lũy|điểm\s+trung\s+bình(?:\s+tích\s+lũy)?)"
    r"([^0-9\n]{0,45}?)(\d(?:[.,]\d{1,2})?)"
    r"(?!\s*(?:%|tín\s*chỉ|tc\b|trở\s+lên|thang\s*10))",
    re.IGNORECASE,
)
_GPA_THRESHOLD_MARKER_RE = re.compile(
    r"(?:tối\s+thiểu|dưới|trên|>=|<=|≥|≤|mức|chuẩn|từ)\s*$",
    re.IGNORECASE,
)

_OWED_CREDITS_RE = re.compile(
    r"(?:đang\s+)?(?:nợ|rớt|trượt|học\s+lại|thiếu)\s+(?:tổng\s+cộng\s+)?([^\d\n]{0,18}?)(\d{1,3})\s*(?:tín\s*chỉ|tc)\b",
    re.IGNORECASE,
)
_CREDITS_THRESHOLD_PREFIX_RE = re.compile(
    r"(?:tối\s+đa|quá|vượt\s+quá|trên|>=|>)\s*$",
    re.IGNORECASE,
)

_OWED_COURSE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:đang\s+)?(?:nợ|rớt|trượt|học\s+lại)\s+(?:môn|học\s+phần)\s+([^.;?!\n]+)", re.IGNORECASE),
    re.compile(
        r"(?:nợ|rớt|trượt)\s+\d{1,3}\s*(?:tín\s*chỉ|tc)\s*(?:của\s+)?(?:môn|học\s+phần)\s+([^.;?!\n]+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:đang\s+phải\s+|phải\s+|đang\s+)học\s+lại\s+(?:môn\s+)?([A-Za-zÀ-ỹ][A-Za-zÀ-ỹ0-9\s&/\-]{2,60})",
        re.IGNORECASE,
    ),
)
_COURSE_SPLIT_RE = re.compile(r"(?:,|;|\s+và\s+)", re.IGNORECASE)
_COURSE_TAIL_STOP_RE = re.compile(
    r"\b(?:có\s+bị|có\s+được|thì\s+sao|thì|không|ạ|nhé|nha|nhưng|mà|nên|ở\s+ntu|tại\s+ntu|khi\s+bị)\b.*$",
    re.IGNORECASE,
)
_COURSE_GENERIC_REJECT = {
    "khi bị điểm f",
    "điểm f",
    "môn nào",
    "thế nào",
    "như thế nào",
    "gì",
    "không",
    "tín chỉ",
    "bao nhiêu",
    "nào",
    "học lại",
}

_ACADEMIC_NOTE_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:đang\s+làm|đang\s+thực\s+hiện)\s+(?:đồ\s+án\s+tốt\s+nghiệp|đatn)", re.IGNORECASE), "Đang làm ĐATN"),
    (re.compile(r"(?:sắp\s+làm|chuẩn\s+bị\s+làm|đăng\s+ký)\s+(?:đồ\s+án\s+tốt\s+nghiệp|đatn)", re.IGNORECASE), "Chuẩn bị làm ĐATN"),
    (re.compile(r"chưa\s+đạt\s+(?:chuẩn\s+)?(?:ngoại\s+ngữ|tin\s+học)", re.IGNORECASE), "Chưa đạt chuẩn đầu ra Ngoại ngữ/Tin học"),
    (re.compile(r"(?:em|mình|tớ|tôi)?\s*đang\s+thực\s+tập", re.IGNORECASE), "Đang thực tập doanh nghiệp"),
    (re.compile(r"(?:dự\s+định|muốn|xin)\s+bảo\s+lưu", re.IGNORECASE), "Quan tâm thủ tục bảo lưu"),
)


def _clean_text_fragment(value: Any, max_len: int = 80) -> str:
    """Strip unsafe XML/control chars and normalize whitespace."""
    if value is None:
        return ""
    cleaned = _CONTROL_CHARS_RE.sub(" ", str(value))
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip(" \t\r\n:;-")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" ,;:-")
    return cleaned


def _dedup_case_insensitive(items: List[str], limit: int, item_max_len: int) -> List[str]:
    """Deduplicate string items case-insensitively while preserving order."""
    seen: set[str] = set()
    result: List[str] = []
    for raw in items:
        clean = _clean_text_fragment(raw, max_len=item_max_len)
        if not clean:
            continue
        key = clean.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(clean)
        if len(result) >= limit:
            break
    return result


def extract_student_memory_updates(text: str) -> Dict[str, Any]:
    """Extract deterministic Vietnamese academic facts stated by a student (0 LLM calls)."""
    if not text or not isinstance(text, str):
        return {}

    cleaned_input = _MULTI_SPACE_RE.sub(" ", text).strip()
    if not cleaned_input:
        return {}

    updates: Dict[str, Any] = {}

    # 1. Cohort (K20-K26, khóa 23, ...)
    cohort_match = _COHORT_K_RE.search(cleaned_input) or _COHORT_WORD_RE.search(cleaned_input)
    if cohort_match:
        updates["cohort"] = f"K{cohort_match.group(1)}"

    # 2. Major / Faculty
    major_val = ""
    for pattern, canonical_name in _CANONICAL_MAJOR_PATTERNS:
        if pattern.search(cleaned_input):
            major_val = canonical_name
            break
    if not major_val:
        fallback_match = _FALLBACK_MAJOR_RE.search(cleaned_input)
        if fallback_match:
            candidate = fallback_match.group(1)
            candidate = _MAJOR_CLAUSE_STOP_RE.split(candidate, maxsplit=1)[0]
            candidate_clean = _clean_text_fragment(candidate, max_len=50)
            if (
                len(candidate_clean) >= 3
                and candidate_clean.casefold() not in _MAJOR_QUESTION_WORDS
                and not any(q in candidate_clean.casefold().split() for q in _MAJOR_QUESTION_WORDS)
            ):
                major_val = candidate_clean
    if major_val:
        updates["major"] = major_val

    # 3. Current GPA (0.0 <= gpa <= 4.0)
    for gpa_match in _GPA_RE.finditer(cleaned_input):
        between_text = gpa_match.group(1) or ""
        if _GPA_THRESHOLD_MARKER_RE.search(between_text):
            continue
        raw_num = gpa_match.group(2).replace(",", ".")
        try:
            gpa_val = float(raw_num)
        except ValueError:
            continue
        if 0.0 <= gpa_val <= 4.0:
            updates["current_gpa"] = round(gpa_val, 2)
            break

    # 4. Owed credits
    for cred_match in _OWED_CREDITS_RE.finditer(cleaned_input):
        prefix_text = cred_match.group(1) or ""
        if _CREDITS_THRESHOLD_PREFIX_RE.search(prefix_text):
            continue
        try:
            cred_val = int(cred_match.group(2))
        except ValueError:
            continue
        if 0 <= cred_val <= 200:
            updates["owed_credits"] = cred_val
            break

    # 5. Owed courses
    extracted_courses: List[str] = []
    for pat in _OWED_COURSE_PATTERNS:
        for m in pat.finditer(cleaned_input):
            raw_chunk = m.group(1)
            for piece in _COURSE_SPLIT_RE.split(raw_chunk):
                trimmed = _COURSE_TAIL_STOP_RE.sub("", piece)
                clean_course = _clean_text_fragment(trimmed, max_len=60)
                if len(clean_course) < 2:
                    continue
                low = clean_course.casefold()
                if low in _COURSE_GENERIC_REJECT:
                    continue
                if re.fullmatch(r"\d+(?:\s*(?:tín\s*chỉ|tc))?", low):
                    continue
                extracted_courses.append(clean_course)

    deduped_courses = _dedup_case_insensitive(
        extracted_courses, limit=MAX_OWED_COURSES, item_max_len=60
    )
    if deduped_courses:
        updates["owed_courses"] = deduped_courses

    # 6. Concise academic notes
    notes: List[str] = []
    for pat, label in _ACADEMIC_NOTE_PATTERNS:
        if pat.search(cleaned_input):
            notes.append(label)
    deduped_notes = _dedup_case_insensitive(notes, limit=MAX_ACADEMIC_NOTES, item_max_len=80)
    if deduped_notes:
        updates["academic_notes"] = deduped_notes

    return updates


def has_meaningful_memory(profile: Optional[Dict[str, Any]]) -> bool:
    """Return True if at least one academic memory field contains usable data."""
    if not profile or not isinstance(profile, dict):
        return False
    return bool(
        profile.get("cohort")
        or profile.get("major")
        or profile.get("current_gpa") is not None
        or profile.get("owed_credits") is not None
        or profile.get("owed_courses")
        or profile.get("academic_notes")
    )


def serialize_memory_profile(
    profile: Optional[Dict[str, Any]],
    max_chars: int = MAX_MEMORY_SERIALIZED_CHARS,
) -> str:
    """Serialize memory_profile into concise Vietnamese context capped at max_chars."""
    if not has_meaningful_memory(profile):
        return ""

    assert isinstance(profile, dict)
    parts: List[str] = []
    if profile.get("cohort"):
        parts.append(f"Khóa: {profile['cohort']}")
    if profile.get("major"):
        parts.append(f"Chuyên ngành/Khoa: {profile['major']}")
    if profile.get("current_gpa") is not None:
        parts.append(f"GPA hiện tại: {float(profile['current_gpa']):.2f}/4.0")
    if profile.get("owed_credits") is not None:
        parts.append(f"Tín chỉ đang nợ: {int(profile['owed_credits'])} TC")
    owed_courses = profile.get("owed_courses") or []
    if isinstance(owed_courses, list) and owed_courses:
        parts.append("Môn đang nợ/học lại: " + ", ".join(str(c) for c in owed_courses))
    notes = profile.get("academic_notes") or []
    if isinstance(notes, list) and notes:
        parts.append("Ghi chú học vụ: " + "; ".join(str(n) for n in notes))

    text = "\n".join(parts).strip()
    if max_chars > 0 and len(text) > max_chars:
        if max_chars <= 3:
            return text[:max_chars]
        text = text[: max_chars - 3].rstrip() + "..."
    return text


def _json_safe_profile(profile: Dict[str, Any]) -> Dict[str, Any]:
    """Return a JSON-serializable copy of profile for size checks."""
    out = dict(profile)
    upd = out.get("updated_at")
    if isinstance(upd, datetime):
        out["updated_at"] = upd.isoformat()
    elif upd is not None:
        out["updated_at"] = str(upd)
    return out


def enforce_memory_profile_budget(
    profile: Dict[str, Any],
    max_chars: int = MAX_MEMORY_SERIALIZED_CHARS,
) -> Dict[str, Any]:
    """Sanitize fields and trim oldest list items so serialized & JSON forms stay <= max_chars."""
    normalized: Dict[str, Any] = {
        "cohort": _clean_text_fragment(profile.get("cohort"), max_len=24) or None,
        "major": _clean_text_fragment(profile.get("major"), max_len=60) or None,
        "current_gpa": None,
        "owed_credits": None,
        "owed_courses": _dedup_case_insensitive(
            list(profile.get("owed_courses") or []), limit=MAX_OWED_COURSES, item_max_len=60
        ),
        "academic_notes": _dedup_case_insensitive(
            list(profile.get("academic_notes") or []), limit=MAX_ACADEMIC_NOTES, item_max_len=80
        ),
        "updated_at": profile.get("updated_at") or datetime.now(timezone.utc),
    }

    raw_gpa = profile.get("current_gpa")
    if raw_gpa is not None:
        try:
            gpa_num = round(float(raw_gpa), 2)
            if 0.0 <= gpa_num <= 4.0:
                normalized["current_gpa"] = gpa_num
        except (TypeError, ValueError):
            pass

    raw_cred = profile.get("owed_credits")
    if raw_cred is not None and not isinstance(raw_cred, bool):
        try:
            cred_num = int(raw_cred)
            if 0 <= cred_num <= 200:
                normalized["owed_credits"] = cred_num
        except (TypeError, ValueError):
            pass

    def _within_budget(candidate: Dict[str, Any]) -> bool:
        ser_len = len(serialize_memory_profile(candidate, max_chars=10_000))
        json_len = len(json.dumps(_json_safe_profile(candidate), ensure_ascii=False))
        return ser_len <= max_chars and json_len <= max_chars

    while not _within_budget(normalized):
        if normalized["academic_notes"]:
            normalized["academic_notes"].pop(0)
        elif normalized["owed_courses"]:
            normalized["owed_courses"].pop(0)
        elif normalized["major"] and len(normalized["major"]) > 24:
            normalized["major"] = normalized["major"][:24].rstrip()
        else:
            break

    if not _within_budget(normalized):
        normalized["owed_courses"] = []
        normalized["academic_notes"] = []

    return normalized


def merge_memory_profile(
    existing: Optional[Dict[str, Any]],
    updates: Dict[str, Any],
) -> Dict[str, Any]:
    """Merge non-empty newly extracted facts onto existing memory_profile without overwriting."""
    base = dict(existing) if isinstance(existing, dict) else {}

    for scalar_key in ("cohort", "major"):
        new_val = updates.get(scalar_key)
        if isinstance(new_val, str) and new_val.strip():
            base[scalar_key] = new_val.strip()

    if updates.get("current_gpa") is not None:
        base["current_gpa"] = updates["current_gpa"]
    if updates.get("owed_credits") is not None:
        base["owed_credits"] = updates["owed_credits"]

    for list_key, limit, max_len in (
        ("owed_courses", MAX_OWED_COURSES, 60),
        ("academic_notes", MAX_ACADEMIC_NOTES, 80),
    ):
        existing_items = base.get(list_key) if isinstance(base.get(list_key), list) else []
        new_items = updates.get(list_key) if isinstance(updates.get(list_key), list) else []
        if existing_items or new_items:
            base[list_key] = _dedup_case_insensitive(
                list(existing_items) + list(new_items),
                limit=limit,
                item_max_len=max_len,
            )

    base["updated_at"] = datetime.now(timezone.utc)
    return enforce_memory_profile_budget(base, max_chars=MAX_MEMORY_SERIALIZED_CHARS)


async def extract_and_update_student_memory(
    chat_repo: Any,
    student_id: Optional[str],
    message_text: str,
) -> Optional[Dict[str, Any]]:
    """Fail-open helper to extract student memory facts and persist updates after guard check."""
    try:
        clean_sid = student_id.strip() if isinstance(student_id, str) else ""
        if not clean_sid or clean_sid.startswith(("temp_", "GUEST_")):
            return None
        if not message_text or not isinstance(message_text, str):
            return None

        from app.services.agent.security.guardrails import check_input

        guard_res = check_input(message_text)
        if not guard_res.allowed:
            return None

        updates = extract_student_memory_updates(message_text)
        if not updates:
            return None

        updater = getattr(chat_repo, "update_student_memory", None)
        if updater is None:
            return None

        return await updater(clean_sid, updates)
    except Exception as exc:
        logger.warning("Fail-open student memory update error for %s: %s", student_id, exc)
        return None
