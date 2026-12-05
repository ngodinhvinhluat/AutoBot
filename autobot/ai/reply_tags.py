"""
Thẻ lệnh AI chèn vào câu trả lời, VD "[[NHO_GIONG: Phan Anh | anh Phan Anh]]", "[[QUEN_GIONG]]".

Thẻ không được đọc ra loa / hiện lên màn hình: ReplyTagFilter tách thẻ khỏi chữ, chạy được cả khi câu trả lời
tới từng mẩu (Gemini stream): từ chỗ gặp "[[" giữ lại chữ cho tới "]]" rồi mới quyết định.
"""
import re
from dataclasses import dataclass
from typing import List

MAX_TAG_CHARS = 1500  # "[[" mà quá dài vẫn chưa thấy "]]" -> không phải thẻ, trả lại chữ như thường (thẻ HAT chứa cả lời bài)
_TAG = re.compile(r"\[\[\s*([A-Za-z_]+)\s*(?::\s*(.*?))?\s*\]\]", re.S)


@dataclass
class ReplyTag:
    kind: str          # tên thẻ viết hoa, VD "NHO_GIONG"
    args: List[str]    # các phần ngăn bởi "|" (đã bỏ khoảng trắng hai đầu)


class ReplyTagFilter:
    def __init__(self) -> None:
        self.tags: List[ReplyTag] = []
        self._pending = ""

    def feed(self, text: str) -> str:
        """Nhận thêm chữ, trả về phần chữ đã chắc chắn KHÔNG thuộc thẻ (có thể rỗng)"""
        s, self._pending = self._pending + text, ""
        out: List[str] = []
        while True:
            i = s.find("[[")
            if i < 0:
                if s.endswith("["):  # có thể là nửa đầu của "[["
                    out.append(s[:-1])
                    self._pending = "["
                else:
                    out.append(s)
                break
            out.append(s[:i])
            j = s.find("]]", i)
            if j < 0:
                if len(s) - i > MAX_TAG_CHARS:
                    out.append(s[i:])
                else:
                    self._pending = s[i:]
                break
            self._parse(s[i:j + 2])
            s = s[j + 2:]
        return "".join(out)

    def flush(self) -> str:
        """Hết câu trả lời: thẻ dở dang (AI bị cắt giữa chừng) thì bỏ, không đọc ra"""
        rest, self._pending = self._pending, ""
        return "" if rest.startswith("[[") else rest

    def _parse(self, raw: str) -> None:
        m = _TAG.fullmatch(raw)
        if m:
            args = [a.strip() for a in (m.group(2) or "").split("|")] if m.group(2) else []
            self.tags.append(ReplyTag(m.group(1).upper(), args))
