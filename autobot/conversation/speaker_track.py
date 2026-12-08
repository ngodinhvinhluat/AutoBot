"""
Theo dõi NGƯỜI ĐANG TRÒ CHUYỆN qua các lượt nói của 1 thiết bị (nằm trong session_state, mất khi làm mới phiên).

Mỗi lượt chấm riêng lẻ thì kém chắc: câu ~2s qua mic ESP32 của chính người đã đăng ký chỉ đạt 0.45-0.55 (dưới ngưỡng).
Nhưng so câu mới với TRUNG BÌNH 3 câu gần nhất của người đang nói thì tách rõ (đo trên mẫu thật ESP32, 3 người):
  cùng người nói tiếp: trung vị 0.58, 90% >= 0.45 | người khác chen vào: trung vị 0.17, 90% <= 0.32
  -> ngưỡng 0.35 (mới có 1 / 2 câu: 0.20 / 0.30): cùng người bị báo đổi ~1.5%, người khác chen vào bắt được ~94%.

Luồng mỗi lượt (observe):
1. Đổi người? giống TB các câu gần nhất < CHANGE_THRESHOLDS, hoặc nhận ra CHẮC một người quen khác -> bắt đầu lại.
2. Nhận ra chắc X (đạt ngưỡng + cách biệt)          -> "known" X: gọi X ngay.
3. Vẫn người cũ đã xác nhận là X                    -> giữ X (kể cả câu này điểm thấp), tới khi giọng khác chen vào.
4. Gần giống X (X đứng đầu, điểm >= NEAR_MIN_SCORE) -> "ask": AI hỏi lại "phải anh X không?" (mỗi người hỏi 1 lần);
   lượt sau "asked": họ xác nhận -> AI chèn [[DUNG_LA: X]] -> confirm(): thành "known" + thêm các câu vừa nói làm mẫu.
   Họ nói không phải -> AI xin tên -> [[NHO_GIONG: ...]] như thường.
5. Còn lại -> "unknown".

Ngữ cảnh gửi AI: mỗi câu người dùng kèm nhãn người nói (label(), VD "[Luật]", "[chưa rõ ai]") -> nhiều người cùng nói
thì AI thấy ai nói câu nào. Gặp thật 05/12: Luật chen vào hỏi "có biết tôi là ai" (AI đáp "anh Luật"), lượt sau
Tuyết nói tiếp, ngữ cảnh không có nhãn nên AI tưởng mình gọi nhầm Tuyết là anh Luật và xin lỗi.
"""
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Dict, Optional

import numpy as np

from autobot.audio import voice_db
from autobot.core.logger import write_log

CONTEXT_TURNS = 3
# Ngưỡng đổi người theo số câu đã có của người đang nói (đo: cùng người bị báo đổi nhầm ~1.5% ở cả 3 mức;
# người khác chen vào bắt được 74% / 89% / 94%)
CHANGE_THRESHOLDS = {1: 0.20, 2: 0.30, 3: 0.35}
NEAR_MIN_SCORE = 0.35
NEAR_MIN_MARGIN = 0.05
CONFIRM_MIN_SIMILARITY = 0.30   # câu đưa vào mẫu khi người dùng xác nhận: vẫn phải giống hồ sơ tối thiểu chừng này
TAG_CONFIRM = "DUNG_LA"

_KEY = "speaker_track"
UNKNOWN_LABEL = "chưa rõ ai"
_WEEKDAYS = ["thứ Hai", "thứ Ba", "thứ Tư", "thứ Năm", "thứ Sáu", "thứ Bảy", "Chủ nhật"]


@dataclass
class Track:
    status: str            # "known" | "ask" | "asked" | "unknown"
    person_id: Optional[str]
    name: str
    call: str
    changed: bool          # lượt này vừa đổi sang người khác (so với người trước đó đã biết tên)
    prev_call: str         # cách gọi người trước khi đổi
    via: str               # "voice" (nhận ra chắc) / "continue" (tiếp nối mạch trò chuyện) / ""


