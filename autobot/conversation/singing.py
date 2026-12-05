"""
Bot hát theo yêu cầu - do AI tự hiểu ý người dùng (không bắt lệnh bằng luật cứng), giống chỉnh âm lượng.

1. Mỗi lượt gửi kèm câu nói một ghi chú (ai_rule): cách chèn thẻ [[HAT: tên bài | phong cách | lời]].
   Người dùng nói kiểu gì cũng được ("hát đi", "hát mừng sinh nhật mẹ", "hát một bài về mùa đông"...).
2. AI chèn thẻ ở ĐẦU câu trả lời rồi nói 1 câu ngắn dẫn vào bài. Server tách thẻ (ai/reply_tags.py) và gọi
   Eleven Music API NGAY khi thẻ xuất hiện -> trong lúc bot đọc câu dẫn thì bài hát đang được tạo (~5-10s).
3. Đọc xong câu trả lời thì phát bài hát (PCM 16kHz mono) ra loa thiết bị.

Thẻ AI phải đọc được hết lời trước khi tạo bài: lời bài đặt trong thẻ nên ReplyTagFilter giữ thẻ dài hơn thẻ thường.
Bài đã tạo được lưu lại (DATA_DIR/songs) -> yêu cầu lại đúng bài đó thì phát ngay, không tốn credit.
Thẻ [sings] của TTS không dùng: đo thử 12/2026 cả v3 / v4 / v4 Turbo đều chỉ đọc, không ra giai điệu.
"""
import asyncio
import hashlib
import os
import re
import time
from dataclasses import dataclass
from typing import List, Optional

import numpy as np
import requests

from autobot.ai.reply_tags import ReplyTag
from autobot.config.store import CFG
from autobot.core.logger import write_log
from autobot.core.paths import DATA_DIR
from autobot.tts.edge_engine import mp3_to_pcm_bytes
from autobot.tts.elevenlabs_engine import API_BASE, api_key

TAG_SING = "HAT"
SONGS_DIR = os.path.join(DATA_DIR, "songs")
MAX_CACHED_SONGS = 50
INTRO_MS = 3000             # đoạn nhạc dạo không lời đầu bài
LINES_PER_CHUNK = 4         # mỗi đoạn (verse/chorus) tối đa 4 dòng lời
MAX_LYRIC_LINES = 16
COMPOSE_TIMEOUT = (5, 180)  # (kết nối, đọc) giây - bài dài thì API trả chậm hơn
OUTPUT_FORMAT = "mp3_44100_128"  # xin MP3 rồi tự giải mã: pcm_16000 của Music API trả STEREO (khác TTS là mono)
PEAK_TARGET = 0.95          # chuẩn hóa đỉnh bài hát (nhạc đã master sẵn, không nén thêm như giọng đọc)
DEFAULT_STYLES = ["cheerful", "warm female vocal", "acoustic", "bright"]
# Mặc định hát không nhạc nền (người dùng muốn nhạc nền thì AI ghi co_nhac_nen ở phần thứ 4 của thẻ)
A_CAPPELLA_STYLES = ["a cappella", "solo vocal", "clear voice"]
A_CAPPELLA_NEGATIVE = ["instruments", "piano", "drums", "guitar", "bass", "bells", "backing track"]

_SECTION_NAMES = ("Verse", "Chorus", "Verse 2", "Chorus")


@dataclass
class SongRequest:
    title: str
    styles: List[str]
    lines: List[str]
    backing: bool = False   # có nhạc nền

    def key(self, seconds: int, model: str) -> str:
        raw = "\n".join([model, str(seconds), "backing" if self.backing else "a_cappella", ",".join(self.styles),
                         *self.lines])
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class Song:
    request: SongRequest
    pcm: bytes = b""
    error: str = ""          # câu đọc cho người dùng khi không hát được
    cached: bool = False
    seconds: float = 0.0     # thời gian tạo bài


def enabled() -> bool:
    return bool(CFG["singing_enabled"]) and bool(api_key())


