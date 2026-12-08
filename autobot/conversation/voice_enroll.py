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
   Câu dùng để ghi nhớ phải ĐỦ RÕ tiếng người (speaker.sample_ok, audio/speech_check.py), không thì nhờ nói lại gần hơn:
   gặp thật hồ sơ tạo từ câu chỉ có 10% tiếng người -> mẫu toàn tiếng nền, ai nói cũng "giống".
   Câu xưng tên chưa đủ rõ -> KHÔNG đọc thêm "à khoan, nói lại tên" (gặp thật: AI vừa nhờ giới thiệu bản thân thì loa
   lại bắt nói lại tên -> lủng củng), mà ghi nhận ý định: câu RÕ kế tiếp của giọng chưa quen, cùng mạch người nói
   (thường chính là câu tự giới thiệu) được dùng để ghi nhớ (enroll_waiting); hết INTRO_TURNS lượt chưa có -> bỏ.
3. Hồ sơ mới ghi nhớ bằng lời là hồ sơ TẠM: AI nhờ người đó tự giới thiệu sơ qua về bản thân. Trong INTRO_TURNS lượt
   kế tiếp phải có >= 1 câu rõ, cùng giọng với câu đăng ký (>= FOLLOWUP_MIN_SIMILARITY) thì mới giữ hẳn; không có
   (không giới thiệu / nói xa / người khác chen vào) -> bỏ hồ sơ, đảm bảo chất lượng ghi nhớ.
4. Sau đó tự gom thêm tối đa FOLLOWUP_SAMPLES câu kế tiếp: câu phải rõ và giống các câu ĐÃ XÁC MINH của lần ghi nhớ
   này (không so với cả hồ sơ đang lớn dần -> không trôi theo câu lẫn tạp). Có dấu hiệu đổi người -> dừng gom.
   Đo: 2 câu cùng người trung vị 0.47 (p10 0.35), khác người p90 0.36; gặp thật người khác chen vào đạt 0.46 khi so
   với hồ sơ đã lẫn tiếng ồn nhưng chỉ 0.26 khi so với câu đăng ký -> ngưỡng 0.40, so với câu đã xác minh.
5. Người quen nhận ra rất chắc, câu rõ -> tự thêm mẫu (reinforce): càng nói càng nhận ra chắc hơn.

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
FOLLOWUP_MIN_SIMILARITY = 0.40  # so với TRUNG BÌNH các câu đã xác minh của lần ghi nhớ này (câu đăng ký + câu đã gom)
INTRO_TURNS = 3                 # hồ sơ tạm: số lượt chờ câu tự giới thiệu rõ, cùng giọng; hết mà chưa có -> bỏ hồ sơ

# Tự thêm mẫu khi nhận ra chắc. Đo thật (21 lượt / 3 người): ~60% lượt đúng người đạt; tiếng khác cao nhất 0.54
REINFORCE_MIN_SCORE = 0.60
REINFORCE_MIN_MARGIN = 0.20
REINFORCE_MIN_SECONDS = 1.5
REINFORCE_INTERVAL = 60         # mỗi người tối đa 1 mẫu tự thêm / phút -> mẫu đa dạng, không lấp đầy bởi 1 cuộc nói

# Hồ sơ còn non thì cho đăng ký lại (thay mẫu) thay vì từ chối
RESTART_MAX_SAMPLES = 3
RESTART_WINDOW = 1800
RESTART_MIN_SIMILARITY = 0.30   # đăng ký lại hồ sơ non: còn giống chừng này thì thêm mẫu, không thì thay mẫu

MAX_NAME_WORDS = 4
TAG_ENROLL = "NHO_GIONG"
TAG_FORGET = "QUEN_GIONG"
TAG_ASK_FORGET = "HOI_QUEN_GIONG"   # bước 1 của quên giọng: AI hỏi lại cho chắc -> server ghi nhận đang chờ xác nhận
FORGET_CONFIRM_SECONDS = 180        # [[QUEN_GIONG]] chỉ có hiệu lực trong chừng này giây sau [[HOI_QUEN_GIONG]]
_PLACEHOLDERS = {"tên", "tên riêng", "tên người dùng", "cách gọi", "người dùng", "bạn", "không rõ", "chưa rõ"}

_last_reinforce: Dict[str, float] = {}


def enabled() -> bool:
    return bool(CFG["speaker_recognition"] and CFG["speaker_voice_enroll"])


