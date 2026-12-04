"""
Nhận dạng giọng nói bằng ElevenLabs Scribe (POST /v1/speech-to-text).
Khóa: ELEVENLABS_STT_API_KEY (khóa riêng có quyền Speech to Text); không đặt thì dùng chung ELEVENLABS_API_KEY với TTS.
Gửi thẳng PCM 16kHz/16-bit/mono (file_format=pcm_s16le_16) -> không phải đóng gói WAV/FLAC như Google STT.
"""
import time
from typing import Dict, Optional, Tuple

import requests

from autobot.config.store import CFG
from autobot.core.logger import write_log
from autobot.tts.elevenlabs_engine import API_BASE, api_key as tts_api_key

_TIMEOUT = (5, 20)  # (kết nối, đọc) giây

# Lỗi CỐ ĐỊNH (sai khóa, khóa thiếu quyền Speech to Text, hết quota...) -> tạm không gọi Scribe, dùng Google STT.
# Đổi khóa / model là bỏ chặn ngay; giữ nguyên thì thử lại sau _BLOCK_RETRY_SECONDS.
_PERMANENT_STATUS = (400, 401, 402, 403, 404, 422)
_BLOCK_RETRY_SECONDS = 600
_blocked: Dict[Tuple[str, str], float] = {}


def api_key() -> str:
    """Khóa riêng cho STT (ELEVENLABS_STT_API_KEY), không có thì dùng chung khóa TTS"""
    from autobot.core.secrets import get_secret
    return get_secret("ELEVENLABS_STT_API_KEY") or tts_api_key()


def _language_code() -> str:
    """stt_language dạng "vi-VN" -> "vi" (Scribe nhận ISO-639-1)"""
    return str(CFG["stt_language"]).split("-")[0].lower()


def scribe_transcribe(pcm16k: bytes) -> Optional[str]:
    """
    PCM 16kHz -> chữ. "" = Scribe trả về rỗng (tạp âm / không có lời).
    None = không gọi được (thiếu khóa, bị chặn, lỗi mạng / HTTP) -> bên gọi chuyển sang Google STT.
    """
    key = api_key()
    if not key:
        write_log("STT_WARN", "Chọn STT ElevenLabs nhưng chưa có ELEVENLABS_STT_API_KEY / ELEVENLABS_API_KEY -> dùng Google STT")
        return None
    model = CFG["elevenlabs_stt_model"]
    block_key = (key, model)
    since = _blocked.get(block_key)
    if since is not None:
        if time.monotonic() - since < _BLOCK_RETRY_SECONDS:
            return None
        _blocked.pop(block_key, None)

    data = {
        "model_id": model,
        "language_code": _language_code(),
        "file_format": "pcm_s16le_16",
        "tag_audio_events": "false",  # không chèn "(tiếng cười)"... vào câu gửi AI
    }
    try:
        r = requests.post(
            f"{API_BASE}/speech-to-text",
            headers={"xi-api-key": key},
            data=data,
            files={"file": ("turn.pcm", pcm16k, "application/octet-stream")},
            timeout=_TIMEOUT,
        )
    except Exception as e:
        write_log("STT_WARN", f"ElevenLabs STT lỗi mạng: {e} -> dùng Google STT cho lượt này")
        return None
    if r.status_code != 200:
        if r.status_code in _PERMANENT_STATUS:
            _blocked[block_key] = time.monotonic()
            hint = " (khóa cần quyền Speech to Text)" if r.status_code in (401, 403) else ""
            write_log("STT_WARN", f"ElevenLabs STT HTTP {r.status_code}{hint}: {r.text[:300]} -> dùng Google STT, "
                                  f"thử lại sau {_BLOCK_RETRY_SECONDS // 60} phút hoặc khi đổi khóa / model")
        else:
            write_log("STT_WARN", f"ElevenLabs STT HTTP {r.status_code}: {r.text[:300]} -> dùng Google STT cho lượt này")
        return None
    try:
        return str(r.json().get("text") or "").strip()
    except Exception as e:
        write_log("STT_WARN", f"ElevenLabs STT trả về không đọc được: {e} -> dùng Google STT cho lượt này")
        return None
