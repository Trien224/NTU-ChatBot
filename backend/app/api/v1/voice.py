"""Voice processing API endpoints for speech-to-text transcription and audio configurations."""
import logging
from typing import Any, Dict, Optional, Tuple
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from app.core.security import (
    SlidingWindowRateLimiter,
    get_client_ip,
    require_student_or_admin,
    safe_error_detail,
)
from app.services.voice_service import voice_service

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_VOICE_FILE_SIZE_BYTES: int = 15 * 1024 * 1024  # 15 MB
VOICE_RATE_LIMIT_MAX_REQUESTS: int = 20
VOICE_RATE_LIMIT_WINDOW_SECONDS: int = 60

voice_rate_limiter: SlidingWindowRateLimiter = SlidingWindowRateLimiter(
    max_requests=VOICE_RATE_LIMIT_MAX_REQUESTS,
    window_seconds=VOICE_RATE_LIMIT_WINDOW_SECONDS,
)


def reset_voice_rate_limiter() -> None:
    """Reset in-memory voice transcription rate limiter cleanly."""
    voice_rate_limiter.reset()


@router.post(
    "/transcribe",
    summary="Chuyển đổi giọng nói thành văn bản (Speech-to-Text)",
    description="Nhận tệp âm thanh ghi âm từ microphone người dùng đã đăng nhập (WebM, WAV, MP3, OGG) và chuyển hóa thành văn bản tiếng Việt.",
)
async def transcribe_audio_endpoint(
    request: Request,
    audio: UploadFile = File(..., description="Tệp âm thanh ghi âm từ trình duyệt"),
    _auth: Tuple[Optional[str], bool] = Depends(require_student_or_admin),
) -> Dict[str, Any]:
    """Transcribe recorded speech into Vietnamese text for authenticated students or admins."""
    client_ip = get_client_ip(request)
    retry_after = voice_rate_limiter.consume(client_ip, "voice_transcribe")
    if retry_after is not None:
        logger.warning(
            "Voice transcription rate limited for client_ip=%s",
            client_ip,
            extra={
                "stage": "authz",
                "event": "voice_transcribe_rate_limited",
                "status": "error",
                "meta": {"client_ip": client_ip, "retry_after": retry_after},
            },
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Bạn gửi yêu cầu ghi âm quá nhanh. Vui lòng thử lại sau {retry_after} giây.",
            headers={"Retry-After": str(retry_after)},
        )

    if not audio.filename or not audio.filename.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tệp âm thanh không hợp lệ.",
        )

    if hasattr(audio, "size") and isinstance(audio.size, int) and audio.size > MAX_VOICE_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Tệp âm thanh vượt quá giới hạn 15 MB.",
        )

    try:
        chunks = []
        total_bytes = 0
        while True:
            chunk = await audio.read(1024 * 1024)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > MAX_VOICE_FILE_SIZE_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail="Tệp âm thanh vượt quá giới hạn 15 MB.",
                )
            chunks.append(chunk)
        audio_bytes = b"".join(chunks)
        if not audio_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Dữ liệu âm thanh rỗng.",
            )

        mime_type = audio.content_type or "audio/webm"
        # Sanitize mime_type if generic octet-stream
        if mime_type == "application/octet-stream":
            ext = audio.filename.split(".")[-1].lower() if "." in audio.filename else "webm"
            mime_type = f"audio/{ext}"

        logger.info("Transcribing audio file '%s' (%s, %d bytes)", audio.filename, mime_type, len(audio_bytes))
        transcribed_text = await voice_service.transcribe_audio(
            audio_bytes=audio_bytes,
            mime_type=mime_type,
        )

        return {
            "text": transcribed_text,
            "status": "success",
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error in audio transcription endpoint")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi nhận diện giọng nói.", exc),
        ) from exc


@router.get(
    "/config",
    summary="Lấy cấu hình phát âm thanh tiếng Việt",
    description="Cung cấp các thông số ngôn ngữ và tham số phát âm thanh (Web Speech API) cho phía Frontend.",
)
async def get_voice_config() -> Dict[str, Any]:
    """Retrieve Vietnamese voice synthesis parameters for the web client."""
    try:
        config = await voice_service.synthesize_speech_info(text="")
        return config
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error retrieving voice config")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_detail("Lỗi khi lấy thông số âm thanh.", exc),
        ) from exc