def ai_rule(track: Optional[speaker_track.Track], session_state: Optional[Dict[str, Any]] = None) -> str:
    """Ghi chú cho AI về ghi nhớ giọng (gửi kèm mỗi lượt), theo người đang trò chuyện. Tắt tính năng -> \"\""""
    if not enabled() or track is None:
        return ""
    session_state = session_state if session_state is not None else {}
    enroll = session_state.get("voice_enroll") or {}
    dropped = session_state.pop("voice_enroll_dropped", "")
    wait = session_state.get("enroll_wait")
    if track.status == "known" and enroll.get("pending") and enroll.get("id") == track.person_id:
        status = (f"giọng đang nói bạn vừa ghi nhớ TẠM là {track.name}, đang nghe thêm để nhớ chắc ("
                  + ("họ vừa tự giới thiệu rồi: cứ trò chuyện tiếp tự nhiên, đừng hỏi lại tên hay nhờ giới thiệu nữa"
                     if enroll.get("intro_done") else
                     "họ chưa giới thiệu về bản thân thì có thể nhắc nhẹ 1 lần, đừng nài") + ")")
    elif wait and track.status != "known":
        status = (f"người đang nói đã xưng là {wait['call'] or wait['name']} nhưng câu đó nghe chưa đủ rõ để nhớ giọng; "
                  f"câu rõ kế tiếp của họ (VD lúc tự giới thiệu) sẽ tự được dùng để nhớ -> gọi họ theo tên đó, KHÔNG chèn "
                  f"thẻ ghi nhớ lại, không nói chưa nghe rõ, không bắt nói lại tên")
    elif track.status == "known":
        status = (f"giọng đang nói bạn ĐÃ nhớ là {track.name}; nếu người này xưng một tên KHÁC thì đừng chèn thẻ "
                  f"mà hỏi lại cho rõ")
    elif track.status in ("ask", "asked"):
        status = f"giọng đang nói gần giống {track.name}, đang chờ người dùng xác nhận"
    else:
        status = "giọng đang nói bạn CHƯA nhớ"
    if dropped:
        status += (f". Lần ghi nhớ giọng {dropped} vừa rồi KHÔNG thành (chưa nghe rõ thêm câu nào cùng giọng) nên bạn "
                   f"chưa nhớ giọng đó; chỉ nói ra nếu họ hỏi")
    return (f"[Ghi chú hệ thống về ghi nhớ giọng, không đọc ra: {status}. Nếu người đang nói muốn bạn nhớ giọng hoặc "
            f"nhận ra họ lần sau (nói kiểu gì cũng được), hoặc giọng chưa nhớ mà họ tự giới thiệu tên của CHÍNH họ: "
            f"trả lời tự nhiên, rồi nhờ họ tự giới thiệu sơ qua về bản thân vài câu (VD làm nghề gì, thích gì) để "
            f"bạn nhớ giọng chắc hơn, và chèn ở CUỐI câu trả lời đúng một thẻ "
            f"[[{TAG_ENROLL}: <tên riêng> | <cách gọi, VD: anh Phan Anh>]]. Chưa biết tên thì hỏi tên, chưa chèn thẻ. "
            f"Họ muốn bạn QUÊN giọng của họ -> CHƯA quên ngay: hỏi lại cho chắc (VD \"Anh chắc muốn em quên giọng "
            f"anh chứ?\") và chèn [[{TAG_ASK_FORGET}]]; chỉ khi lượt sau họ xác nhận mới chèn [[{TAG_FORGET}]] và báo "
            f"đã quên. Không chèn thẻ cho người khác được nhắc tới; "
            f"câu GỌI tên ai đó (VD \"Huệ ơi\", \"anh Luật ơi\", \"Lan à\") là đang gọi người khác, KHÔNG phải tự giới "
            f"thiệu -> không chèn thẻ. Không đọc, không nhắc tới thẻ.]")


def memory_rule() -> str:
    """Gặp thật 05/12: AI tự gọi công cụ bộ nhớ dài hạn của agent DxAI để "lưu sở thích", kênh tắt bộ nhớ đó -> AI xin
    lỗi "lỡ hứa nhớ mà chưa lưu được" rồi đọc cả hướng dẫn cấu hình cho quản trị viên ra loa"""
    return ("[Ghi chú hệ thống, không đọc ra: thứ duy nhất thiết bị này nhớ LÂU DÀI là giọng nói (hệ thống tự lo theo quy "
            "tắc ghi nhớ giọng); chuyện trong buổi trò chuyện này bạn vẫn nhớ theo ngữ cảnh. Không gọi công cụ lưu bộ "
            "nhớ / ghi nhớ thông tin người dùng, không hứa lưu sở thích lâu dài, không nói về cài đặt, quản trị viên "
            "hay định danh.]")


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


