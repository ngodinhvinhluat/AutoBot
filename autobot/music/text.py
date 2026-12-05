"""So khớp tên bài: bỏ dấu tiếng Việt, chữ thường, bỏ ký tự đặc biệt."""
import re
import unicodedata
from typing import List

_STOP = {"bai", "hat", "nhac", "song", "the", "a", "an", "of", "ban", "mp3", "ogg"}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFD", (s or "").lower().replace("đ", "d"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _stem(w: str) -> str:
    """Số nhiều tiếng Anh -> số ít ("bells" = "bell")"""
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def words(s: str) -> List[str]:
    return [_stem(w) for w in norm(s).split() if w not in _STOP]


def match_score(query: str, title: str) -> float:
    """Tỉ lệ từ (có nghĩa) của query xuất hiện trong title: 1.0 = đủ hết"""
    q = words(query)
    if not q:
        return 0.0
    t = {_stem(w) for w in norm(title).split()}
    return sum(1 for w in q if w in t) / len(q)
