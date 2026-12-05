"""
Tìm bản thu hợp pháp, miễn phí trên Wikimedia Commons (giấy phép được cộng đồng kiểm duyệt).
Chỉ lấy file public domain / CC0 / CC BY / CC BY-SA. KHÔNG tải từ YouTube, Zing, Spotify...
Internet Archive không dùng: giấy phép do người đăng tự khai (đo thử: bản rip đĩa nhạc có bản quyền vẫn gắn CC0).
Mỗi ứng viên kèm tác giả + giấy phép + trang gốc để Dashboard ghi nguồn (CC BY bắt buộc ghi tác giả).
"""
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import List

import requests

from autobot.core.logger import write_log
from autobot.music.text import match_score, norm

# Giới hạn Wikimedia (2026): User-Agent không có liên hệ = 10 request/phút; có liên hệ thật (URL đầy đủ / email)
# = 200 request/phút -> đặt MUSIC_HTTP_USER_AGENT, VD "AutoBot/1.0 (https://example.org/autobot; you@example.org)".
# Mỗi lần mở bài chỉ 1 lần tìm + 1-3 lần tải nên mức 10/phút đủ cho bot gia đình.
USER_AGENT = os.environ.get("MUSIC_HTTP_USER_AGENT", "").strip() or "AutoBot/1.0 (voice assistant music player)"
HEADERS = {"User-Agent": USER_AGENT}
TIMEOUT = (5, 20)
MIN_FILE_BYTES = 150 * 1024        # nhỏ hơn: thường là hiệu ứng / phát âm 1 từ
MAX_FILE_BYTES = 40 * 1024 * 1024
MIN_MATCH = 0.75                   # tỉ lệ từ của tên bài phải có trong tiêu đề file
REQUEST_GAP_SECONDS = 1.0          # giãn các request liên tiếp tới Wikimedia
MAX_RETRY_AFTER = 15               # 429 bảo chờ lâu hơn thế thì thôi (người dùng đang đợi)

_COMMONS_API = "https://commons.wikimedia.org/w/api.php"
_COMMONS_MIME = ("audio/mpeg", "audio/ogg", "application/ogg", "audio/x-flac", "audio/flac", "audio/wav", "audio/x-wav")
_COMMONS_LICENSE = re.compile(r"^(public domain|pd|cc0|cc[- ]by(-sa)?( \d(\.\d)?)?$)", re.I)
_SKIP_TITLE = re.compile(r"^LL-Q\d+", re.I)  # Lingua Libre: phát âm từng từ
_TAGS = re.compile(r"<[^>]+>")
_lock = threading.Lock()
_last_request = 0.0


def _get(url: str, **kw) -> requests.Response:
    """GET tuần tự (1 request 1 lúc, cách nhau >= 1s); 429 -> chờ theo Retry-After rồi thử lại 1 lần"""
    global _last_request
    with _lock:
        for attempt in range(2):
            wait = REQUEST_GAP_SECONDS - (time.monotonic() - _last_request)
            if wait > 0:
                time.sleep(wait)
            _last_request = time.monotonic()
            r = requests.get(url, headers=HEADERS, **kw)
            if r.status_code != 429:
                return r
            if attempt:
                r.close()
                break
            try:
                retry_after = int(r.headers.get("retry-after") or 5)
            except ValueError:
                retry_after = 5
            r.close()
            if retry_after > MAX_RETRY_AFTER:
                raise RateLimited(str(retry_after))
            write_log("MUSIC", f"Wikimedia báo gửi quá nhanh (429) -> chờ {retry_after}s rồi thử lại")
            time.sleep(retry_after)
    raise RateLimited("")


@dataclass
class Candidate:
    title: str
    url: str          # link tải file
    page: str         # trang gốc (ghi nguồn)
    artist: str
    license: str
    source: str       # "commons"
    score: float
    size: int = 0


