"""
WebSocket /ws/camera - client camera (face_client.py chạy trên PC / Raspberry Pi cạnh robot) gửi ảnh mặt đã cắt.

Tham số URL:
  dev=<mã thiết bị>  gắn camera với thiết bị nào (mã hiện trên Dashboard, VD esp32-AA:BB:CC:DD:EE:FF).
                     Bỏ trống = dùng chung cho mọi thiết bị (nhà chỉ có 1 robot)
  name=<tên>         tên camera hiện trên Dashboard / log (bỏ trống = IP client)
  token=<mã>         mã kết nối thiết bị (như /ws/audio)
Client gửi:  JPEG ảnh mặt đã cắt (bytes, tối đa MAX_FRAME_BYTES), hoặc "NOFACE" khi không thấy ai.
Server trả mỗi ảnh 1 dòng JSON: {"face": true, "known": true, "name": "...", "score": 0.62, "ms": 12}
  hoặc {"face": false} (không thấy mặt rõ) / {"status": "loading" | "disabled", "message": "..."}.
Client nên chờ trả lời rồi mới gửi ảnh tiếp (tự giãn nhịp khi server chậm).
"""
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from autobot.api.device_auth import device_token_ok, reject
from autobot.config.store import CFG
from autobot.core.logger import write_log
from autobot.vision import face_db, face_engine, presence

router = APIRouter()

MAX_FRAME_BYTES = 300 * 1024


@router.websocket("/ws/camera")
async def camera_endpoint(websocket: WebSocket):
    if not device_token_ok(websocket):
        await reject(websocket, "/ws/camera")
        return
    await websocket.accept()
    q = websocket.query_params
    host = websocket.client.host if websocket.client else "?"
    addr = f"{host}:{websocket.client.port}" if websocket.client else "?"
    dev = q.get("dev", "").strip()[:80]
    name = (q.get("name", "").strip() or host)[:40]
    cam = presence.register(id(websocket), name, dev, addr)
    write_log("CAMERA", f"📷 Camera \"{name}\" đã kết nối từ {addr} -> "
                        + (f"gắn với thiết bị {dev}" if dev else "dùng chung cho mọi thiết bị"))
    if CFG["face_recognition"]:
        face_engine.preload_in_background()

    async def reply(payload: dict) -> None:
        await websocket.send_text(json.dumps(payload, ensure_ascii=False))

    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            if message.get("text") is not None:
                if message["text"] == "NOFACE":
                    presence.record_no_face(cam)
                continue
            data = message.get("bytes")
            if not data:
                continue
            if not CFG["face_recognition"]:
                await reply({"status": "disabled", "message": "Nhận diện khuôn mặt đang tắt trên Dashboard"})
                continue
            if len(data) > MAX_FRAME_BYTES:
                await reply({"status": "error", "message": f"Ảnh quá lớn (> {MAX_FRAME_BYTES // 1024}KB) — chỉ gửi ảnh mặt đã cắt"})
                continue
            try:
                emb = await face_engine.embed_crop_async(data)
            except face_engine.FaceError as e:
                await reply({"status": "loading" if not face_engine.is_ready() else "error", "message": str(e)})
                continue
            if emb is None:
                presence.record_no_face(cam)
                await reply({"face": False})
                continue
            m = face_db.match(emb.vector, float(CFG["face_match_threshold"]))
            presence.record_face(cam, data, emb.vector, m, emb.ms)
            await reply({"face": True, "known": bool(m.person_id), "name": m.name if m.person_id else "",
                         "call": m.call, "score": round(m.score, 3), "ms": round(emb.ms)})
    except WebSocketDisconnect:
        pass
    finally:
        presence.unregister(id(websocket))
        write_log("CAMERA", f"📷 Camera \"{name}\" đã ngắt kết nối")
