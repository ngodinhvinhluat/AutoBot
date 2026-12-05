"""
Tự ghi nhớ / quên giọng nói khi người dùng muốn — AI (DxAI / Gemini) tự hiểu ý, KHÔNG bắt theo câu cố định.

1. Mỗi lượt, ai_rule() thêm vào ghi chú gửi kèm câu nói: giọng này đã nhớ là ai / chưa nhớ, và quy tắc:
   người đang nói muốn được nhớ giọng (nói kiểu gì cũng được) hoặc người CHƯA quen tự giới thiệu tên
   -> AI trả lời tự nhiên + chèn thẻ [[NHO_GIONG: tên | cách gọi]] ở cuối; muốn quên -> [[QUEN_GIONG]].
   Quên giọng phải qua 2 bước: [[HOI_QUEN_GIONG]] (AI hỏi lại) rồi lượt sau mới [[QUEN_GIONG]] -> 1 câu nói thử
   không xóa mất cả hồ sơ. Người đang trò chuyện (speaker_track) đã xác nhận thì dùng người đó dù câu này điểm thấp.
2. Server tách thẻ khỏi câu trả lời (ai/reply_tags.py, không đọc ra loa) rồi apply_tags() lưu dấu giọng của
   CHÍNH lượt đó. AI chỉ quyết định Ý ĐỊNH; server vẫn kiểm tra giọng (chống mạo danh):
   tên đã có mà giọng không khớp người đó -> không lưu; giọng đang khớp người KHÁC -> không tạo tên mới.
   Ngoại lệ: hồ sơ còn non (< RESTART_MAX_SAMPLES mẫu, tạo chưa quá RESTART_WINDOW) -> đăng ký lại từ đầu,
   vì mẫu đầu có thể bị gán nhầm (gặp thật: AI lấy câu "Huệ ơi" của người khác làm mẫu cho Huệ -> Huệ bị khóa).
   Không lưu được mà AI đã lỡ nói "nhớ rồi" -> đọc thêm 1 câu đính chính.
3. Sau khi nhớ: tự gom thêm FOLLOWUP_SAMPLES câu kế tiếp cùng giọng (collect_followup). 1 mẫu là chưa đủ:
   trên mic ESP32, 2 câu ~2s của CÙNG người chỉ giống nhau 0.24-0.57 (dưới ngưỡng nhận 0.55), còn trung bình
   5+ mẫu thì đạt 0.47-0.80. Khác người (Luật / Quệ) thường <= 0.25 -> ngưỡng gom FOLLOWUP_MIN_SIMILARITY = 0.30.
4. Người quen nhận ra rất chắc -> tự thêm mẫu (reinforce): càng nói càng nhận ra chắc hơn.

Không có AI ngôn ngữ (bộ Nội bộ) -> không tự ghi nhớ bằng lời được, đăng ký trên Dashboard (⚙️ Cài đặt).
"""
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from autobot.ai.reply_tags import ReplyTag
from autobot.audio import voice_db
from autobot.config.store import CFG
from autobot.conversation import speaker_track
from autobot.core.logger import write_log

FOLLOWUP_SAMPLES = 5
FOLLOWUP_SECONDS = 300
FOLLOWUP_MIN_SIMILARITY = 0.30  # so với TRUNG BÌNH các mẫu đã có của người đó (không chỉ câu đăng ký)

# Tự thêm mẫu khi nhận ra chắc. Đo thật (21 lượt / 3 người): ~60% lượt đúng người đạt; tiếng khác cao nhất 0.54
REINFORCE_MIN_SCORE = 0.60
REINFORCE_MIN_MARGIN = 0.20
REINFORCE_MIN_SECONDS = 1.5
REINFORCE_INTERVAL = 60         # mỗi người tối đa 1 mẫu tự thêm / phút -> mẫu đa dạng, không lấp đầy bởi 1 cuộc nói

# Hồ sơ còn non thì cho đăng ký lại (thay mẫu) thay vì từ chối
RESTART_MAX_SAMPLES = 3
RESTART_WINDOW = 1800

