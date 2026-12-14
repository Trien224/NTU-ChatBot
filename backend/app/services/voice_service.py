"""Voice processing service for Speech-to-Text (STT) and Text-to-Speech (TTS) normalization."""
import html
import logging
import re
from typing import Any, Dict, Optional
from google import genai
from google.genai import types
from app.core.config import settings
from app.core.key_manager import is_valid_gemini_key, key_manager

logger = logging.getLogger(__name__)

# Dictionary for expanding academic and institutional abbreviations into spoken Vietnamese
ACADEMIC_EXPANSIONS: Dict[str, str] = {
    r"\bGPA\b": "điểm trung bình G P A",
    r"\bĐRL\b": "điểm rèn luyện",
    r"\bDRL\b": "điểm rèn luyện",
    r"\bĐATN\b": "đồ án tốt nghiệp",
    r"\bDATN\b": "đồ án tốt nghiệp",
    r"\bĐTBTL\b": "điểm trung bình tích lũy",
    r"\bDTBTL\b": "điểm trung bình tích lũy",
    r"\bĐTBCHK\b": "điểm trung bình chung học kỳ",
    r"\bDTBCHK\b": "điểm trung bình chung học kỳ",
    r"\bMSSV\b": "mã số sinh viên",
    r"\bMSV\b": "mã sinh viên",
    r"\bKKHT\b": "khuyến khích học tập",
    r"\bCTSV\b": "công tác sinh viên",
    r"\bQLĐT\b": "quản lý đào tạo",
    r"\bNTU\b": "Đại học Nguyễn Trãi",
    r"\bKLTN\b": "khóa luận tốt nghiệp",
    r"\bCNTT\b": "công nghệ thông tin",
    r"\bQTKD\b": "quản trị kinh doanh",
}

# Math and comparison symbol replacements
MATH_SYMBOL_EXPANSIONS: Dict[str, str] = {
    r"≥": " lớn hơn hoặc bằng ",
    r"<=": " nhỏ hơn hoặc bằng ",
    r">=": " lớn hơn hoặc bằng ",
    r"≤": " nhỏ hơn hoặc bằng ",
    r"≠": " khác ",
    r"\bkg\b": " ki-lô-gam ",
    r"%": " phần trăm ",
    r"\+": " cộng ",
    r"&": " và ",
}

# Common emoji translations/removals
EMOJI_REPLACEMENTS: Dict[str, str] = {
    "✅": " đạt, ",
    "❌": " chưa đạt, ",
    "⚠️": " lưu ý, ",
    "🎉": "",
    "🎓": "",
    "📚": "",
    "⚖️": "",
    "💡": "",
    "📌": "",
    "📊": "",
    "⚙️": "",
    "🏛️": "",
    "🎯": "",
    "📍": "",
    "🏆": "",
    "👋": "",
    "🤖": "",
    "📝": "",
    "🔍": "",
    "✨": "",
    "🚀": "",
}


