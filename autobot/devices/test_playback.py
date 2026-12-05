"""
Phát thử ra loa mọi thiết bị đang rảnh:
- play_test_tts: 1 câu giọng đọc (nút "Phát thử ra loa" trên Dashboard)
- play_audio_file: 1 file WAV / PCM có sẵn (bài hát, nhạc nền...) qua POST /api/play_audio
"""
import io
import wave
from typing import Any, Dict, List, Tuple

import numpy as np

from autobot.config.store import CFG
from autobot.core.audio_format import BYTES_PER_SECOND, SAMPLE_RATE
from autobot.core.logger import write_log
from autobot.devices.registry import ACTIVE_DEVICES, STATE_LISTENING, STATE_TEST_TTS
from autobot.tts.playback import PacedPcmSender, boost_tts_pcm
from autobot.tts.synthesizer import synth_clause_pcm

DEFAULT_TEST_TEXT = "Xin chào, đây là giọng đọc thử ở mức âm lượng hiện tại."
MAX_AUDIO_SECONDS = 600  # file phát thử dài nhất 10 phút


def _idle_targets() -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """(thiết bị rảnh nhận PCM, payload lỗi nếu không có thiết bị nào)"""
    if not ACTIVE_DEVICES:
        return [], {"ok": False, "message": "Chưa có thiết bị nào kết nối"}
    targets = [d for d in list(ACTIVE_DEVICES.values()) if not d["busy"] and d["output_format"] == "pcm"]
    if not targets:
        return [], {"ok": False, "message": "Thiết bị đang bận xử lý lượt nói, thử lại sau vài giây"}
    return targets, {}


async def _send_to_devices(targets: List[Dict[str, Any]], pcm: bytes, caption: str) -> int:
    """Gửi PCM 16kHz mono xuống từng thiết bị (đánh dấu bận trong lúc phát). Trả về số thiết bị đã phát."""
    sent = 0
    for d in targets:
        d["busy"] = True
        d["state"] = STATE_TEST_TTS
        try:
            ws = d["ws"]
            await ws.send_text("START_OF_TTS")
            await ws.send_text(f"AI:{caption}")
            await PacedPcmSender(ws, d["send_lead"]).send(pcm)
            await ws.send_text("END_OF_TTS")
            sent += 1
        except Exception as e:
            write_log("TEST_TTS", f"Lỗi gửi tới {d['addr']}: {e}")
        finally:
            d["busy"] = False
            d["state"] = STATE_LISTENING
    return sent


async def play_test_tts(text: str) -> Tuple[int, Dict[str, Any]]:
    """Trả về (HTTP status, payload JSON)"""
    text = text.strip()[:200] or DEFAULT_TEST_TEXT
    targets, err = _idle_targets()
    if not targets:
        return 409, err

    pcm, engine_name = await synth_clause_pcm(text)
    if not pcm:
        return 500, {"ok": False, "message": f"Không tổng hợp được giọng ({engine_name})"}
    pcm, pk_in, pk_out, _ = boost_tts_pcm(pcm)

    sent = await _send_to_devices(targets, pcm, text)
    msg = (f"Đã phát thử trên {sent} thiết bị: {engine_name}, dài {len(pcm) / BYTES_PER_SECOND:.1f}s, "
           f"âm lượng đỉnh {pk_in:.0f}% → {pk_out:.0f}% (+{float(CFG['tts_boost_db']):.0f}dB)")
    write_log("TEST_TTS", f"🔈 {msg}")
    return 200, {"ok": sent > 0, "message": msg}


def decode_audio(data: bytes) -> bytes:
    """
    WAV 16-bit (mọi tần số, mono/stereo) -> PCM 16kHz mono. Không phải WAV -> coi là PCM thô 16kHz mono.
    Lỗi định dạng -> ValueError.
    """
    if data[:4] != b"RIFF":
        return data[: len(data) // 2 * 2]
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            ch, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            frames = w.readframes(w.getnframes())
    except Exception as e:
        raise ValueError(f"WAV lỗi: {e}")
    if width != 2:
        raise ValueError(f"chỉ nhận WAV 16-bit (file là {width * 8}-bit)")
    x = np.frombuffer(frames[: len(frames) // (2 * ch) * 2 * ch], dtype=np.int16).astype(np.float32)
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)  # trộn về mono
    if rate != SAMPLE_RATE and len(x):
        n_out = int(len(x) * SAMPLE_RATE / rate)
        x = np.interp(np.linspace(0, len(x) - 1, n_out), np.arange(len(x)), x)
    return np.clip(x, -32768, 32767).astype(np.int16).tobytes()


async def play_audio_file(data: bytes, caption: str = "") -> Tuple[int, Dict[str, Any]]:
    """Phát 1 file âm thanh có sẵn (không tăng âm lượng như giọng đọc: nhạc đã được master sẵn)."""
    targets, err = _idle_targets()
    if not targets:
        return 409, err
    try:
        pcm = decode_audio(data)
    except ValueError as e:
        return 400, {"ok": False, "message": str(e)}
    seconds = len(pcm) / BYTES_PER_SECOND
    if seconds < 0.1:
        return 400, {"ok": False, "message": "File âm thanh rỗng"}
    if seconds > MAX_AUDIO_SECONDS:
        return 413, {"ok": False, "message": f"File dài {seconds:.0f}s, tối đa {MAX_AUDIO_SECONDS}s"}

    caption = caption.strip()[:200] or "Phát nhạc"
    sent = await _send_to_devices(targets, pcm, caption)
    msg = f"Đã phát file trên {sent} thiết bị: {caption}, dài {seconds:.1f}s"
    write_log("TEST_TTS", f"🎵 {msg}")
    return 200, {"ok": sent > 0, "message": msg}
