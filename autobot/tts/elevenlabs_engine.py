"""
Bộ tổng hợp ElevenLabs (cloud): gọi REST text-to-speech, xin thẳng PCM 16kHz 16-bit mono (output_format=pcm_16000)
nên không cần giải mã MP3 — đúng định dạng gửi xuống ESP32.

Khóa API đặt trong .env: ELEVENLABS_API_KEY. Giọng, model, các thông số voice_settings chỉnh trên Dashboard.
Danh sách giọng lấy từ tài khoản ElevenLabs (GET /v1/voices) lúc khởi động server.
"""
import os
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple

import requests

from autobot.core.logger import write_log

API_BASE = "https://api.elevenlabs.io/v1"
OUTPUT_FORMAT = "pcm_16000"  # = autobot.core.audio_format (16kHz, 16-bit, mono)
_TIMEOUT = (5, 30)           # (kết nối, đọc) giây

# Model hỗ trợ tiếng Việt. eleven_multilingual_v2 KHÔNG có tiếng Việt nên không đưa vào.
MODEL_OPTIONS: List[List[str]] = [
    ["eleven_v4", "v4 — mới nhất, giọng tự nhiên nhất; chậm hơn Flash (~3s cho câu 5s)"],
    ["eleven_flash_v2_5", "Flash v2.5 — nhanh nhất (~75ms), rẻ nhất, khuyến nghị cho hội thoại"],
    ["eleven_turbo_v2_5", "Turbo v2.5 — chất lượng cao hơn Flash, vẫn nhanh"],
    ["eleven_v3", "v3 — biểu cảm nhất, chậm hơn (không hợp hội thoại thời gian thực)"],
]
_LANGUAGE_CODE_MODELS = ("eleven_v4", "eleven_flash_v2_5", "eleven_turbo_v2_5", "eleven_v3")

# Giọng premade "Sarah" (đa ngôn ngữ) khi chưa chọn giọng nào trong tài khoản
DEFAULT_VOICE_ID = "EXAVITQu4vr4xnSDxMaL"


def api_key() -> str:
    return os.environ.get("ELEVENLABS_API_KEY", "").strip()


def fetch_voice_options(default_voice_id: str) -> List[List[str]]:
    """[[voice_id, nhãn], ...] từ tài khoản. Không có khóa / lỗi mạng -> chỉ còn giọng mặc định."""
    opts: List[List[str]] = []
    key = api_key()
    if key:
        try:
            r = requests.get(f"{API_BASE}/voices", headers={"xi-api-key": key}, timeout=(3, 5))
            r.raise_for_status()
            for v in r.json().get("voices", []):
                labels = v.get("labels") or {}
                extra = " · ".join(x for x in (v.get("category"), labels.get("gender"), labels.get("accent")) if x)
                opts.append([v["voice_id"], f"{v.get('name', v['voice_id'])}" + (f" — {extra}" if extra else "")])
        except Exception as e:
            write_log("TTS_WARN", f"Không lấy được danh sách giọng ElevenLabs: {e}")
    # Giọng khai tay trong .env: ELEVENLABS_VOICES=id:Tên,id:Tên (khi khóa không có quyền Voices: Read)
    known = {o[0] for o in opts}
    for item in os.environ.get("ELEVENLABS_VOICES", "").split(","):
        vid, _, name = item.strip().partition(":")
        vid = vid.strip()
        if vid and vid not in known:
            opts.append([vid, f"{name.strip() or vid} — khai trong .env"])
            known.add(vid)
    if default_voice_id not in known:
        opts.insert(0, [default_voice_id, f"{default_voice_id} (mặc định trong .env)"])
    return opts


# Lỗi CỐ ĐỊNH theo (khóa, giọng, model): sai khóa, hết quota, giọng Library trên gói Free (402), giọng/model không tồn tại.
# Ghi nhớ để không gọi lại mỗi mệnh đề (mỗi lần mất ~1s rồi mới sang Edge-TTS). Đổi giọng / model / khóa
# là bỏ chặn ngay; giữ nguyên thì thử lại sau _BLOCK_RETRY_SECONDS (vd. vừa nâng gói trên elevenlabs.io).
_PERMANENT_STATUS = (400, 401, 402, 403, 404, 422)
_BLOCK_RETRY_SECONDS = 600
_blocked: Dict[Tuple[str, str, str], float] = {}  # (khóa, giọng, model) -> thời điểm bị chặn
_CHUNK_BYTES = 6400  # 0.2s PCM 16kHz mỗi mẩu khi phát dần


