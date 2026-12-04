"""API giọng nói cho Dashboard: người đã đăng ký, các lượt nói gần đây (để gán làm mẫu), đăng ký / đổi cách gọi / xóa."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from autobot.audio import speaker, voice_db
from autobot.config.store import CFG
from autobot.core.logger import write_log

router = APIRouter(prefix="/api/voices")

MAX_TURNS_PER_ENROLL = 30


def _err(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "message": message}, status_code=status)


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


@router.get("")
async def list_voices():
    return JSONResponse({
        "people": voice_db.list_people(),
        "turns": speaker.recent_turns(),
        "model_ready": speaker.is_ready(),
        "enabled": bool(CFG["speaker_recognition"]),
    })


@router.post("/enroll")
async def enroll(request: Request):
    """
    {name, call, turn_ids: [..]} -> mỗi lượt nói gần đây (dấu giọng còn trong RAM) thành 1 mẫu của người này.
    Tên đã có -> thêm mẫu cho người đó (nhiều câu khác nhau -> nhận ra chắc hơn).
    """
    body = await _body(request)
    raw_ids = body.get("turn_ids")
    if isinstance(raw_ids, str):
        raw_ids = [raw_ids]
    if not isinstance(raw_ids, list):
        raw_ids = []
    turn_ids = list(dict.fromkeys(str(t) for t in raw_ids if t))  # bỏ trùng, giữ thứ tự
    if not turn_ids:
        return _err("Chưa chọn lượt nói nào")
    if len(turn_ids) > MAX_TURNS_PER_ENROLL:
        return _err(f"Mỗi lần gán tối đa {MAX_TURNS_PER_ENROLL} lượt nói")

    vectors = []
    for tid in turn_ids:
        v = speaker.turn_vector(tid)
        if v is None:
            return _err("Lượt nói này không còn dấu giọng — server đã khởi động lại hoặc lượt quá cũ, hãy nói lại vài câu", 404)
        vectors.append(v)

    # Lượt lạc giọng so với các lượt còn lại / mẫu đã có (VD tick nhầm câu của người khác) -> bỏ qua, không làm hỏng hồ sơ
    keep, skipped = voice_db.split_consistent(body.get("name"), vectors)
    texts = {t["turn_id"]: t["text"] for t in speaker.recent_turns()}
    skip_note = ""
    if skipped:
        listed = "; ".join(f"\"{texts.get(turn_ids[i], '?')}\" ({s:.2f})" for i, s in skipped)
        skip_note = f" ⚠️ Bỏ qua {len(skipped)} lượt vì giọng không giống các lượt còn lại: {listed}."
        write_log("VOICE", f"Gán giọng cho {body.get('name')}: bỏ qua lượt lạc giọng {listed}")
    if not keep:
        return _err("Các lượt đã chọn không giống nhau — có thể là của nhiều người khác nhau." + skip_note)
    vectors = [vectors[i] for i in keep]

    threshold = float(CFG["speaker_match_threshold"])
    try:
        # Cảnh báo khi giọng này đang giống một người KHÁC đã đăng ký (so với dữ liệu TRƯỚC khi thêm)
        matches = [voice_db.match(v, threshold, 0) for v in vectors]
        person = None
        call = body.get("call")
        for v in vectors:
            person = voice_db.add_sample(body.get("name"), call, v, check=False)  # đã lọc ở trên
            call = person["call"]  # các mẫu sau giữ đúng cách gọi vừa lưu
    except (ValueError, voice_db.VoiceDbError) as e:
        return _err(str(e))

    others = {}
    for m in matches:
        if m.person_id and m.name.casefold() != person["name"].casefold():
            others[m.name] = max(others.get(m.name, 0.0), m.score)
    warn = ""
    if others:
        who = ", ".join(f"{n} (điểm {s:.2f})" for n, s in others.items())
        warn = f" ⚠️ Giọng này cũng rất giống {who} — kiểm tra lại cho đúng người."

    n = len(vectors)
    write_log("VOICE", f"🗣️ Đã thêm {n} mẫu giọng cho {person['name']} (gọi \"{person['call']}\", tổng {person['samples']} mẫu)"
                       + (f" — giống cả {', '.join(others)}" if others else ""))
    msg = f"Đã lưu {n} mẫu giọng cho {person['name']} (tổng {person['samples']} mẫu)."
    if person["samples"] < 3:
        msg += " Nên có 3-5 mẫu ở các câu nói khác nhau."
    return JSONResponse({"ok": True, "message": msg + warn + skip_note, "person": person, "people": voice_db.list_people()})


@router.post("/{person_id}/update")
async def update(person_id: str, request: Request):
    body = await _body(request)
    try:
        person = voice_db.update_person(person_id, body.get("call"))
    except voice_db.VoiceDbError as e:
        return _err(str(e))
    write_log("VOICE", f"✏️ {person['name']}: AI sẽ gọi là \"{person['call']}\"")
    return JSONResponse({"ok": True, "message": f"{person['name']}: AI sẽ gọi là \"{person['call']}\"", "people": voice_db.list_people()})


@router.post("/{person_id}/delete")
async def delete(person_id: str):
    if not voice_db.delete_person(person_id):
        return _err("Không tìm thấy người này", 404)
    write_log("VOICE", f"🗑️ Đã xóa giọng nói đã đăng ký (id {person_id})")
    return JSONResponse({"ok": True, "message": "Đã xóa", "people": voice_db.list_people()})
