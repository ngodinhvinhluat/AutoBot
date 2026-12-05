"""
Bài có lời không, lời bắt đầu ở giây thứ mấy: cho ElevenLabs Scribe nghe đoạn đầu bài (tự nhận ngôn ngữ).
Dùng để: ưu tiên bản có người hát khi tự tải, và phát đoạn ngắn bắt đầu ngay chỗ có lời (bỏ nhạc dạo dài).
"""
from dataclasses import dataclass
from typing import Optional

import requests

from autobot.config.store import CFG
from autobot.core.audio_format import SAMPLE_RATE
from autobot.core.logger import write_log
from autobot.stt.elevenlabs_stt import api_key as stt_api_key
from autobot.tts.elevenlabs_engine import API_BASE

SCAN_SECONDS = 90          # nghe tối đa 90s đầu bài (lời thường vào trước đó)
MIN_WORDS = 8              # ít hơn: coi như không có lời (Scribe đôi khi nghe nhầm vài từ trong nhạc không lời)
MIN_SPAN_SECONDS = 4.0     # các từ phải trải dài ít nhất chừng này (không phải 1 tiếng hô)
LEAD_IN_SECONDS = 1.0      # bắt đầu phát trước câu hát đầu 1s
_TIMEOUT = (5, 60)


@dataclass
class VocalInfo:
    has_vocals: bool
    start: float = 0.0     # giây bắt đầu đoạn phát (đã lùi LEAD_IN_SECONDS)
    words: int = 0
    text: str = ""


def detect(pcm: bytes) -> Optional[VocalInfo]:
    """PCM 16kHz mono -> VocalInfo; None = không kiểm tra được (thiếu khóa / lỗi mạng) -> coi như chưa biết"""
    key = stt_api_key()
    if not key:
        return None
    clip = pcm[: SCAN_SECONDS * SAMPLE_RATE * 2]
    try:
        r = requests.post(f"{API_BASE}/speech-to-text", headers={"xi-api-key": key}, timeout=_TIMEOUT,
                          data={"model_id": CFG["elevenlabs_stt_model"], "file_format": "pcm_s16le_16",
                                "tag_audio_events": "false",
                                "timestamps_granularity": "word"},
                          files={"file": ("song.pcm", clip, "application/octet-stream")})
    except Exception as e:
        write_log("MUSIC", f"Không kiểm tra được lời bài hát (Scribe lỗi mạng: {e})")
        return None
    if r.status_code != 200:
        write_log("MUSIC", f"Không kiểm tra được lời bài hát (Scribe HTTP {r.status_code}: {r.text[:200]})")
        return None
    words = [w for w in (r.json().get("words") or []) if w.get("type") == "word" and str(w.get("text", "")).strip()]
    text = " ".join(str(w["text"]).strip() for w in words)[:200]
    if len(words) < MIN_WORDS or float(words[-1]["end"]) - float(words[0]["start"]) < MIN_SPAN_SECONDS:
        return VocalInfo(False, 0.0, len(words), text)
    return VocalInfo(True, max(0.0, float(words[0]["start"]) - LEAD_IN_SECONDS), len(words), text)