def _request() -> Optional[Tuple[str, Dict[str, Any], Dict[str, str], Tuple[str, str, str]]]:
    """(url, body, headers, khóa_chặn) theo cấu hình hiện tại, hoặc None nếu không gọi được (thiếu khóa / đang bị chặn)."""
    from autobot.config.store import CFG  # import muộn: schema -> module này -> store -> schema

    key = api_key()
    if not key:
        write_log("TTS_WARN", "Chưa có ELEVENLABS_API_KEY trong .env -> dùng Edge-TTS")
        return None
    voice, model = CFG["elevenlabs_voice"], CFG["elevenlabs_model"]
    block_key = (key, voice, model)
    since = _blocked.get(block_key)
    if since is not None:
        if time.monotonic() - since < _BLOCK_RETRY_SECONDS:
            return None
        _blocked.pop(block_key, None)

    body: Dict[str, Any] = {
        "model_id": model,
        "voice_settings": {
            "stability": float(CFG["elevenlabs_stability"]),
            "similarity_boost": float(CFG["elevenlabs_similarity"]),
            "style": float(CFG["elevenlabs_style"]),
            "use_speaker_boost": bool(CFG["elevenlabs_speaker_boost"]),
            "speed": float(CFG["elevenlabs_speed"]),
        },
    }
    if model in _LANGUAGE_CODE_MODELS:
        body["language_code"] = "vi"
    headers = {"xi-api-key": key, "Accept": "audio/pcm"}
    return f"{API_BASE}/text-to-speech/{voice}", body, headers, block_key


def _handle_error(status: int, detail: str, block_key: Tuple[str, str, str]) -> None:
    if status in _PERMANENT_STATUS:
        _blocked[block_key] = time.monotonic()
        write_log("TTS_WARN", f"ElevenLabs HTTP {status}: {detail[:300]} -> dùng Edge-TTS cho giọng {block_key[1]} / "
                              f"{block_key[2]}, thử lại sau {_BLOCK_RETRY_SECONDS // 60} phút hoặc khi đổi giọng/model")
    else:
        write_log("TTS_WARN", f"ElevenLabs HTTP {status}: {detail[:300]} -> dùng Edge-TTS cho mệnh đề này")


def elevenlabs_synth_pcm(text: str) -> bytes:
    """Tổng hợp trọn 1 mệnh đề -> PCM 16kHz. Lỗi -> b"" (synthesizer tự chuyển sang Edge-TTS)."""
    text = text.strip()
    req = _request() if text else None
    if req is None:
        return b""
    url, body, headers, block_key = req
    try:
        r = requests.post(url, params={"output_format": OUTPUT_FORMAT}, json={**body, "text": text},
                          headers=headers, timeout=_TIMEOUT)
        if r.status_code != 200:
            _handle_error(r.status_code, r.text, block_key)
            return b""
        pcm = r.content
        return pcm[: len(pcm) // 2 * 2]  # bảo đảm chẵn byte (mẫu 16-bit)
    except Exception as e:
        write_log("TTS_WARN", f"ElevenLabs lỗi: {e} -> dùng Edge-TTS")
        return b""


def elevenlabs_stream_pcm(text: str, stop: threading.Event) -> Iterator[bytes]:
    """
    Phát dần: POST .../stream, trả từng mẩu PCM 16kHz (~0.2s) ngay khi server gửi về.
    Lỗi trước mẩu đầu -> không trả gì (synthesizer chuyển sang tổng hợp cả khối / Edge-TTS).
    Lỗi giữa chừng -> dừng ở mẩu đã có (không phát lặp lại câu bằng engine khác).
    """
    text = text.strip()
    req = _request() if text else None
    if req is None:
        return
    url, body, headers, block_key = req
    try:
        with requests.post(f"{url}/stream", params={"output_format": OUTPUT_FORMAT}, json={**body, "text": text},
                           headers=headers, timeout=_TIMEOUT, stream=True) as r:
            if r.status_code != 200:
                _handle_error(r.status_code, r.text, block_key)
                return
            carry = b""
            for chunk in r.iter_content(chunk_size=_CHUNK_BYTES):
                if stop.is_set():
                    return
                if not chunk:
                    continue
                data = carry + chunk
                cut = len(data) // 2 * 2  # mẩu mạng có thể cắt giữa 1 mẫu 16-bit
                carry = data[cut:]
                if cut:
                    yield data[:cut]
    except Exception as e:
        write_log("TTS_WARN", f"ElevenLabs stream lỗi: {e}")