MAX_NAME_WORDS = 4
TAG_ENROLL = "NHO_GIONG"
TAG_FORGET = "QUEN_GIONG"
TAG_ASK_FORGET = "HOI_QUEN_GIONG"   # bước 1 của quên giọng: AI hỏi lại cho chắc -> server ghi nhận đang chờ xác nhận
FORGET_CONFIRM_SECONDS = 180        # [[QUEN_GIONG]] chỉ có hiệu lực trong chừng này giây sau [[HOI_QUEN_GIONG]]
_PLACEHOLDERS = {"tên", "tên riêng", "tên người dùng", "cách gọi", "người dùng", "bạn", "không rõ", "chưa rõ"}

_last_reinforce: Dict[str, float] = {}


def enabled() -> bool:
    return bool(CFG["speaker_recognition"] and CFG["speaker_voice_enroll"])


def ai_rule(track: Optional[speaker_track.Track]) -> str:
    """Ghi chú cho AI về ghi nhớ giọng (gửi kèm mỗi lượt), theo người đang trò chuyện. Tắt tính năng -> \"\""""
    if not enabled() or track is None:
        return ""
    if track.status == "known":
        status = (f"giọng đang nói bạn ĐÃ nhớ là {track.name}; nếu người này xưng một tên KHÁC thì đừng chèn thẻ "
                  f"mà hỏi lại cho rõ")
    elif track.status in ("ask", "asked"):
        status = f"giọng đang nói gần giống {track.name}, đang chờ người dùng xác nhận"
    else:
        status = "giọng đang nói bạn CHƯA nhớ"
    return (f"[Ghi chú hệ thống về ghi nhớ giọng, không đọc ra: {status}. Nếu người đang nói muốn bạn nhớ giọng hoặc "
            f"nhận ra họ lần sau (nói kiểu gì cũng được), hoặc giọng chưa nhớ mà họ tự giới thiệu tên của CHÍNH họ: "
            f"trả lời tự nhiên, xác nhận sẽ nhớ, rồi chèn ở CUỐI câu trả lời đúng một thẻ "
            f"[[{TAG_ENROLL}: <tên riêng> | <cách gọi, VD: anh Phan Anh>]]. Chưa biết tên thì hỏi tên, chưa chèn thẻ. "
            f"Họ muốn bạn QUÊN giọng của họ -> CHƯA quên ngay: hỏi lại cho chắc (VD \"Anh chắc muốn em quên giọng "
            f"anh chứ?\") và chèn [[{TAG_ASK_FORGET}]]; chỉ khi lượt sau họ xác nhận mới chèn [[{TAG_FORGET}]] và báo "
            f"đã quên. Không chèn thẻ cho người khác được nhắc tới; "
            f"câu GỌI tên ai đó (VD \"Huệ ơi\", \"anh Luật ơi\", \"Lan à\") là đang gọi người khác, KHÔNG phải tự giới "
            f"thiệu -> không chèn thẻ. Không đọc, không nhắc tới thẻ.]")


def _clean_name(raw: str) -> str:
    """Tên AI đưa ra -> tên hợp lệ ("phan anh" -> "Phan Anh"); không hợp lệ / AI chép nguyên mẫu "<tên riêng>" -> \"\""""
    if "<" in (raw or "") or ">" in (raw or ""):
        return ""
    words = re.sub(r"[\"'“”‘’\[\]()]", " ", raw or "").split()
    if not words or len(words) > MAX_NAME_WORDS or not all(w.isalpha() for w in words) \
            or " ".join(words).casefold() in _PLACEHOLDERS:
        return ""
    return " ".join(w[:1].upper() + w[1:] for w in words)


def _default_call(name: str, gender_label: Optional[str]) -> str:
    return {"male": f"anh {name}", "female": f"chị {name}"}.get(gender_label or "", name)


def _start_followup(session_state: Dict[str, Any], person: Dict[str, Any], vector: np.ndarray) -> None:
    session_state["voice_enroll"] = {"id": person["id"], "name": person["name"], "call": person["call"],
                                     "left": FOLLOWUP_SAMPLES, "until": time.time() + FOLLOWUP_SECONDS}
    speaker_track.set_known(session_state, person)  # từ giờ người đang trò chuyện là người này


