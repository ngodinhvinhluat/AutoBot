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
# Đo từ VN (12/2026, stream, mẩu đầu): v4 Turbo ~0.62s, Flash ~0.63-0.76s, v3 ~1.1-1.25s, v4 ~1.25-1.33s.
# Giá / 1.000 ký tự: v4 Turbo = Flash = $0.04; v4 = v3 = $0.08. Model có 😄 hiểu audio tags -> emoji thành tiếng cười.
MODEL_OPTIONS: List[List[str]] = [
    ["eleven_v4_turbo", "v4 Turbo — nhanh, biết cười 😄 (khuyên dùng)"],
    ["eleven_v4", "v4 — tự nhiên nhất, chậm hơn, giá x2 😄"],
    ["eleven_flash_v2_5", "Flash v2.5 — nhanh, không cười được"],
    ["eleven_turbo_v2_5", "Turbo v2.5 — cũ, không cười được"],
    ["eleven_v3", "v3 — biểu cảm, chậm, giá x2 😄"],
]
_LANGUAGE_CODE_MODELS = ("eleven_v4_turbo", "eleven_v4", "eleven_flash_v2_5", "eleven_turbo_v2_5", "eleven_v3")

# Giọng premade "Sarah" (đa ngôn ngữ) khi chưa chọn giọng nào trong tài khoản
DEFAULT_VOICE_ID = "EXAVITQu4vr4xnSDxMaL"


def api_key() -> str:
    from autobot.core.secrets import get_secret
    return get_secret("ELEVENLABS_API_KEY")


LIBRARY_LANGUAGE = "vi"
LIBRARY_PAGE_SIZE = 100
last_voice_note = ""  # kết quả lần tải danh sách giọng gần nhất (hiện trên Dashboard khi bấm "Tải lại")


def _label(*parts: Any) -> str:
    return " · ".join(str(x) for x in parts if x)


def _account_voices(key: str) -> List[List[str]]:
    """Giọng trong tài khoản: premade, tự tạo, clone, giọng Library đã thêm vào My Voices."""
    r = requests.get(f"{API_BASE}/voices", headers={"xi-api-key": key}, timeout=(3, 8))
    r.raise_for_status()
    out = []
    for v in r.json().get("voices", []):
        lb = v.get("labels") or {}
        out.append([v["voice_id"], f"👤 {v.get('name', v['voice_id'])} — " + _label(v.get("category"), lb.get("gender"), lb.get("accent"))])
    return out


def _library_voices(key: str) -> List[List[str]]:
    """Giọng chung trong Voice Library theo ngôn ngữ (dùng thẳng bằng voice_id; gói Free không gọi được qua API)."""
    r = requests.get(f"{API_BASE}/shared-voices", headers={"xi-api-key": key}, timeout=(3, 8),
                     params={"language": LIBRARY_LANGUAGE, "page_size": LIBRARY_PAGE_SIZE, "sort": "trending"})
    r.raise_for_status()
    out = []
    for v in r.json().get("voices", []):
        out.append([v["voice_id"], f"📚 {v.get('name', v['voice_id'])} — " +
                    _label(v.get("gender"), v.get("age"), v.get("accent"), v.get("use_case"))])
    return out


def fetch_voice_options(default_voice_id: str) -> List[List[str]]:
    """
    [[voice_id, nhãn], ...] = giọng tài khoản (👤) + Voice Library tiếng Việt (📚) + ELEVENLABS_VOICES trong .env (📝).
    Hai nguồn đầu cần khóa có quyền Voices: Read; thiếu quyền / lỗi mạng thì chỉ còn danh sách trong .env.
    """
    global last_voice_note
    opts: List[List[str]] = []
    notes: List[str] = []
    key = api_key()
    if key:
        for name, fn in (("tài khoản", _account_voices), ("Voice Library", _library_voices)):
            try:
                got = fn(key)
                opts += [o for o in got if o[0] not in {x[0] for x in opts}]
                notes.append(f"{len(got)} giọng {name}")
            except requests.HTTPError as e:
                code = e.response.status_code if e.response is not None else "?"
                hint = " (khóa thiếu quyền Voices: Read)" if code == 401 else ""
                notes.append(f"không tải được giọng {name}: HTTP {code}{hint}")
            except Exception as e:
                notes.append(f"không tải được giọng {name}: {e}")
    else:
        notes.append("chưa có ELEVENLABS_API_KEY")

    # Giọng khai tay trong .env: ELEVENLABS_VOICES=id:Tên,id:Tên
    known = {o[0] for o in opts}
    n_env = 0
    for item in os.environ.get("ELEVENLABS_VOICES", "").split(","):
        vid, _, name = item.strip().partition(":")
        vid = vid.strip()
        if vid and vid not in known:
            opts.append([vid, f"📝 {name.strip() or vid} — khai trong .env"])
            known.add(vid)
            n_env += 1
    notes.append(f"{n_env} giọng khai trong .env")
    if default_voice_id not in known:
        opts.insert(0, [default_voice_id, f"📝 {default_voice_id} — ELEVENLABS_VOICE_ID"])
    last_voice_note = ", ".join(notes)
    write_log("TTS", f"Danh sách giọng ElevenLabs: {last_voice_note}")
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