def _unit(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v) + 1e-9)


def _new_state() -> Dict[str, Any]:
    # vectors: dấu giọng các câu gần nhất của người đang nói; good: câu đó đủ rõ để làm mẫu (speaker.sample_ok)
    # gen: tăng mỗi lần bắt đầu theo dõi người mới (đổi người) -> biết 2 lượt có cùng 1 người nói liền mạch không
    return {"vectors": [], "good": [], "id": None, "name": "", "call": "", "status": "unknown", "asked": [], "via": "",
            "gen": 0}


def _person(name: str) -> Optional[Dict[str, Any]]:
    return next((p for p in voice_db.list_people() if p["name"].casefold() == (name or "").casefold()), None)


def observe(session_state: Dict[str, Any], spk: Any) -> Track:
    """Cập nhật người đang trò chuyện theo lượt vừa nói.
    spk None (câu quá ngắn / model chưa sẵn sàng) hoặc quá ít tiếng người (đứng xa, tiếng ồn) -> giữ nguyên"""
    st = session_state.get(_KEY)
    prev_call = (st or {}).get("call", "") if (st or {}).get("status") == "known" else ""
    unclear = spk is not None and not getattr(spk, "usable", True)
    if unclear and st and st["status"] != "unknown":
        write_log("VOICE", f"🔇 Câu quá ít tiếng người -> không dùng để nhận / đổi người, giữ nguyên {st['name']}")
    if spk is None or getattr(spk, "vector", None) is None or unclear:
        if st is None:
            return Track("unknown", None, "", "", False, "", "")
        if st["status"] == "ask":
            st["status"] = "asked"
        return Track(st["status"], st["id"], st["name"], st["call"], False, "", st["via"])

    v, m = spk.vector, spk.match
    changed, same = False, None
    if st and st["vectors"]:
        n = len(st["vectors"])
        same = float(_unit(np.mean(st["vectors"], axis=0)) @ v)
        other_known = bool(m.person_id and st["status"] == "known" and m.person_id != st["id"])
        # Mới 1-2 câu thì trung bình còn kém chắc: hồ sơ vẫn thấy giống đúng người đang nói -> chưa coi là đổi
        profile_agrees = bool(n < CONTEXT_TURNS and st["name"] and m.name == st["name"] and m.score >= NEAR_MIN_SCORE)
        if (same < CHANGE_THRESHOLDS[min(n, CONTEXT_TURNS)] and not profile_agrees) or other_known:
            changed = True
            write_log("VOICE", f"🔄 Đổi người nói: giống các câu trước {same:.2f}"
                               + (f", nhận ra chắc là {m.name}" if other_known else "")
                               + (f" (trước đó là {st['name']})" if st["name"] else ""))
    if st is None or changed:
        st = _new_state()
        session_state["speaker_gen"] = st["gen"] = session_state.get("speaker_gen", 0) + 1
        session_state[_KEY] = st
    st["vectors"] = (st["vectors"] + [v])[-CONTEXT_TURNS:]
    st["good"] = (st.get("good", []) + [bool(getattr(spk, "sample_ok", True))])[-CONTEXT_TURNS:]

    if m.person_id:
        if st["status"] != "known" or st["id"] != m.person_id:
            st.update(id=m.person_id, name=m.name, call=m.call)
        st.update(status="known", via="voice")
    elif st["status"] == "known":
        st["via"] = "continue"
        p = next((p for p in voice_db.list_people() if p["id"] == st["id"]), None)
        if p is None:  # đã bị xóa (quên giọng / Dashboard)
            st.update(_new_state(), vectors=st["vectors"], good=st.get("good", []), gen=st.get("gen", 0))
        else:
            st["call"] = p["call"]
            write_log("VOICE", f"↪️ Tiếp nối: vẫn là {st['name']} (giống các câu trước "
                               f"{'-' if same is None else f'{same:.2f}'}, "
                               f"điểm hồ sơ {m.score:.2f}{' giống ' + m.name if m.name != st['name'] else ''})")
    elif st["status"] in ("ask", "asked"):
        st["status"] = "asked"  # đã hỏi ở lượt trước: chờ xác nhận, không hỏi lại
    elif m.name and m.score >= NEAR_MIN_SCORE and m.margin >= NEAR_MIN_MARGIN and m.name not in st["asked"]:
        p = _person(m.name)
        if p:
            st.update(id=p["id"], name=p["name"], call=p["call"], status="ask", via="")
            st["asked"].append(p["name"])
            write_log("VOICE", f"❓ Giọng gần giống {p['name']} ({m.score:.2f}) -> AI hỏi lại có phải {p['call']} không")
    known = st["status"] == "known"
    return Track(st["status"], st["id"], st["name"], st["call"], changed and bool(prev_call) and not
                 (known and st["call"] == prev_call), prev_call, st["via"] if known else "")


