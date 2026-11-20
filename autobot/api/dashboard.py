"""Trang Dashboard (HTML tĩnh trong autobot/web) + API trạng thái realtime cho trang poll mỗi 700ms."""
import os

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from autobot.ai import providers
from autobot.conversation import history
from autobot.core.logger import SYSTEM_EVENTS
from autobot.core.paths import LOG_FILE_PATH, WEB_DIR
from autobot.devices import registry

router = APIRouter()


@router.get("/")
async def dashboard():
    return FileResponse(os.path.join(WEB_DIR, "index.html"), media_type="text/html")


@router.get("/api/state")
async def get_state():
    ai_mode, ai_ok = providers.status()
    return JSONResponse({
        "ai_mode": ai_mode,
        "has_api_key": ai_ok,
        "log_file": LOG_FILE_PATH,
        "logs": history.recent(20),
        "events": SYSTEM_EVENTS[-30:],
        "devices": registry.snapshot(),
    })
