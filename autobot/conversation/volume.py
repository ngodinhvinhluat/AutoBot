"""
Chỉnh âm lượng loa bằng giọng nói - do AI tự hiểu ý người dùng (không bắt lệnh bằng luật cứng).

1. Mỗi lượt gửi kèm câu nói một ghi chú (ai_rule): mức âm lượng hiện tại + cách chèn thẻ [[AM_LUONG: <mức mới>]].
   Người dùng nói kiểu gì cũng được ("to lên", "ồn quá", "nhỏ thôi kẻo em bé thức", "mở cho cả phòng nghe"...).
2. AI chèn thẻ ở ĐẦU câu trả lời rồi tự xác nhận ngắn. Server tách thẻ (ai/reply_tags.py, không đọc ra loa) và gửi
   "VOL:<mức>" xuống thiết bị NGAY khi thẻ xuất hiện -> câu xác nhận phát ra đã ở mức mới.
3. Thiết bị nhân hệ số biên độ vào PCM trước khi đẩy ra I2S, lưu mức vào NVS.
Chỉ áp dụng khi thiết bị đã báo mức âm lượng hiện tại ("VOL:<n>" lúc kết nối = firmware có hỗ trợ).
"""
import re
from typing import Any, Dict, Optional

from autobot.ai.reply_tags import ReplyTag

TAG_VOLUME = "AM_LUONG"
VOLUME_MIN = 10   # không cho giảm về 0 bằng giọng nói: tắt hẳn thì không nghe được câu xác nhận
VOLUME_MAX = 100

_VALUE = re.compile(r"^\s*([+-]?)\s*(\d{1,3})\s*%?\s*$")


def current_volume(device: Optional[Dict[str, Any]]) -> Optional[int]:
    """Mức âm lượng thiết bị đã báo; None = firmware chưa hỗ trợ chỉnh âm lượng"""
    v = (device or {}).get("volume")
    return None if v is None else int(v)


def ai_rule(current: Optional[int]) -> str:
    """Ghi chú cho AI về âm lượng loa (gửi kèm mỗi lượt). Thiết bị không hỗ trợ -> \"\""""
    if current is None:
        return ""
    return (f"[Ghi chú hệ thống về âm lượng, không đọc ra: loa đang ở mức {current}% (chỉnh được từ {VOLUME_MIN} "
            f"đến {VOLUME_MAX}). Nếu người dùng muốn loa to hơn, nhỏ hơn hoặc đặt một mức cụ thể, kể cả nói gián tiếp "
            f"(VD: ồn quá, nghe không rõ, nói nhỏ thôi kẻo em bé thức, mở cho cả phòng nghe), thì chèn ở ĐẦU câu trả "
            f"lời đúng một thẻ [[{TAG_VOLUME}: <mức mới, số nguyên>]] rồi xác nhận thật ngắn mức mới. Tự chọn mức "
            f"hợp lý: chỉnh nhẹ khoảng 10, bình thường khoảng 20, nhiều khoảng 30 so với mức hiện tại; đã ở mức "
            f"tối đa hoặc tối thiểu thì nói rõ, không chèn thẻ. Hỏi mức hiện tại thì chỉ trả lời, không chèn thẻ. "
            f"Không chèn thẻ khi người dùng nói về thiết bị khác (tivi, điện thoại...) hoặc hỏi kiến thức. "
            f"Không đọc, không nhắc tới thẻ.]")


def target_from_tag(tag: ReplyTag, current: int) -> Optional[int]:
    """[[AM_LUONG: 60]] -> 60; chấp nhận cả "+20" / "-10" (so với mức hiện tại). Thẻ hỏng -> None"""
    if tag.kind != TAG_VOLUME or not tag.args:
        return None
    m = _VALUE.match(tag.args[0])
    if not m:
        return None
    n = int(m.group(2))
    target = current + n if m.group(1) == "+" else current - n if m.group(1) == "-" else n
    return max(VOLUME_MIN, min(VOLUME_MAX, target))
