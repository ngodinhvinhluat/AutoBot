"""Trang Dashboard (HTML tĩnh trong autobot/web) + API trạng thái realtime cho trang poll mỗi 700ms."""
import os

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, JSONResponse

from autobot.ai import providers
from autobot.config.store import CFG
from autobot.conversation import history
from autobot.core.logger import SYSTEM_EVENTS
from autobot.core.paths import LOG_FILE_PATH, WEB_DIR
from autobot.devices import registry
from autobot.vision import presence

router = APIRouter()


def _asset_version(name: str) -> str:
    try:
        return str(int(os.path.getmtime(os.path.join(WEB_DIR, name))))
    except OSError:
        return "0"


@router.get("/")
async def dashboard():
    """
    index.html + số phiên bản cho JS/CSS (?v=mtime) -> deploy bản mới thì trình duyệt tự tải lại, không dùng file cũ trong cache
    (lỗi gặp thật: index.html mới gọi hàm chưa có trong dashboard.js cũ). Tắt nhận diện khuôn mặt -> ẩn khối Camera.
    """
    with open(os.path.join(WEB_DIR, "index.html"), encoding="utf-8") as f:
        html = f.read()
    for asset in ("dashboard.js", "dashboard.css"):
        html = html.replace(f'"static/{asset}"', f'"static/{asset}?v={_asset_version(asset)}"')
    if not CFG["face_recognition"]:
        html = html.replace('id="cameraCard"', 'id="cameraCard" style="display:none"')
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


def _with_face(dev: dict) -> dict:
    """Thêm "face": người camera gắn với thiết bị này đang thấy (rỗng = không có camera / không thấy ai)"""
    seen = presence.who_is_present(dev.get("key", ""))
    return {**dev, "face": seen.note() if seen else ""}


@router.get("/api/state")
async def get_state():
    ai_mode, ai_ok = providers.status()
    return JSONResponse({
        "ai_mode": ai_mode,
        "has_api_key": ai_ok,
        "log_file": LOG_FILE_PATH,
        "logs": history.recent(20),
        "events": SYSTEM_EVENTS[-30:],
        "devices": [_with_face(d) for d in registry.snapshot()],
        "cameras": presence.snapshot(),
    })