def ai_rule(tts_enabled: bool) -> str:
    """Ghi chú cho AI về việc hát (gửi kèm mỗi lượt). Tắt / thiếu khóa ElevenLabs / không phát loa -> \"\""""
    if not (tts_enabled and enabled()):
        return ""
    seconds = int(CFG["song_seconds"])
    n_lines = max(4, min(MAX_LYRIC_LINES, round(seconds / 4)))
    return (f"[Ghi chú hệ thống về sáng tác, không đọc ra: CHỈ khi người dùng đồng ý hoặc chủ động nhờ sáng tác bài "
            f"riêng (có tên người, chủ đề riêng) thì tự viết lời, chèn ở ĐẦU câu trả lời [[{TAG_SING}: <tên bài> | "
            f"<phong cách tiếng Anh: thể loại, nhạc cụ, giọng; không ghi tên bài/ca sĩ> | <lời ~{n_lines} dòng, ngăn "
            f"bằng /> | <ghi co_nhac_nen nếu người dùng muốn nhạc nền, không thì bỏ trống>]] rồi nói 1 câu ngắn dẫn "
            f"vào bài (bài dài ~{seconds}s).]")


def request_from_tags(tags: List[ReplyTag]) -> Optional[SongRequest]:
    """[[HAT: tên | phong cách | dòng 1 / dòng 2 ... | co_nhac_nen?]] -> SongRequest; thẻ hỏng / không có lời -> None"""
    tag = next((t for t in tags if t.kind == TAG_SING), None)
    if tag is None or len(tag.args) < 3:
        return None
    title = tag.args[0][:80] or "Bài hát"
    styles = [s.strip() for s in tag.args[1].split(",") if s.strip()][:8] or list(DEFAULT_STYLES)
    rest = list(tag.args[2:])
    flag = rest[-1].lower().replace(" ", "_") if len(rest) > 1 else ""
    backing = "nhac_nen" in flag and "khong" not in flag
    if len(rest) > 1 and (not flag or "nhac_nen" in flag):
        rest = rest[:-1]  # bỏ phần cờ nhạc nền
    lyric = " | ".join(rest)  # lời lỡ có dấu "|" thì ghép lại
    lines = [ln.strip() for ln in re.split(r"\s*(?:/|\n)\s*", lyric) if ln.strip()][:MAX_LYRIC_LINES]
    if not lines:
        return None
    return SongRequest(title, styles, lines, backing)


def _composition_plan(req: SongRequest, seconds: int) -> dict:
    """Có nhạc nền: nhạc dạo 3s + các đoạn lời. Không nhạc nền: chỉ các đoạn lời, cấm nhạc cụ.
    Mỗi đoạn 4 dòng, thời lượng chia theo số dòng."""
    groups = [req.lines[i:i + LINES_PER_CHUNK] for i in range(0, len(req.lines), LINES_PER_CHUNK)]
    chunks = []
    if req.backing:
        chunks.append({"text": "[Intro]", "duration_ms": INTRO_MS, "positive_styles": req.styles + ["instrumental intro"],
                       "negative_styles": ["vocals"]})
        styles, negative = req.styles, []
    else:
        styles = A_CAPPELLA_STYLES + [s for s in req.styles if s.lower() not in A_CAPPELLA_STYLES]
        negative = A_CAPPELLA_NEGATIVE
    vocal_ms = max(3000 * len(groups), seconds * 1000 - (INTRO_MS if req.backing else 0))
    total_lines = len(req.lines)
    for i, g in enumerate(groups):
        ms = max(3000, min(120000, int(vocal_ms * len(g) / total_lines)))
        name = _SECTION_NAMES[i % len(_SECTION_NAMES)]
        chunk = {"text": f"[{name}]\n" + "\n".join(g), "duration_ms": ms, "positive_styles": styles}
        if negative:
            chunk["negative_styles"] = negative
        chunks.append(chunk)
    return {"chunks": chunks}