def normalize_text_for_tts(text: str) -> str:
    """Normalize text into smooth, natural spoken Vietnamese for Text-to-Speech (TTS).

    Performs:
    1. HTML entity unescaping and tag stripping.
    2. Markdown cleaning (headings, code blocks, tables, bold/italic, links, quotes).
    3. Emoji removal and contextual replacement (✅ -> "đạt", ❌ -> "chưa đạt").
    4. Academic acronym expansion (GPA, ĐRL, ĐATN, MSSV, NTU, KKHT...).
    5. Math symbol conversion (≥ -> "lớn hơn hoặc bằng", % -> "phần trăm", / -> "trên").
    6. Sentence rhythm and punctuation smoothing for Web Speech API.

    Args:
        text: Raw response text (possibly containing Markdown, tables, emojis).

    Returns:
        str: Cleaned, natural spoken Vietnamese text.
    """
    if not text or not text.strip():
        return ""

    result = text

    # 1. Decode HTML entities and strip HTML tags
    result = html.unescape(result)
    result = re.sub(r"<[^>]+>", " ", result)

    # 2. Markdown tables: Convert rows into natural speech sentences or clean table syntax
    # If there are table rows like "| Tiêu chí | Tài liệu | Quy định | Đánh giá |", remove header separator lines
    result = re.sub(r"\|(?:\s*[-:]+\s*\|)+", "\n", result)
    # Convert "| A | B | C | D |" to "A: B. C: D."
    def format_table_row(match: re.Match) -> str:
        row_str = match.group(0).strip("|").strip()
        cells = [c.strip() for c in row_str.split("|") if c.strip()]
        if not cells:
            return ""
        # If it's a table header (contains Tiêu chí / Đánh giá)
        if any(h in cells[0].lower() for h in ["tiêu chí", "stt", "hạng mục"]):
            return ""
        return ", ".join(cells) + ". "

    result = re.sub(r"^\|[^\n]+\|$", format_table_row, result, flags=re.MULTILINE)

    # 3. Clean Markdown formatting
    # Code blocks
    result = re.sub(r"```[\s\S]*?```", " ", result)
    result = re.sub(r"`([^`]+)`", r"\1", result)
    # Links: [text](url) -> text
    result = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", result)
    # Images: ![alt](url) -> ""
    result = re.sub(r"!\[[^\]]*\]\([^\)]+\)", "", result)
    # Headers (#, ##, ###)
    result = re.sub(r"^#{1,6}\s*", "", result, flags=re.MULTILINE)
    # Horizontal rules (---, ===, ***)
    result = re.sub(r"^[-=_*]{3,}\s*$", " ", result, flags=re.MULTILINE)
    # Blockquotes (> text)
    result = re.sub(r"^>\s*", "", result, flags=re.MULTILINE)
    # Bold / Italic / Strikethrough
    result = re.sub(r"\*\*([^*]+)\*\*", r"\1", result)
    result = re.sub(r"\*([^*]+)\*", r"\1", result)
    result = re.sub(r"__([^_]+)__", r"\1", result)
    result = re.sub(r"_([^_]+)_", r"\1", result)
    result = re.sub(r"~~([^~]+)~~", r"\1", result)
    # Bullet lists (- item, * item, + item)
    result = re.sub(r"^[\s]*[-*+]\s+", "", result, flags=re.MULTILINE)
    # Numbered lists (1. item -> item)
    result = re.sub(r"^[\s]*\d+\.\s+", "", result, flags=re.MULTILINE)

    # 4. Handle Emojis
    for emoji, replacement in EMOJI_REPLACEMENTS.items():
        result = result.replace(emoji, replacement)
    # Strip any remaining high Unicode emojis
    result = re.sub(r"[\U00010000-\U0010ffff]", "", result)

    # 5. Expand Math and Comparison Symbols
    for symbol_pat, replacement in MATH_SYMBOL_EXPANSIONS.items():
        result = re.sub(symbol_pat, replacement, result)

    # Fraction/Scale reading: e.g. 3.6/4.0 -> "3.6 trên 4.0", 15/20 -> "15 trên 20"
    result = re.sub(r"(\d+(?:[\.,]\d+)?)\s*/\s*(\d+(?:[\.,]\d+)?)", r"\1 trên \2", result)

    # 6. Specific Credit abbreviation: "15 TC" -> "15 tín chỉ", "số TC" -> "số tín chỉ"
    result = re.sub(r"(\d+)\s*TC\b", r"\1 tín chỉ", result)
    result = re.sub(r"\bsố\s+TC\b", "số tín chỉ", result, flags=re.IGNORECASE)

    # 7. Expand Academic abbreviations
    for abbr_pat, expansion in ACADEMIC_EXPANSIONS.items():
        result = re.sub(abbr_pat, expansion, result)

    # 8. Punctuation and Spacing cleanup
    # Remove technical citation markers like [Tài liệu 1], [Điều 12]
    result = re.sub(r"\[Tài liệu\s*\d+\]:?", "", result, flags=re.IGNORECASE)
    # Replace multiple dots (ellipsis) with single period
    result = re.sub(r"\.{2,}", ". ", result)
    result = re.sub(r"[-–—]{2,}", " - ", result)
    # Replace newlines with period and space
    result = re.sub(r"\s*\n+\s*", ". ", result)
    # Clean up repetitive periods like ".. " or ". . "
    result = re.sub(r"(?:\s*\.){2,}", ".", result)
    # Clean up orphan punctuation spaces before punctuation
    result = re.sub(r"\s+([,\.\?!;:])", r"\1", result)
    # Add space after punctuation if missing (except inside decimals like 3.6 or 4.0)
    result = re.sub(r"(?<!\d)([\.\?!;:])(?!\d|\s)", r"\1 ", result)
    # Clean up multiple spaces
    result = re.sub(r"\s{2,}", " ", result)

    return result.strip()