def _start_followup(session_state: Dict[str, Any], person: Dict[str, Any], vector: np.ndarray, pending: bool) -> None:
    session_state["voice_enroll"] = {"id": person["id"], "name": person["name"], "call": person["call"],
                                     "anchor": [vector], "left": FOLLOWUP_SAMPLES, "pending": pending,
                                     "intro_left": INTRO_TURNS, "until": time.time() + FOLLOWUP_SECONDS}
    speaker_track.set_known(session_state, person)  # từ giờ người đang trò chuyện là người này


def _saved_msg(call: str, pending: bool) -> str:
    c = call[0].upper() + call[1:]
    if pending:
        return f"Được rồi, mình ghi nhớ giọng {call} nhé. {c} giới thiệu sơ qua về bản thân vài câu để mình nhớ giọng chắc hơn nha."
    return f"Được rồi, mình đã nhớ giọng {call}. {c} nói thêm vài câu để mình nhận ra chắc hơn nhé."


def _enroll(name: str, call: str, spk: Any, gender_label: Optional[str],
            session_state: Dict[str, Any]) -> Tuple[bool, str]:
    """(đã lưu?, câu nói lại cho người dùng)"""
    if not name:
        return False, "Bạn cho mình biết tên để mình nhớ giọng nhé."
    st = session_state.get("voice_enroll") or {}
    if any(a is spk.vector for a in st.get("anchor", [])):
        return True, ""  # câu này đã dùng để ghi nhớ ngay đầu lượt (enroll_waiting) -> AI chèn thẻ lại thì bỏ qua
    if not getattr(spk, "sample_ok", True):
        # Câu xưng tên chưa đủ rõ (đứng xa / ồn): không bắt nói lại tên (AI thường đã nhờ họ giới thiệu bản thân),
        # chờ câu rõ kế tiếp của giọng chưa quen -> enroll_waiting() dùng câu đó để ghi nhớ
        wait = session_state.get("enroll_wait")
        if not wait or wait["name"].casefold() != name.casefold():
            session_state["enroll_wait"] = {
                "name": name, "call": call, "gender": gender_label, "left": INTRO_TURNS,
                "until": time.time() + FOLLOWUP_SECONDS,
                # câu xưng tên đã vào mạch theo dõi người nói -> câu dùng để nhớ phải cùng mạch (không đổi người)
                "gen": speaker_track.generation(session_state) if getattr(spk, "usable", True) else None}
        return False, ""
    m = spk.match
    existing = next((p for p in voice_db.list_people() if p["name"].casefold() == name.casefold()), None)
    if existing and m.person_id != existing["id"] and not m.person_id \
            and existing["samples"] < RESTART_MAX_SAMPLES and time.time() - existing["created"] < RESTART_WINDOW:
        # Hồ sơ mới tạo, ít mẫu, giọng này không khớp ai: còn khá giống -> thêm mẫu (1-2 mẫu thì điểm thấp là bình thường);
        # khác hẳn -> coi mẫu cũ là gán nhầm, đăng ký lại từ đầu
        clean_call = "" if "<" in (call or "") else " ".join((call or "").split())[:voice_db.MAX_NAME_LENGTH]
        sim = voice_db.similarity(existing["id"], spk.vector) or 0.0
        if sim >= RESTART_MIN_SIMILARITY:
            person = voice_db.add_sample(existing["name"], clean_call, spk.vector, check=False)
            note = f"giọng giống {sim:.2f} -> thêm mẫu"
        else:
            person = voice_db.replace_samples(existing["id"], clean_call or existing["call"], spk.vector)
            note = f"giọng khác hẳn ({sim:.2f}) -> đăng ký lại từ đầu"
        _start_followup(session_state, person, spk.vector, existing["pending"])
        write_log("VOICE", f"🗣️ Hồ sơ {person['name']} mới có {existing['samples']} mẫu, {note}")
        return True, _saved_msg(person["call"], existing["pending"])
    if existing and m.person_id != existing["id"]:
        return False, (f"Giọng này chưa giống {existing['call']} mà mình đã nhớ, nên mình chưa lưu. "
                       f"Nếu đúng là {existing['name']}, nhờ người quản lý thêm mẫu giọng trên Dashboard nhé.")
    if not existing and m.person_id:
        return False, (f"Giọng này rất giống {m.call} mà mình đã nhớ, nên mình chưa lưu tên {name}. "
                       f"Nếu là người khác, nhờ người quản lý đăng ký trên Dashboard nhé.")
    call = "" if "<" in (call or "") else " ".join((call or "").split())[:voice_db.MAX_NAME_LENGTH]
    call = call or (
        existing["call"] if existing else _default_call(name, gender_label))
    pending = existing is None or existing["pending"]  # người mới -> hồ sơ tạm, chờ câu tự giới thiệu
    try:
        person = voice_db.add_sample(name, call, spk.vector, pending=pending)
    except voice_db.VoiceDbError as e:
        return False, f"Mình chưa lưu được giọng: {e}."
    _start_followup(session_state, person, spk.vector, pending)
    return True, _saved_msg(person["call"], pending)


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
    if not msg:
        write_log("VOICE", f"🗣️ AI yêu cầu {tag.kind} {tag.args} | giọng {spk.note() if spk else '?'} -> "
                           + ("đã ghi nhớ từ câu này ngay đầu lượt, bỏ qua" if ok else
                              f"⏳ câu chưa đủ rõ ({spk.clarity() if hasattr(spk, 'clarity') else '?'}) -> chưa lưu, "
                              f"chờ câu rõ kế tiếp (tối đa {INTRO_TURNS} lượt) để ghi nhớ, không bắt nói lại tên"))
        return None if ai_said or ok else "Bạn giới thiệu sơ qua về bản thân vài câu giúp mình nhé."
    write_log("VOICE", f"🗣️ AI yêu cầu {tag.kind} {tag.args} | giọng {spk.note() if spk else '?'} -> "
                       f"{'✅' if ok else '❌'} {msg}")
    if ok and ai_said:
        return None
    if not ok and ai_said:
        return "À khoan, " + msg[0].lower() + msg[1:]
    return msg


