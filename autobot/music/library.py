"""
Thư viện nhạc của bot: DATA_DIR/music/index.json + <id>.pcm (PCM 16kHz mono đã chuẩn hóa).

Nguồn bài: tải tay trên Dashboard (MP3 của bạn) hoặc server tự tìm & tải từ Wikimedia Commons (music/sources.py).
Tìm bài: khớp tên trong thư viện trước (kể cả tên người dùng từng gọi) -> chưa có thì tìm trên mạng -> lưu lại.
"""
import hashlib
import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Tuple

from autobot.config.store import CFG
from autobot.core.logger import write_log
from autobot.core.paths import DATA_DIR
from autobot.music import audio, sources, vocals
from autobot.music.text import match_score, norm

MUSIC_DIR = os.path.join(DATA_DIR, "music")
INDEX_FILE = os.path.join(MUSIC_DIR, "index.json")
MAX_STORE_SECONDS = 600      # lưu tối đa 10 phút / bài (phát thì cắt theo cài đặt)
MIN_TRACK_SECONDS = 15       # bản quá ngắn (đoạn intro, hiệu ứng) thì bỏ
LOCAL_MATCH = 0.75
MAX_DOWNLOAD_TRIES = 3
RATE_LIMITED = "rate_limited"  # lý do: Wikimedia đang giới hạn tốc độ -> báo "thử lại sau ít phút"
NO_VOCALS = "no_vocals"        # lý do: chỉ tìm được bản không lời
SHORT_TITLE = re.compile(r"\s*(\(|\s-\s).*$")  # "Silent Night - Singing Sergeants - ..." -> "Silent Night"

_lock = threading.Lock()


@dataclass
class Track:
    id: str
    title: str
    artist: str = ""
    license: str = ""
    source: str = ""        # upload / commons
    page: str = ""          # trang gốc
    seconds: float = 0.0
    added: float = 0.0
    aliases: List[str] = field(default_factory=list)  # tên người dùng từng gọi dẫn tới bài này
    has_vocals: Optional[bool] = None  # có lời hát (Scribe nghe thử); None = chưa kiểm tra
    vocal_start: float = 0.0           # phát từ giây này (ngay trước câu hát đầu)

    def credit(self) -> str:
        return " · ".join(x for x in (self.artist, self.license) if x)