def generation(session_state: Dict[str, Any]) -> int:
    """Số thứ tự người đang được theo dõi (đổi người -> số mới); 0 = chưa theo dõi ai"""
    return int((session_state.get(_KEY) or {}).get("gen", 0))


def current(session_state: Dict[str, Any]) -> Track:
    """Người đang trò chuyện theo trạng thái hiện tại (VD ngay sau khi vừa ghi nhớ giọng trong lượt này)"""
    st = session_state.get(_KEY) or _new_state()
    known = st["status"] == "known"
    return Track(st["status"], st["id"], st["name"], st["call"], False, "", st["via"] if known else "")


def label(track: Optional[Track], seen_name: str = "") -> str:
    """Nhãn người nói gắn vào câu trong ngữ cảnh AI. Không bật nhận diện -> "" (không gắn nhãn)"""
    if seen_name:
        return seen_name
    if track is None:
        return ""
    return track.name if track.status == "known" else UNKNOWN_LABEL


def label_rule() -> str:
    return (f"[Ghi chú hệ thống, không đọc ra: mỗi câu người dùng có nhãn người nói ở đầu (VD \"[Luật]\", "
            f"\"[{UNKNOWN_LABEL}]\") do hệ thống ghi theo giọng; nhiều người có thể thay nhau nói. Không đọc nhãn ra. "
            f"Mỗi câu trả lời trước là cho đúng người có nhãn ở câu đó, nên không xin lỗi vì đã gọi tên người "
            f"trước. Nếu được hỏi có phân biệt được giọng không / ai vừa nói: trả lời theo các nhãn này.]")


def effective_spk(session_state: Dict[str, Any], spk: Any) -> Any:
    """spk với match thay bằng người đang trò chuyện đã xác nhận (để ghi nhớ / quên giọng dùng đúng người)"""
    st = session_state.get(_KEY)
    if spk is None or not st or st["status"] != "known" or spk.match.person_id:
        return spk
    m = spk.match
    return replace(spk, match=voice_db.Match(st["id"], st["name"], st["call"], m.score, m.margin))


def set_known(session_state: Dict[str, Any], person: Dict[str, Any]) -> None:
    """Vừa ghi nhớ giọng (NHO_GIONG) -> người đang trò chuyện là người này"""
    st = session_state.setdefault(_KEY, _new_state())
    st.update(id=person["id"], name=person["name"], call=person["call"], status="known", via="voice")


def forget(session_state: Dict[str, Any]) -> None:
    st = session_state.get(_KEY)
    if st:
        st.update(_new_state(), vectors=st["vectors"], good=st.get("good", []), gen=st.get("gen", 0))


