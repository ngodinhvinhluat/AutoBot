"""
Emoji trong câu trả lời -> tiếng cười / thở dài thật khi đọc.

ElevenLabs v3 / v4 / v4 Turbo hiểu "audio tags" chèn thẳng trong văn bản ([laughs], [chuckles], [sighs]...):
giọng đọc cười / thở dài thật thay vì đọc chữ. Các model khác (Flash, Turbo v2.5) và VieNeu / Edge-TTS sẽ đọc
nguyên chữ "laughs" hoặc đọc lạ emoji -> với chúng thì bỏ hẳn emoji.

Chỉ đổi phần ĐỌC; chữ hiện trên Dashboard / OLED vẫn giữ emoji.
"""
import re

from autobot.config.store import CFG

# Model ElevenLabs hiểu audio tags (https://elevenlabs.io/docs/overview/models)
AUDIO_TAG_MODELS = ("eleven_v4_turbo", "eleven_v4", "eleven_v3", "eleven_v3_conversational")

# Emoji -> thẻ. Emoji không có trong bảng thì bỏ đi (không đọc ra).
_TAG_BY_EMOJI = {
    "[laughs]": "😂🤣😆😹",
    "[chuckles]": "😄😁😃😀😸😝😜😛",
    "[giggles]": "🤭",
    "[nervous laugh]": "😅",
    "[sighs]": "😢😔😞😥😓😩😭",
    "[gasps]": "😱😲😮😯",
    "[excited]": "🤩🥳🎉",
    "[whispers]": "🤫",
}
EMOJI_TAGS = {e: tag for tag, chars in _TAG_BY_EMOJI.items() for e in chars}

# ElevenLabs trả HTTP 400 nếu câu chỉ có thẻ ("[chuckles]") -> mệnh đề chỉ có emoji (VD "😄" bị tách sau dấu chấm)
# thì đọc kèm từ tượng thanh. Thẻ chỉ đổi cách đọc ([excited], [whispers]) không tự ra tiếng -> bỏ.
_FILLER = {
    "[laughs]": "haha.", "[chuckles]": "hì hì.", "[giggles]": "hí hí.", "[nervous laugh]": "hề hề.",
    "[sighs]": "haizz.", "[gasps]": "ối!",
}

# Một "cụm" emoji: ký tự hình + biến thể (FE0F), nối ZWJ (200D), màu da, keycap. Không gồm mũi tên
_EMOJI_CHAR = r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u231A-\u23FF]"
_EMOJI_CLUSTER = re.compile(rf"{_EMOJI_CHAR}[\uFE0E\uFE0F\u20E3\U0001F3FB-\U0001F3FF]*"
                            rf"(?:\u200D{_EMOJI_CHAR}[\uFE0E\uFE0F\U0001F3FB-\U0001F3FF]*)*")
_LEFTOVER = re.compile(r"[\uFE0E\uFE0F\u200D\u20E3]")
_TAG = re.compile(r"\[[a-z ]+\]")


def tags_enabled() -> bool:
    """Bộ đọc đang chọn có hiểu audio tags không"""
    return CFG["tts_engine"] == "elevenlabs" and CFG["elevenlabs_model"] in AUDIO_TAG_MODELS


def speech_text(text: str, tags: bool | None = None) -> str:
    """
    Câu đem đi đọc: emoji -> audio tag (model hiểu thẻ) hoặc bỏ đi (model khác).
    Nhiều emoji cùng loại liền nhau ("😂😂😂") chỉ ra 1 thẻ. Câu chỉ có emoji: "[chuckles] hì hì." (model hiểu thẻ)
    hoặc "" (model khác / emoji không ra tiếng) -> không gọi bộ đọc.
    """
    if tags is None:
        tags = tags_enabled()
    out: list[str] = []
    pos = 0
    last_tag = None
    for m in _EMOJI_CLUSTER.finditer(text):
        between = text[pos:m.start()]
        out.append(between)
        if between.strip():
            last_tag = None
        tag = EMOJI_TAGS.get(_LEFTOVER.sub("", m.group())[:1]) if tags else None
        if tag and tag != last_tag:
            out.append(f" {tag} ")
            last_tag = tag
        pos = m.end()
    out.append(text[pos:])
    s = _LEFTOVER.sub("", "".join(out))
    s = re.sub(r"\s+([,.!?;:])", r"\1", re.sub(r"\s{2,}", " ", s)).strip()
    if re.search(r"\w", _TAG.sub("", s)):  # còn chữ thật ngoài thẻ
        return s
    if tags and _TAG.search(s):  # chỉ có thẻ -> thêm từ tượng thanh của thẻ đầu tiên phát ra tiếng
        sound = next((t for t in _TAG.findall(s) if t in _FILLER), None)
        return f"{sound} {_FILLER[sound]}" if sound else ""
    return ""


def ai_rule() -> str:
    """Ghi chú cho AI mỗi lượt: được dùng emoji cảm xúc khi giọng đọc biết cười (model hiểu thẻ)"""
    if not tags_enabled():
        return ""
    return ("[Ghi chú hệ thống, không đọc ra: giọng đọc biết cười và thở dài theo emoji. Khi thật sự vui hoặc buồn cười "
            "được chèn tối đa 1 emoji vào cuối câu đó, đặt TRƯỚC dấu chấm câu (VD \"robot đoán mò dễ sai lắm 😄.\"): "
            "😄 cười nhẹ, 😂 cười lớn, 😅 cười trừ, 🤭 cười khúc khích, 😔 thở dài. Không dùng emoji khác, không lạm dụng, "
            "câu nghiêm túc thì không chèn.]")
