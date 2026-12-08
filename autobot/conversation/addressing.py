"""
Chỉ trả lời khi người ta NÓI VỚI BOT (chế độ "Chỉ trả lời khi được gọi"), tránh chen vào chuyện của người khác.

1. Gọi đúng tên bot (danh sách tên trên Dashboard, mặc định "Doxi"; so khớp bỏ dấu / hoa thường / khoảng trắng:
   "Doxi" ~ "đô xi" ~ "Đô Si"; tên dài từ 6 chữ cái cho lệch 1 chữ) -> trả lời, mở "cửa sổ trò chuyện".
2. Không gọi tên nhưng bot vừa nói xong chưa lâu (trong cửa sổ trò chuyện) -> vẫn gửi AI, kèm ghi chú: AI tự hiểu câu
   này có phải đang nói với mình không (trả lời tiếp / người dùng đáp lại câu bot hỏi) hay người trong phòng đang nói
   với nhau -> khi đó AI chỉ trả về thẻ [[IM_LANG]], server không đọc gì, không lưu vào ngữ cảnh, đóng cửa sổ.
3. Không gọi tên, ngoài cửa sổ -> bỏ qua luôn, không gọi AI (không tốn lượt AI / TTS).
Chế độ VAD manual (bấm nút để nói) luôn coi là nói với bot.
"""
import difflib
import time
from dataclasses import dataclass
from typing import Any, Dict, List

from autobot.config.store import CFG
from autobot.music.text import norm

TAG_SILENT = "IM_LANG"
MODE_ALWAYS = "always"
MODE_NAME = "name"
FUZZY_MIN_RATIO = 0.85   # tên >= FUZZY_MIN_CHARS chữ cái: lệch ~1 chữ vẫn nhận (STT viết "autobott", "otobot"...)
FUZZY_MIN_CHARS = 6
_KEY_UNTIL = "addressed_until"


@dataclass
class Decision:
    reply: bool        # có gửi câu này cho AI không
    reason: str        # ghi log / Dashboard
    ai_judge: bool     # True = AI tự quyết có trả lời không (gửi kèm ai_rule)


def _split(key: str) -> List[str]:
    return [n.strip() for n in str(CFG.get(key) or "").replace(";", ",").split(",") if n.strip()]


def names() -> List[str]:
    """Tên chính của bot (tên đầu tiên = tên AI tự xưng)"""
    return _split("bot_names")


def aliases() -> List[str]:
    """Cách gọi gián tiếp (theo lời bot tự giới thiệu: "AI của Indus", "DX", "AIKO"...)"""
    return _split("bot_aliases")


def _name_heard(text: str, name: str) -> bool:
    """Tên (bỏ dấu, bỏ khoảng trắng) khớp một cụm từ liền nhau trong câu; tên dài thì cho lệch nhẹ"""
    target = norm(name).replace(" ", "")
    words = norm(text).split()
    if not target or not words:
        return False
    span_max = len(norm(name).split()) + 1
    for i in range(len(words)):
        joined = ""
        for w in words[i:i + span_max + 1]:
            joined += w
            if joined == target:
                return True
            # Lệch nhẹ: cùng chữ đầu + chữ cuối (tránh "team Industrial đi..." khớp nhầm "AI team Industrial")
            if (len(target) >= FUZZY_MIN_CHARS and abs(len(joined) - len(target)) <= 1
                    and joined[0] == target[0] and joined[-1] == target[-1]
                    and difflib.SequenceMatcher(None, joined, target).ratio() >= FUZZY_MIN_RATIO):
                return True
            if len(joined) > len(target) + 1:
                break
    return False


def heard_name(text: str) -> str:
    """Tên / cách gọi gián tiếp của bot được nhắc trong câu ("" = không nhắc)"""
    return next((n for n in names() + aliases() if _name_heard(text, n)), "")


def window_left(session_state: Dict[str, Any]) -> float:
    """Số giây còn lại của cửa sổ trò chuyện (<= 0: đã đóng)"""
    return float(session_state.get(_KEY_UNTIL, 0)) - time.time()


def decide(text: str, session_state: Dict[str, Any], vad_mode: str) -> Decision:
    if CFG.get("reply_mode", MODE_ALWAYS) != MODE_NAME:
        return Decision(True, "trả lời mọi câu", False)
    if vad_mode != "auto":
        return Decision(True, "bấm nút để nói", False)
    name = heard_name(text)
    if name:
        return Decision(True, f"được gọi tên \"{name}\"", False)
    left = window_left(session_state)
    if left > 0:
        return Decision(True, f"đang trò chuyện (cửa sổ còn {left:.0f}s) -> AI tự xét có nói với bot không", True)
    return Decision(False, "không gọi tên bot, không trong lúc trò chuyện", False)


def mark_replied(session_state: Dict[str, Any]) -> None:
    """Bot vừa trả lời xong -> mở / gia hạn cửa sổ trò chuyện (người dùng đáp tiếp không cần gọi tên)"""
    session_state[_KEY_UNTIL] = time.time() + float(CFG.get("follow_up_seconds", 20))


def close_window(session_state: Dict[str, Any]) -> None:
    session_state[_KEY_UNTIL] = 0


def ai_rule(decision: Decision) -> str:
    """Ghi chú cho AI: tên của bot (tự xưng đúng tên) + khi phải tự xét câu có nói với bot không"""
    own = names()
    other = ", ".join(f"\"{n}\"" for n in own[1:] + aliases())
    name_note = (f"[Ghi chú hệ thống, không đọc ra: tên của bạn là {own[0]}. Người dùng gọi \"{own[0]} ơi\" là đang "
                 f"gọi bạn" + (f"; gọi {other} cũng là gọi bạn" if other else "")
                 + f". Khi tự giới thiệu thì xưng tên {own[0]}.]") if own else ""
    if not decision.ai_judge:
        return name_note
    return name_note + "\n" + _judge_rule()


def _judge_rule() -> str:
    called = " / ".join(f"\"{n}\"" for n in names() + aliases()) or "tên của bạn"
    return (f"[Ghi chú hệ thống, không đọc ra: bạn đặt giữa nơi có nhiều người, chỉ trả lời khi người ta nói với bạn. "
            f"Câu này KHÔNG gọi tên bạn ({called}) nhưng bạn vừa nói chuyện xong. Dựa vào ngữ cảnh mà tự hiểu: nếu "
            f"câu này đang nói tiếp với bạn (đáp lại câu bạn hỏi, hỏi tiếp, nhờ việc, nói về điều bạn vừa nói) thì trả "
            f"lời bình thường. Nếu nhiều khả năng người trong phòng đang nói với nhau, nói điện thoại, hoặc câu không "
            f"liên quan tới cuộc trò chuyện với bạn, thì CHỈ trả về đúng thẻ [[{TAG_SILENT}]], không thêm chữ nào. "
            f"Không đọc, không nhắc tới thẻ.]")


def is_silent(tags) -> bool:
    return any(t.kind == TAG_SILENT for t in tags or ())