def _enroll(name: str, call: str, spk: Any, gender_label: Optional[str],
            session_state: Dict[str, Any]) -> Tuple[bool, str]:
    """(đã lưu?, câu nói lại cho người dùng)"""
    if not name:
        return False, "Bạn cho mình biết tên để mình nhớ giọng nhé."
    m = spk.match
    existing = next((p for p in voice_db.list_people() if p["name"].casefold() == name.casefold()), None)
    if existing and m.person_id != existing["id"] and not m.person_id \
            and existing["samples"] < RESTART_MAX_SAMPLES and time.time() - existing["created"] < RESTART_WINDOW:
        # Hồ sơ mới tạo, ít mẫu, giọng này không khớp ai: còn khá giống -> thêm mẫu (1-2 mẫu thì điểm thấp là bình thường);
        # khác hẳn -> coi mẫu cũ là gán nhầm, đăng ký lại từ đầu
        clean_call = "" if "<" in (call or "") else " ".join((call or "").split())[:voice_db.MAX_NAME_LENGTH]
        sim = voice_db.similarity(existing["id"], spk.vector) or 0.0
        if sim >= FOLLOWUP_MIN_SIMILARITY:
            person = voice_db.add_sample(existing["name"], clean_call, spk.vector, check=False)
            note = f"giọng giống {sim:.2f} -> thêm mẫu"
        else:
            person = voice_db.replace_samples(existing["id"], clean_call or existing["call"], spk.vector)
            note = f"giọng khác hẳn ({sim:.2f}) -> đăng ký lại từ đầu"
        _start_followup(session_state, person, spk.vector)
        write_log("VOICE", f"🗣️ Hồ sơ {person['name']} mới có {existing['samples']} mẫu, {note}")
        c = person["call"]
        return True, f"Được rồi, mình đã nhớ giọng {c}. {c[0].upper() + c[1:]} nói thêm vài câu để mình nhận ra chắc hơn nhé."
    if existing and m.person_id != existing["id"]:
        return False, (f"Giọng này chưa giống {existing['call']} mà mình đã nhớ, nên mình chưa lưu. "
                       f"Nếu đúng là {existing['name']}, nhờ người quản lý thêm mẫu giọng trên Dashboard nhé.")
    if not existing and m.person_id:
        return False, (f"Giọng này rất giống {m.call} mà mình đã nhớ, nên mình chưa lưu tên {name}. "
                       f"Nếu là người khác, nhờ người quản lý đăng ký trên Dashboard nhé.")
    call = "" if "<" in (call or "") else " ".join((call or "").split())[:voice_db.MAX_NAME_LENGTH]
    call = call or (
        existing["call"] if existing else _default_call(name, gender_label))
    try:
        person = voice_db.add_sample(name, call, spk.vector)
    except voice_db.VoiceDbError as e:
        return False, f"Mình chưa lưu được giọng: {e}."
    _start_followup(session_state, person, spk.vector)
    c = person["call"]
    return True, f"Được rồi, mình đã nhớ giọng {c}. {c[0].upper() + c[1:]} nói thêm vài câu để mình nhận ra chắc hơn nhé."


def _ask_forget(spk: Any, session_state: Dict[str, Any]) -> Tuple[bool, str]:
    m = spk.match
    if not m.person_id:
        return False, "Mình không nhận ra giọng này là của ai đã nhớ, nên chưa xóa gì cả."
    session_state["forget_pending"] = {"id": m.person_id, "until": time.time() + FORGET_CONFIRM_SECONDS}
    return True, f"{m.call[0].upper() + m.call[1:]} chắc muốn mình quên giọng chứ? Nói \"đúng\" để mình xóa nhé."


def _forget(spk: Any, session_state: Dict[str, Any]) -> Tuple[bool, str]:
    m = spk.match
    if not m.person_id:
        return False, "Mình không nhận ra giọng này là của ai đã nhớ, nên chưa xóa gì cả."
    pending = session_state.get("forget_pending") or {}
    if pending.get("id") != m.person_id or time.time() > pending.get("until", 0):
        # AI xóa luôn mà chưa hỏi lại -> không xóa, chuyển thành bước hỏi xác nhận
        _ask_forget(spk, session_state)
        return False, f"{m.call} muốn mình quên giọng thật không? Nói \"đúng\" để mình xóa nhé."
    session_state.pop("forget_pending", None)
    voice_db.delete_person(m.person_id)
    session_state.pop("voice_enroll", None)
    speaker_track.forget(session_state)
    return True, f"Mình đã quên giọng của {m.call} rồi."