class VoiceService:
    """Service handling audio transcription and speech synthesis preparation."""

    def __init__(self, model: str = settings.LLM_MODEL) -> None:
        self.model = model or "gemini-2.5-flash"

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        mime_type: str = "audio/webm",
    ) -> str:
        """Transcribe speech in Vietnamese from audio data using Gemini multimodal capabilities.

        Args:
            audio_bytes: Raw binary audio payload.
            mime_type: MIME type of the recorded audio (e.g., 'audio/webm', 'audio/wav', 'audio/mp3').

        Returns:
            str: Transcribed text string in Vietnamese.
        """
        if not audio_bytes:
            raise ValueError("Audio data is empty.")

        valid_keys = getattr(key_manager, "valid_gemini_keys", [k for k in getattr(key_manager, "_keys", []) if is_valid_gemini_key(k)])
        max_retries = max(len(valid_keys), 3)
        last_error: Optional[Exception] = None

        prompt = (
            "Bạn là chuyên gia nhận dạng giọng nói tiếng Việt. "
            "Hãy chuyển đổi chính xác lời nói tiếng Việt trong đoạn âm thanh này thành văn bản thuần túy. "
            "Giữ đúng dấu câu và câu hỏi. Chỉ trả về nội dung đã nói, không kèm theo bất kỳ lời chào, bình luận hay nhãn nào."
        )

        for attempt in range(max_retries):
            api_key = key_manager.get_next_key()
            if not is_valid_gemini_key(api_key):
                continue
            try:
                client = key_manager.get_client(api_key=api_key)
                audio_part = types.Part.from_bytes(data=audio_bytes, mime_type=mime_type)

                response = await client.aio.models.generate_content(
                    model=self.model,
                    contents=[audio_part, prompt],
                )

                transcribed_text = response.text or ""
                cleaned = transcribed_text.strip()
                key_manager.mark_success(api_key)
                logger.info("Successfully transcribed audio: %s", cleaned)
                return cleaned

            except Exception as exc:
                last_error = exc
                key_manager.handle_api_error(api_key, exc)
                logger.warning(
                    "Speech transcription failed with key ...%s on attempt %d: %s",
                    api_key[-6:] if len(api_key) >= 6 else "***",
                    attempt + 1,
                    exc,
                )

        logger.error("Failed to transcribe audio after %d attempts: %s", max_retries, last_error)
        raise RuntimeError(f"Audio transcription service failed: {last_error}") from last_error

    async def synthesize_speech_info(self, text: str) -> Dict[str, Any]:
        """Prepare speech synthesis metadata and normalized spoken text for frontend Web Speech API playback.

        Args:
            text: Text to be vocalized.

        Returns:
            Dict[str, Any]: Normalized spoken text and synthesis instructions for Web Speech API.
        """
        raw_text = (text or "").strip()
        normalized_text = normalize_text_for_tts(raw_text)

        return {
            "text": normalized_text,
            "raw_text": raw_text,
            "lang": "vi-VN",
            "rate": 1.0,
            "pitch": 1.0,
            "engine": "web_speech_api",
        }


# Singleton instance
voice_service: VoiceService = VoiceService()
