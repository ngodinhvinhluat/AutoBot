"""Kiểm tra mã kết nối thiết bị (DEVICE_TOKEN) cho các kênh WebSocket của thiết bị: /ws/audio, /ws/camera."""
import hmac
import time
from typing import Dict

from fastapi import WebSocket

from autobot.core.logger import write_log
from autobot.core.secrets import get_secret

_REJECT_LOG_EVERY_SECONDS = 60.0
_last_reject_log: Dict[str, float] = {}


def device_token_ok(websocket: WebSocket) -> bool:
    """Đã đặt DEVICE_TOKEN (Dashboard / .env) -> thiết bị phải gửi đúng mã qua ?token= hoặc header X-Device-Token"""
    expected = get_secret("DEVICE_TOKEN")
    if not expected:
        return True
    got = websocket.query_params.get("token") or websocket.headers.get("x-device-token", "")
    return hmac.compare_digest(got.encode(), expected.encode())


async def reject(websocket: WebSocket, path: str) -> None:
    """Từ chối trước accept (client nhận HTTP 403 lúc bắt tay); log tối đa 1 lần/phút mỗi IP để không ngập log"""
    ip = websocket.client.host if websocket.client else "?"
    now = time.monotonic()
    if now - _last_reject_log.get(ip, 0.0) >= _REJECT_LOG_EVERY_SECONDS:
        _last_reject_log[ip] = now
        write_log("WS_REJECT", f"⛔ Từ chối kết nối {path} từ {ip}: thiếu hoặc sai mã kết nối thiết bị")
    await websocket.close(code=1008)