def _error_message(status: int, body: str) -> str:
    if status == 401 and "music" in body.lower():
        return "Khóa ElevenLabs chưa được cấp quyền tạo nhạc nên mình chưa hát được."
    if status in (401, 402) or "subscription" in body.lower() or "paid" in body.lower():
        return "Tài khoản ElevenLabs hiện chưa dùng được tính năng tạo nhạc nên mình chưa hát được."
    if "bad_composition_plan" in body or "copyright" in body.lower():
        return "Bài này vướng bản quyền nên mình không hát được, bạn chọn bài khác nhé."
    return "Xin lỗi, mình chưa tạo được bài hát lúc này, bạn thử lại sau nhé."


def _normalize(pcm: bytes) -> bytes:
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32)
    pk = float(np.max(np.abs(x))) if len(x) else 0.0
    if pk < 1.0:
        return pcm
    return np.clip(x * (PEAK_TARGET * 32767 / pk), -32768, 32767).astype(np.int16).tobytes()


def _prune_cache() -> None:
    try:
        files = sorted((os.path.join(SONGS_DIR, f) for f in os.listdir(SONGS_DIR) if f.endswith(".pcm")),
                       key=os.path.getmtime)
        for f in files[:-MAX_CACHED_SONGS]:
            os.remove(f)
    except OSError:
        pass


def _compose_blocking(req: SongRequest) -> Song:
    seconds, model = int(CFG["song_seconds"]), str(CFG["music_model"])
    path = os.path.join(SONGS_DIR, req.key(seconds, model) + ".pcm")
    if os.path.exists(path):
        with open(path, "rb") as f:
            pcm = f.read()
        os.utime(path)
        return Song(req, pcm, cached=True)

    key = api_key()
    if not key:
        return Song(req, error="Chưa có khóa ElevenLabs nên mình chưa hát được.")
    t0 = time.perf_counter()
    # Phong cách nhắc tên bài / ca sĩ có thật (VD "happy birthday song") -> API báo bản quyền dù lời là lời mới
    # -> thử lại 1 lần với phong cách trung tính, giữ nguyên lời
    for attempt in (req, SongRequest(req.title, list(DEFAULT_STYLES), req.lines, req.backing)):
        try:
            r = requests.post(f"{API_BASE}/music", params={"output_format": OUTPUT_FORMAT},
                              headers={"xi-api-key": key, "Content-Type": "application/json"},
                              json={"composition_plan": _composition_plan(attempt, seconds), "model_id": model},
                              timeout=COMPOSE_TIMEOUT)
        except Exception as e:
            write_log("SING", f"❌ Lỗi gọi Eleven Music: {type(e).__name__}: {e}")
            return Song(req, error=_error_message(0, ""))
        if r.status_code == 200:
            break
        write_log("SING", f"❌ Eleven Music HTTP {r.status_code} (phong cách: {', '.join(attempt.styles)}): {r.text[:300]}")
        if "bad_composition_plan" not in r.text or attempt is not req:
            return Song(req, error=_error_message(r.status_code, r.text))

    pcm = _normalize(mp3_to_pcm_bytes(r.content))
    song = Song(req, pcm, seconds=time.perf_counter() - t0)
    try:
        os.makedirs(SONGS_DIR, exist_ok=True)
        with open(path + ".tmp", "wb") as f:
            f.write(pcm)
        os.replace(path + ".tmp", path)
        _prune_cache()
    except OSError as e:
        write_log("SING", f"Không lưu được bài hát vào {SONGS_DIR}: {e}")
    return song


async def compose(req: SongRequest) -> Song:
    """Tạo (hoặc lấy lại từ bộ nhớ) bài hát -> Song (pcm 16kHz mono, hoặc error để đọc cho người dùng)"""
    write_log("SING", f"🎵 Tạo bài \"{req.title}\" ({', '.join(req.styles)}, {len(req.lines)} dòng, "
                      f"{int(CFG['song_seconds'])}s, {CFG['music_model']}): {' / '.join(req.lines)}")
    return await asyncio.to_thread(_compose_blocking, req)
