"""API khuôn mặt cho Dashboard: danh sách người đã đăng ký, đăng ký từ camera / ảnh tải lên, đổi cách gọi, xóa, ảnh xem trước."""
import base64
import binascii

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from autobot.config.store import CFG
from autobot.core.logger import write_log
from autobot.vision import face_db, face_engine, presence

router = APIRouter(prefix="/api/faces")


def _err(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "message": message}, status_code=status)


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


@router.get("")
async def list_faces():
    return JSONResponse({"people": face_db.list_people(), "model_ready": face_engine.is_ready()})


@router.post("/enroll")
async def enroll(request: Request):
    """
    {name, call, source: "camera", camera?: id}  -> lấy khuôn mặt camera vừa thấy (trong 5s)
    {name, call, source: "photo", image: "data:image/jpeg;base64,..."}  -> khuôn mặt lớn nhất trong ảnh
    Tên đã có -> thêm mẫu cho người đó (nhiều mẫu ở nhiều góc mặt -> nhận ra chắc hơn).
    """
    body = await _body(request)
    source = body.get("source")
    try:
        if source == "camera":
            cam_id = body.get("camera")
            cam, vector = presence.live_for_enroll(int(cam_id) if cam_id not in (None, "") else None)
            origin = f"camera {cam.name}"
        elif source == "photo":
            raw = str(body.get("image") or "")
            try:
                data = base64.b64decode(raw.split(",", 1)[-1], validate=True)
            except (binascii.Error, ValueError):
                return _err("Ảnh gửi lên không hợp lệ")
            vector = (await face_engine.embed_photo_async(data)).vector
            origin = "ảnh tải lên"
        else:
            return _err("Thiếu nguồn ảnh (camera / photo)")
        # Cảnh báo khi khuôn mặt này đang giống một người KHÁC đã đăng ký
        m = face_db.match(vector, float(CFG["face_match_threshold"]))
        person = face_db.add_sample(body.get("name"), body.get("call"), vector)
    except (ValueError, face_engine.FaceError, face_db.FaceDbError) as e:
        return _err(str(e))
    warn = ""
    if m.person_id and m.name.casefold() != person["name"].casefold():
        warn = f" ⚠️ Khuôn mặt này cũng rất giống {m.name} (điểm {m.score:.2f}) — kiểm tra lại cho đúng người."
    write_log("FACE", f"🙂 Đã thêm mẫu khuôn mặt cho {person['name']} (gọi \"{person['call']}\", {person['samples']} mẫu) từ {origin}")
    msg = f"Đã lưu mẫu thứ {person['samples']} cho {person['name']}."
    if person["samples"] < 3:
        msg += " Nên thêm 3-5 mẫu ở các góc mặt / ánh sáng khác nhau."
    return JSONResponse({"ok": True, "message": msg + warn, "person": person, "people": face_db.list_people()})


@router.post("/{person_id}/update")
async def update(person_id: str, request: Request):
    body = await _body(request)
    try:
        person = face_db.update_person(person_id, body.get("call"))
    except face_db.FaceDbError as e:
        return _err(str(e))
    return JSONResponse({"ok": True, "message": f"{person['name']}: AI sẽ gọi là \"{person['call']}\"", "people": face_db.list_people()})


@router.post("/{person_id}/delete")
async def delete(person_id: str):
    if not face_db.delete_person(person_id):
        return _err("Không tìm thấy người này", 404)
    write_log("FACE", f"🗑️ Đã xóa khuôn mặt đã đăng ký (id {person_id})")
    return JSONResponse({"ok": True, "message": "Đã xóa", "people": face_db.list_people()})


@router.get("/live/{cam_id}")
async def live(cam_id: int):
    """Ảnh mặt mới nhất của camera (chỉ trong RAM, không lưu)"""
    jpeg = presence.live_jpeg(cam_id)
    if not jpeg:
        return Response(status_code=404)
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