def _clean(html: str) -> str:
    return re.sub(r"\s+", " ", _TAGS.sub("", html or "")).strip()[:120]


def search_commons(query: str, limit: int = 15) -> List[Candidate]:
    r = _get(_COMMONS_API, timeout=TIMEOUT, params={
        "action": "query", "format": "json", "generator": "search", "gsrsearch": f"{query} filetype:audio",
        "gsrnamespace": 6, "gsrlimit": limit, "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
        "iiextmetadatafilter": "LicenseShortName|Artist"})
    r.raise_for_status()
    out = []
    for p in (r.json().get("query", {}).get("pages") or {}).values():
        ii = (p.get("imageinfo") or [{}])[0]
        md = ii.get("extmetadata") or {}
        lic = _clean((md.get("LicenseShortName") or {}).get("value", ""))
        size = int(ii.get("size") or 0)
        if ii.get("mime") not in _COMMONS_MIME or not _COMMONS_LICENSE.match(lic):
            continue
        if not MIN_FILE_BYTES <= size <= MAX_FILE_BYTES:
            continue
        title = re.sub(r"^File:|\.[a-z0-9]+$", "", p.get("title", ""), flags=re.I)
        if _SKIP_TITLE.match(title):
            continue
        score = match_score(query, title)
        if score < MIN_MATCH:
            continue
        out.append(Candidate(title, ii["url"].split("?", 1)[0], ii.get("descriptionurl", ""),
                             _clean((md.get("Artist") or {}).get("value", "")), lic, "commons", score, size))
    return out


# Xếp hạng theo tiêu đề: ưu tiên bản có người hát (ca đoàn Không quân Mỹ - public domain), hạ bản đọc sách / synth...
_VOCAL = re.compile(r"singing sergeants|starlifter|roots in blue|choir|chorus|vocal|sung by|sings", re.I)
_DEMOTE = re.compile(r"librivox|sintetizzatore|synth|midi|\bcard\b|gemini|\bbpm\b|calm|instrumental|ringtone", re.I)


def _rank(c: Candidate, query: str) -> tuple:
    bonus = (2 if _VOCAL.search(c.title) else 0) - (2 if _DEMOTE.search(c.title) else 0)
    bonus += 1 if norm(c.title).startswith(norm(query)) else 0
    return -c.score, -bonus, len(c.title)


# Nguồn ưu tiên: ca đoàn Singing Sergeants (Không quân Mỹ) - bài nào cũng có người hát, public domain,
# nhiều bài Giáng sinh / dân ca (Silent Night, Deck the Halls, O Tannenbaum, Shenandoah...)
PREFERRED_SOURCE = "Singing Sergeants"


def find_candidates(query: str) -> List[Candidate]:
    """Có bản Singing Sergeants khớp tên thì chỉ lấy các bản đó; không có thì tìm toàn Commons."""
    try:
        preferred = [c for c in search_commons(f'{query} "{PREFERRED_SOURCE}"')
                     if PREFERRED_SOURCE.lower() in c.title.lower()]
        if preferred:
            return sorted(preferred, key=lambda c: _rank(c, query))
        found = search_commons(query)
    except RateLimited:
        raise
    except Exception as e:
        write_log("MUSIC", f"Lỗi tìm trên Wikimedia Commons: {type(e).__name__}: {e}")
        return []
    return sorted(found, key=lambda c: _rank(c, query))


class RateLimited(Exception):
    """Wikimedia đang giới hạn tốc độ IP / User-Agent này -> đừng thử thêm file khác (càng bị chặn lâu)"""


def download(c: Candidate) -> bytes:
    with _get(c.url, timeout=(5, 60), stream=True) as r:
        r.raise_for_status()
        buf = bytearray()
        for chunk in r.iter_content(256 * 1024):
            buf += chunk
            if len(buf) > MAX_FILE_BYTES:
                raise ValueError("file quá lớn")
    return bytes(buf)