def confirm(session_state: Dict[str, Any], name: str) -> Optional[str]:
    """[[DUNG_LA: X]]: người dùng xác nhận đúng là X -> "known" + thêm các câu vừa nói làm mẫu. Trả về câu log / None"""
    st = session_state.get(_KEY)
    if not st or st["status"] not in ("ask", "asked") or (name or "").casefold() != st["name"].casefold():
        write_log("VOICE", f"🗣️ AI chèn {TAG_CONFIRM}: {name} nhưng server không đang hỏi người này -> bỏ qua")
        return None
    added = 0
    for v, good in zip(st["vectors"], st.get("good") or [True] * len(st["vectors"])):
        if not good:
            continue  # câu chưa đủ rõ tiếng người -> không làm mẫu
        sim = voice_db.similarity(st["id"], v)
        if sim is not None and sim >= CONFIRM_MIN_SIMILARITY:
            try:
                voice_db.add_sample(st["name"], "", v, check=False)
                added += 1
            except voice_db.VoiceDbError:
                pass
    st.update(status="known", via="voice")
    msg = f"✅ Người dùng xác nhận là {st['name']} -> gọi \"{st['call']}\", thêm {added} mẫu giọng từ các câu vừa nói"
    write_log("VOICE", msg)
    return msg


def ai_hint(track: Track) -> str:
    """Ghi chú xưng hô cho AI theo người đang trò chuyện"""
    tail = ("Tuyệt đối không nói mình \"được báo\", \"có ghi chú\", không nhắc tới nhận diện giọng nói, "
            "không tự nói chuyện nhớ / chưa nhớ giọng nếu người dùng không hỏi.]")
    if track.status == "known":
        back = (f"Lượt trước là {track.prev_call} (người khác) nói, giờ {track.call} nói: trả lời {track.call}, "
                f"nối tiếp chuyện đang dở cho tự nhiên; tên đã gọi ở các lượt trước đều ĐÚNG người lúc đó -> không xin "
                f"lỗi, không đính chính. " if track.changed else "")
        return (f"[Ghi chú hệ thống, không đọc ra: người đang nói là người quen {track.name}. {back}"
                f"Gọi người dùng là \"{track.call}\" và xưng hô cho hợp; thỉnh thoảng gọi tên cho thân mật, "
                f"đừng lặp ở mọi câu. " + tail)
    changed = (f"Người đang nói vừa ĐỔI sang người khác, không còn là {track.prev_call}: đừng gọi theo tên đó nữa. "
               if track.changed else "")
    if track.status == "ask":
        return (f"[Ghi chú hệ thống, không đọc ra: {changed}giọng người đang nói NGHE GIỐNG người quen {track.name} "
                f"nhưng chưa chắc. Trả lời câu họ nói, rồi hỏi lại thật tự nhiên và ngắn, VD: \"Giọng nghe giống "
                f"{track.call}, phải {track.call} không ạ?\". Chưa gọi là {track.call} khi họ chưa xác nhận. " + tail)
    if track.status == "asked":
        return (f"[Ghi chú hệ thống, không đọc ra: {changed}bạn vừa hỏi người đang nói có phải {track.call} không. "
                f"Nếu họ xác nhận ĐÚNG -> gọi họ là \"{track.call}\" và chèn ở CUỐI câu trả lời đúng một thẻ "
                f"[[{TAG_CONFIRM}: {track.name}]]. Nếu họ nói KHÔNG phải -> xin tên của họ. Họ chưa trả lời thì đừng "
                f"hỏi lại, gọi trung tính. Không đọc, không nhắc tới thẻ. " + tail)
    return (f"[Ghi chú hệ thống, không đọc ra: {changed}chưa nhận ra người đang nói. Gọi trung tính (hoặc theo cách họ tự "
            f"xưng), không mặc định là người được gọi tên ở các lượt trước. " + tail)


def time_hint() -> str:
    """Giờ hiện tại (giờ máy chủ = giờ Việt Nam) để AI trả lời được "mấy giờ rồi" """
    now = datetime.now()
    return f"[Ghi chú hệ thống, không đọc ra: bây giờ là {now:%H:%M}, {_WEEKDAYS[now.weekday()]} {now:%d/%m/%Y}.]"