def _load() -> Dict[str, Track]:
    try:
        with open(INDEX_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        return {k: Track(**v) for k, v in raw.items()}
    except FileNotFoundError:
        return {}
    except Exception as e:
        write_log("MUSIC", f"Lỗi đọc {INDEX_FILE}: {e}")
        return {}


def _save(tracks: Dict[str, Track]) -> None:
    os.makedirs(MUSIC_DIR, exist_ok=True)
    tmp = INDEX_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({k: asdict(v) for k, v in tracks.items()}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, INDEX_FILE)


def _pcm_path(track_id: str) -> str:
    return os.path.join(MUSIC_DIR, f"{track_id}.pcm")


def list_tracks() -> List[Track]:
    with _lock:
        return sorted(_load().values(), key=lambda t: -t.added)


def vocal_titles(limit: int = 12) -> List[str]:
    """Tên ngắn các bài có lời trong thư viện (gợi ý cho AI khi người dùng không chỉ định bài)"""
    out: List[str] = []
    for t in list_tracks():
        if t.has_vocals or (t.source == "upload" and t.has_vocals is not False):
            name = SHORT_TITLE.sub("", t.title).strip() or t.title
            if name not in out:
                out.append(name)
    return out[:limit]


def load_pcm(track: Track) -> bytes:
    """Đoạn phát: bắt đầu ngay trước câu hát đầu, dài tối đa music_max_seconds"""
    with open(_pcm_path(track.id), "rb") as f:
        pcm = f.read()
    if track.has_vocals is None:  # bài lưu từ bản cũ / Scribe lỗi lúc thêm -> kiểm tra 1 lần rồi nhớ
        info = vocals.detect(pcm)
        if info is not None:
            _update(track.id, has_vocals=info.has_vocals, vocal_start=info.start)
            track.has_vocals, track.vocal_start = info.has_vocals, info.start
    return audio.trim(pcm, float(CFG["music_max_seconds"]), track.vocal_start)


def _update(track_id: str, **fields) -> None:
    with _lock:
        tracks = _load()
        t = tracks.get(track_id)
        if t is not None:
            for k, v in fields.items():
                setattr(t, k, v)
            _save(tracks)


def find_local(query: str) -> Optional[Track]:
    best, best_score = None, 0.0
    with _lock:
        tracks = _load()
    for t in tracks.values():
        if t.has_vocals is False and t.source != "upload":  # bản không lời tự tải về: không dùng (bài tải lên thì vẫn phát)
            continue
        score = max([match_score(query, t.title)] + [match_score(query, a) for a in t.aliases])
        if norm(query) in [norm(a) for a in t.aliases]:
            score = 1.01  # đúng tên từng gọi
        score += 0.001 if t.has_vocals else 0.0  # cùng khớp tên: ưu tiên bản có lời
        if score > best_score:
            best, best_score = t, score
    return best if best_score >= LOCAL_MATCH and os.path.exists(_pcm_path(best.id)) else None


def _store(pcm: bytes, **meta) -> Track:
    pcm = audio.normalize(audio.trim(pcm, MAX_STORE_SECONDS))
    track_id = hashlib.sha1(pcm[:320000]).hexdigest()[:12]
    track = Track(id=track_id, seconds=round(audio.seconds_of(pcm), 1), added=time.time(), **meta)
    with _lock:
        os.makedirs(MUSIC_DIR, exist_ok=True)
        with open(_pcm_path(track_id) + ".tmp", "wb") as f:
            f.write(pcm)
        os.replace(_pcm_path(track_id) + ".tmp", _pcm_path(track_id))
        tracks = _load()
        old = tracks.get(track_id)
        if old is not None:  # bài đã có: giữ thông tin cũ, gộp tên gọi
            track.aliases = sorted(set(old.aliases) | set(track.aliases))
        tracks[track_id] = track
        _save(tracks)
    return track


def add_alias(track: Track, query: str) -> None:
    if not query or norm(query) in [norm(a) for a in track.aliases] or norm(query) == norm(track.title):
        return
    with _lock:
        tracks = _load()
        t = tracks.get(track.id)
        if t is not None:
            t.aliases = (t.aliases + [query.strip()[:80]])[-10:]
            _save(tracks)


def add_upload(data: bytes, title: str, artist: str = "") -> Track:
    """File người dùng tải lên Dashboard -> lưu vào thư viện. Lỗi định dạng / quá ngắn -> ValueError"""
    pcm = audio.decode_to_pcm(data)
    if audio.seconds_of(pcm) < 1:
        raise ValueError("file âm thanh rỗng hoặc quá ngắn")
    info = vocals.detect(pcm)
    track = _store(pcm, title=title.strip()[:120] or "Bài hát", artist=artist.strip()[:120], source="upload",
                   **_vocal_fields(info))
    write_log("MUSIC", f"🎵 Đã thêm bài tải lên \"{track.title}\" ({track.seconds:.0f}s, {_vocal_note(info)})")
    return track


def delete(track_id: str) -> bool:
    with _lock:
        tracks = _load()
        if tracks.pop(track_id, None) is None:
            return False
        _save(tracks)
        try:
            os.remove(_pcm_path(track_id))
        except OSError:
            pass
    return True


def get(track_id: str) -> Optional[Track]:
    with _lock:
        return _load().get(track_id)


def fetch_online(query: str) -> Tuple[Optional[Track], str]:
    """Tìm & tải bản thu hợp pháp trên mạng -> (Track, "") hoặc (None, lý do)"""
    t0 = time.perf_counter()
    try:
        candidates = sources.find_candidates(query)
    except sources.RateLimited:
        write_log("MUSIC", "Wikimedia đang giới hạn tốc độ (429) -> chưa tìm được")
        return None, RATE_LIMITED
    if not candidates:
        return None, "không có bản thu miễn phí nào khớp tên"
    tried, instrumental_only = 0, False
    for c in candidates:  # đã xếp: Singing Sergeants (luôn có lời) trước, rồi bản khớp tên nhất
        if tried >= MAX_DOWNLOAD_TRIES:
            break
        tried += 1
        try:
            pcm = audio.decode_to_pcm(sources.download(c))
        except sources.RateLimited:
            write_log("MUSIC", f"Wikimedia đang giới hạn tốc độ (429) khi tải \"{c.title}\" -> dừng, không thử bản khác")
            return None, RATE_LIMITED
        except Exception as e:
            write_log("MUSIC", f"Bỏ \"{c.title}\" ({c.source}): {e}")
            continue
        if audio.seconds_of(pcm) < MIN_TRACK_SECONDS:
            write_log("MUSIC", f"Bỏ \"{c.title}\" ({c.source}): chỉ dài {audio.seconds_of(pcm):.0f}s")
            continue
        info = vocals.detect(pcm)  # có lời không + lời bắt đầu ở đâu (phát đoạn ngắn từ chỗ đó)
        if info is not None and not info.has_vocals:
            write_log("MUSIC", f"Bỏ \"{c.title}\": không có lời ({_vocal_note(info)})")
            instrumental_only = True
            continue
        return _store_candidate(query, c, pcm, info, t0), ""
    if instrumental_only:
        return None, NO_VOCALS
    return None, "các bản tìm được không tải hoặc không đọc được"


def _vocal_fields(info: Optional[vocals.VocalInfo]) -> dict:
    return {} if info is None else {"has_vocals": info.has_vocals, "vocal_start": info.start}


def _vocal_note(info: Optional[vocals.VocalInfo]) -> str:
    if info is None:
        return "chưa kiểm tra được lời"
    if not info.has_vocals:
        return f"không lời, Scribe nghe được {info.words} từ"
    return f"có lời từ giây {info.start:.0f}: \"{info.text[:60]}\""


def _store_candidate(query: str, c: "sources.Candidate", pcm: bytes, info: Optional[vocals.VocalInfo],
                     t0: float) -> Track:
    track = _store(pcm, title=c.title, artist=c.artist, license=c.license, source=c.source, page=c.page,
                   aliases=[query.strip()[:80]], **_vocal_fields(info))
    write_log("MUSIC", f"🎵 Tải \"{track.title}\" từ {c.source} ({track.credit()}, {track.seconds:.0f}s, "
                       f"{_vocal_note(info)}) trong {time.perf_counter() - t0:.1f}s")
    return track


def find_or_fetch(query: str) -> Tuple[Optional[Track], str]:
    """Tên bài AI đưa -> bài trong thư viện, chưa có thì tự tải (nếu bật). (None, lý do) nếu không có."""
    track = find_local(query)
    if track is not None:
        add_alias(track, query)
        return track, ""
    if not CFG["music_online"]:
        return None, "thư viện chưa có bài này"
    return fetch_online(query)
