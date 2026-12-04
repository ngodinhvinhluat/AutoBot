"""Chọn bộ nhận dạng giọng nói theo cài đặt stt_engine: Google (miễn phí) hoặc ElevenLabs Scribe; Scribe lỗi -> Google."""
from typing import Tuple

from autobot.audio.dsp import clean_and_normalize_pcm, raw_pcm_to_wav_bytes
from autobot.config.store import CFG
from autobot.stt.google_stt import speech_to_text


def transcribe(raw_pcm: bytes) -> Tuple[str, str]:
    """Âm thanh gốc 1 lượt nói -> (chữ, tên bộ nhận dạng). Chữ rỗng = không nghe ra lời"""
    pcm = clean_and_normalize_pcm(raw_pcm)  # khử ù (nếu bật) + chặn tần thấp 80Hz (hoặc thông dải nếu bật) + AGC
    if CFG["stt_engine"] == "elevenlabs":
        from autobot.stt.elevenlabs_stt import scribe_transcribe
        text = scribe_transcribe(pcm)
        if text is not None:
            return text, f"ElevenLabs {CFG['elevenlabs_stt_model']}"
    return speech_to_text(raw_pcm_to_wav_bytes(pcm)), "Google"
