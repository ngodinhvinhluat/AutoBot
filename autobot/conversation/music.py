"""
Mở bài hát có sẵn theo yêu cầu - AI chỉ chèn tên bài, không viết lời (ít token).

1. Ghi chú mỗi lượt (ai_rule): muốn nghe bài nào -> chèn [[PHAT_NHAC: <tên bài>]] ở ĐẦU câu trả lời + 1 câu dẫn ngắn.
2. Thẻ xuất hiện -> server tìm trong thư viện, chưa có thì tự tải bản thu hợp pháp (music/library.py), song song với
   lúc bot đọc câu dẫn.
3. Hết câu trả lời: không tìm thấy -> bot nói không tìm thấy (+ hỏi có muốn tự sáng tác không, nếu bật hát);
   tìm thấy -> phát bài ra loa.
"""
from typing import List, Optional

from autobot.ai.reply_tags import ReplyTag
from autobot.config.store import CFG
from autobot.music import library

TAG_PLAY = "PHAT_NHAC"


def enabled() -> bool:
    return bool(CFG["music_enabled"])


def ai_rule(tts_enabled: bool) -> str:
    if not (tts_enabled and enabled()):
        return ""
    try:
        have = library.vocal_titles()
    except Exception:
        have = []
    pick = (f"chọn 1 bài hợp ý trong thư viện: {', '.join(have)}" if have else "tự chọn 1 bài nổi tiếng hợp ý")
    return ("[Ghi chú hệ thống về nhạc, không đọc ra: người dùng muốn nghe một bài hát / bản nhạc (kể cả \"hát đi\", "
            f"\"mở nhạc Giáng sinh\") thì chèn ở ĐẦU câu trả lời [[{TAG_PLAY}: <tên gốc phổ biến của bài>]] rồi chỉ nói "
            f"1 câu thật ngắn (VD: \"Để mình mở bài Jingle Bells nhé!\"). Không chỉ định bài thì {pick}. Server tự tìm "
            "bài, không thấy sẽ tự báo. Chỉ hỏi về bài hát thì trả lời bình thường, không chèn thẻ.]")


def query_from_tags(tags: List[ReplyTag]) -> Optional[str]:
    tag = next((t for t in tags if t.kind == TAG_PLAY), None)
    if tag is None or not tag.args or not tag.args[0].strip():
        return None
    return tag.args[0].strip()[:100]


def not_found_reply(query: str, can_compose: bool, reason: str = "") -> str:
    if reason == library.RATE_LIMITED:
        return f"Nguồn nhạc miễn phí đang giới hạn lượt tải nên mình chưa mở được bài {query}, bạn thử lại sau ít phút nhé."
    if reason == library.NO_VOCALS:
        alt = next((t for t in library.vocal_titles() if t.lower() != query.lower()), "")
        return f"Mình chỉ tìm được bản không lời của bài {query}." + (f" Bạn nghe bài {alt} nhé?" if alt else "")
    msg = f"Mình chưa tìm thấy bài {query} trong thư viện và các nguồn nhạc miễn phí."
    if can_compose:
        msg += " Bạn có muốn mình tự sáng tác một bài theo chủ đề này không?"
    return msg
