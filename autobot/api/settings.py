"""API cài đặt (đọc/ghi CFG) và các thao tác nhanh trên Dashboard."""
import asyncio
import os
from typing import Any, Dict

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from autobot.config import defaults
from autobot.config.schema import SETTINGS_INDEX, SETTINGS_SCHEMA
from autobot.config.store import CFG, reset_settings, update_settings
from autobot.conversation import history
from autobot.conversation.sessions import request_context_reset
from autobot.core.env import load_env
from autobot.core import secrets
from autobot.core.paths import SETTINGS_FILE
from autobot.devices.test_playback import MAX_AUDIO_SECONDS, play_audio_file, play_test_tts
from autobot.tts import elevenlabs_engine, vieneu_engine

router = APIRouter(prefix="/api")


async def _json_body(request: Request) -> Any:
    try:
        return await request.json()
    except Exception:
        return None


@router.get("/settings")
async def get_settings():
    return JSONResponse({"schema": SETTINGS_SCHEMA, "values": CFG, "secrets": secrets.status(), "file": SETTINGS_FILE})


async def _reload_elevenlabs_voices() -> str:
    """Tải lại danh sách giọng ElevenLabs vào schema. Trả về ghi chú kết quả"""
    load_env()  # đọc lại .env: khóa mới / ELEVENLABS_VOICES vừa sửa
    default_voice = os.environ.get("ELEVENLABS_VOICE_ID", "").strip() or defaults.ELEVENLABS_VOICE_ID
    opts = await asyncio.to_thread(elevenlabs_engine.fetch_voice_options, CFG["elevenlabs_voice"] or default_voice)
    SETTINGS_INDEX["elevenlabs_voice"]["options"] = opts  # cùng dict với phần tử trong SETTINGS_SCHEMA
    return f"{len(opts)} giọng ({elevenlabs_engine.last_voice_note})"


@router.post("/secrets")
async def post_secrets(request: Request):
    """Ghi khóa API {TÊN: giá trị}; giá trị rỗng = xóa khóa đã lưu (quay về .env). Không bao giờ trả khóa thật."""
    body = await _json_body(request)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "Dữ liệu gửi lên phải là JSON {TÊN_KHÓA: giá trị}"}, status_code=400)
    done, errors = [], []
    for name, value in body.items():
        try:
            secrets.set_secret(str(name), str(value or ""))
            done.append(f"{name} {'đã lưu' if value else 'đã xóa (dùng .env nếu có)'}")
        except Exception as e:
            errors.append(f"{name}: {e}")
    payload = {"ok": not errors, "secrets": secrets.status(), "message": "; ".join(done + errors)}
    if "ELEVENLABS_API_KEY" in body and not errors:
        payload["message"] += f" · Danh sách giọng ElevenLabs: {await _reload_elevenlabs_voices()}"
        payload["schema"] = SETTINGS_SCHEMA
    return JSONResponse(payload, status_code=400 if errors else 200)


@router.post("/settings")
async def post_settings(request: Request):
    body = await _json_body(request)
    if not isinstance(body, dict):
        return JSONResponse({"errors": {"_": "Dữ liệu gửi lên phải là JSON {khóa: giá trị}"}, "values": CFG}, status_code=400)
    applied, errors = update_settings(body)
    # Vừa bật loa / chuyển sang VieNeu mà model chưa nạp -> nạp nền để lượt nói kế tiếp không phải chờ ~15-25s
    # Đổi fp32 <-> int8 -> nạp lại model ở nền (lượt đang nói vẫn dùng model cũ tới khi nạp xong)
    if ("tts_output" in applied or "tts_engine" in applied or "vieneu_precision" in applied) \
            and CFG["tts_output"] and CFG["tts_engine"] == "vieneu":
        vieneu_engine.preload_in_background()
    return JSONResponse({"applied": applied, "errors": errors, "values": CFG}, status_code=400 if errors else 200)


@router.post("/play_audio")
async def play_audio(request: Request, caption: str = ""):
    """
    Phát 1 file âm thanh ra loa thiết bị đang rảnh. Thân request = nội dung file:
    WAV 16-bit (mọi tần số, mono/stereo) hoặc PCM thô 16kHz mono. ?caption=... hiện trên màn hình thiết bị.
    """
    data = await request.body()
    if len(data) > MAX_AUDIO_SECONDS * 48000 * 2 * 2 + 1024:  # WAV stereo 48kHz dài tối đa
        return JSONResponse({"ok": False, "message": "File quá lớn"}, status_code=413)
    status, payload = await play_audio_file(data, caption)
    return JSONResponse(payload, status_code=status)


@router.post("/action/{name}")
async def run_action(name: str, request: Request):
    body = await _json_body(request)
    params: Dict[str, Any] = body if isinstance(body, dict) else {}

    if name == "reset_context":
        request_context_reset()
        return JSONResponse({"ok": True, "message": "Đã xóa ngữ cảnh: AI sẽ bắt đầu cuộc trò chuyện mới từ lượt kế tiếp"})

    if name == "clear_history":
        history.clear()
        return JSONResponse({"ok": True, "message": "Đã xóa lịch sử hội thoại trên Dashboard"})

    if name == "reset_settings":
        reset_settings()
        return JSONResponse({"ok": True, "message": "Đã khôi phục cài đặt mặc định", "values": CFG})

    if name == "test_tts":
        status, payload = await play_test_tts(str(params.get("text") or ""))
        return JSONResponse(payload, status_code=status)

    if name == "reload_elevenlabs_voices":
        note = await _reload_elevenlabs_voices()
        return JSONResponse({"ok": True, "message": f"Đã tải {note}", "values": CFG, "schema": SETTINGS_SCHEMA})

    return JSONResponse({"ok": False, "message": f"Không có thao tác '{name}'"}, status_code=404)