def apply_tags(tags: List[ReplyTag], spk: Any, gender_label: Optional[str], session_state: Dict[str, Any],
               ai_said: bool) -> Optional[str]:
    """Thực hiện thẻ AI chèn. Trả về câu cần đọc thêm: khi không làm được, hoặc AI chưa nói gì; còn lại None"""
    confirm = next((t for t in tags if t.kind == speaker_track.TAG_CONFIRM), None)
    if confirm is not None:
        speaker_track.confirm(session_state, confirm.args[0] if confirm.args else "")
    tag = next((t for t in tags if t.kind in (TAG_ENROLL, TAG_FORGET, TAG_ASK_FORGET)), None)
    if tag is None:
        return None
    spk = speaker_track.effective_spk(session_state, spk)  # đang trò chuyện với người đã xác nhận -> dùng người đó
    if not enabled():
        ok, msg = False, "Tính năng nhận ra giọng nói đang tắt, bật lại trong phần cài đặt trên Dashboard nhé."
    elif spk is None or spk.vector is None:
        ok, msg = False, "Mình chưa nghe đủ để nhớ giọng, bạn nói lại câu dài hơn một chút nhé."
    elif tag.kind == TAG_ASK_FORGET:
        ok, msg = _ask_forget(spk, session_state)
    elif tag.kind == TAG_FORGET:
        ok, msg = _forget(spk, session_state)
    else:
        raw_name = tag.args[0] if tag.args else ""
        ok, msg = _enroll(_clean_name(raw_name), tag.args[1] if len(tag.args) > 1 else "", spk, gender_label,
                          session_state)
    write_log("VOICE", f"🗣️ AI yêu cầu {tag.kind} {tag.args} | giọng {spk.note() if spk else '?'} -> "
                       f"{'✅' if ok else '❌'} {msg}")
    if ok and ai_said:
        return None
    if not ok and ai_said:
        return "À khoan, " + msg[0].lower() + msg[1:]
    return msg


def collect_followup(vector: Optional[np.ndarray], session_state: Dict[str, Any]) -> Optional[str]:
    """Sau khi ghi nhớ bằng lời: gom thêm mẫu từ các câu kế tiếp CÙNG GIỌNG. Trả về tên nếu vừa thêm 1 mẫu"""
    st = session_state.get("voice_enroll")
    if not st or vector is None:
        return None
    if time.time() > st["until"] or st["left"] <= 0:
        session_state.pop("voice_enroll", None)
        return None
    sim = voice_db.similarity(st["id"], vector)
    if sim is None:
        session_state.pop("voice_enroll", None)  # người đã bị xóa trên Dashboard -> không tự tạo lại
        return None
    if sim < FOLLOWUP_MIN_SIMILARITY:
        return None  # có thể là người khác đang nói
    m = voice_db.match(vector, float(CFG["speaker_match_threshold"]), float(CFG["speaker_margin"]))
    if m.person_id and m.person_id != st["id"]:
        return None  # đang khớp một người quen KHÁC
    try:
        voice_db.add_sample(st["name"], st["call"], vector, check=False)  # đã so với trung bình mẫu ở trên
    except voice_db.VoiceDbError:
        return None
    st["left"] -= 1
    if st["left"] <= 0:
        session_state.pop("voice_enroll", None)
    return st["name"]


def reinforce(spk: Any) -> Optional[str]:
    """Người quen, nhận ra rất chắc, câu đủ dài -> thêm 1 mẫu (giới hạn theo thời gian). Trả về tên nếu đã thêm"""
    if spk is None or spk.vector is None or not CFG["speaker_recognition"]:
        return None
    m = spk.match
    if not m.person_id or m.score < REINFORCE_MIN_SCORE or m.margin < REINFORCE_MIN_MARGIN \
            or spk.seconds < REINFORCE_MIN_SECONDS:
        return None
    now = time.time()
    if now - _last_reinforce.get(m.person_id, 0.0) < REINFORCE_INTERVAL:
        return None
    try:
        voice_db.add_sample(m.name, "", spk.vector)
    except voice_db.VoiceDbError:
        return None
    _last_reinforce[m.person_id] = now
    return m.name