def _end_followup(session_state: Dict[str, Any], st: Dict[str, Any], why: str) -> None:
    """Hết gom mẫu. Hồ sơ còn tạm (chưa có câu rõ cùng giọng ngoài câu đăng ký) -> bỏ hồ sơ"""
    session_state.pop("voice_enroll", None)
    if not st.get("pending"):
        return
    voice_db.delete_person(st["id"])
    speaker_track.forget(session_state)
    session_state["voice_enroll_dropped"] = st["call"]
    write_log("VOICE", f"🗑️ Bỏ ghi nhớ giọng {st['name']}: {why}, chưa có thêm câu rõ cùng giọng ngoài câu đăng ký "
                       f"-> không giữ hồ sơ 1 mẫu (đảm bảo chất lượng)")


def enroll_waiting(spk: Any, track: Optional[speaker_track.Track],
                   session_state: Dict[str, Any]) -> Optional[speaker_track.Track]:
    """Đầu lượt: đang chờ ghi nhớ (câu xưng tên trước đó chưa đủ rõ) mà câu này RÕ, giọng chưa quen, cùng mạch người
    nói -> ghi nhớ (hồ sơ tạm) từ câu này. Trả về người đang trò chuyện mới nếu vừa ghi nhớ"""
    w = session_state.get("enroll_wait")
    if not w:
        return None
    if not enabled() or time.time() > w["until"]:
        session_state.pop("enroll_wait", None)
        return None
    if spk is None or spk.vector is None:
        return None  # câu quá ngắn: không tính lượt
    m = spk.match
    same_flow = w["gen"] is None or speaker_track.generation(session_state) == w["gen"]
    unknown_voice = not m.person_id and (track is None or track.status != "known")
    if getattr(spk, "sample_ok", True) and unknown_voice and same_flow:
        session_state.pop("enroll_wait", None)
        ok, msg = _enroll(w["name"], w["call"], spk, w["gender"], session_state)
        write_log("VOICE", f"🗣️ Ghi nhớ giọng {w['name']} từ câu rõ này ({spk.clarity()}), câu xưng tên trước đó chưa "
                           f"đủ rõ -> {'✅' if ok else '❌'} {msg}")
        if not ok:
            return None
        session_state["voice_enroll"]["intro_done"] = True
        return speaker_track.current(session_state)
    why = ("câu chưa đủ rõ tiếng người" if not getattr(spk, "sample_ok", True)
           else f"giọng của {m.name or track.name}" if not unknown_voice else "đã đổi sang người khác")
    w["left"] -= 1
    write_log("VOICE", f"⏳ Chờ ghi nhớ giọng {w['name']}: chưa dùng câu này ({why}), còn {w['left']} lượt")
    if w["left"] <= 0:
        session_state.pop("enroll_wait", None)
        session_state["voice_enroll_dropped"] = w["call"] or w["name"]
        write_log("VOICE", f"🗑️ Bỏ ghi nhớ giọng {w['name']}: {INTRO_TURNS} lượt chưa có câu rõ cùng giọng")
    return None


def collect_followup(spk: Any, track: Optional[speaker_track.Track], session_state: Dict[str, Any]) -> Optional[str]:
    """Sau khi ghi nhớ bằng lời: giữ hẳn hồ sơ tạm + gom thêm mẫu từ các câu kế tiếp RÕ, CÙNG GIỌNG.
    Trả về tên nếu vừa thêm 1 mẫu"""
    for name in voice_db.prune_pending(FOLLOWUP_SECONDS + 120):
        write_log("VOICE", f"🗑️ Bỏ hồ sơ giọng tạm {name}: quá hạn mà chưa có thêm câu rõ cùng giọng")
    st = session_state.get("voice_enroll")
    if not st:
        return None
    if not any(p["id"] == st["id"] for p in voice_db.list_people()):
        session_state.pop("voice_enroll", None)  # người đã bị xóa trên Dashboard -> không tự tạo lại
        return None
    if time.time() > st["until"]:
        _end_followup(session_state, st, "hết thời gian chờ")
        return None
    if spk is None or spk.vector is None:
        return None  # câu quá ngắn: không tính lượt
    if any(a is spk.vector for a in st["anchor"]):
        return None  # chính câu vừa dùng để ghi nhớ ở đầu lượt này
    if track is not None and not (track.status == "known" and track.person_id == st["id"]):
        _end_followup(session_state, st, "có giọng khác chen vào")
        return None
    sim = float(voice_db._unit(np.mean(st["anchor"], 0)) @ voice_db._unit(spk.vector))
    m = spk.match
    if not getattr(spk, "sample_ok", True) or sim < FOLLOWUP_MIN_SIMILARITY or (m.person_id and m.person_id != st["id"]):
        why = ("câu chưa đủ rõ tiếng người" if not getattr(spk, "sample_ok", True)
               else f"đang khớp {m.name}" if m.person_id and m.person_id != st["id"]
               else f"giống các câu đã xác minh {sim:.2f} < {FOLLOWUP_MIN_SIMILARITY:.2f}")
        write_log("VOICE", f"🗣️ Không gom câu này làm mẫu cho {st['name']}: {why}")
        if st["pending"]:
            st["intro_left"] -= 1
            if st["intro_left"] <= 0:
                _end_followup(session_state, st, f"{INTRO_TURNS} lượt sau khi ghi nhớ")
        return None
    try:
        voice_db.add_sample(st["name"], st["call"], spk.vector, check=False)  # đã so với các câu đã xác minh ở trên
    except voice_db.VoiceDbError:
        return None
    st["anchor"].append(spk.vector)
    st["left"] -= 1
    if st["pending"]:
        st["pending"] = False
        voice_db.confirm_person(st["id"])
        write_log("VOICE", f"✅ Giữ hẳn hồ sơ giọng {st['name']}: có thêm câu rõ cùng giọng (giống câu đăng ký {sim:.2f})")
    if st["left"] <= 0:
        session_state.pop("voice_enroll", None)
    return st["name"]


def reinforce(spk: Any) -> Optional[str]:
    """Người quen, nhận ra rất chắc, câu đủ dài -> thêm 1 mẫu (giới hạn theo thời gian). Trả về tên nếu đã thêm"""
    if spk is None or spk.vector is None or not CFG["speaker_recognition"]:
        return None
    m = spk.match
    if not m.person_id or m.score < REINFORCE_MIN_SCORE or m.margin < REINFORCE_MIN_MARGIN \
            or spk.seconds < REINFORCE_MIN_SECONDS or not getattr(spk, "sample_ok", True):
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
