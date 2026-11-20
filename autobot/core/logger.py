"""Ghi log chi tiết ra Terminal + file voice_session.log + bộ nhớ đệm hiển thị trên Web Dashboard."""
import logging
import os
import threading
from datetime import datetime
from typing import Dict, List

from autobot.core.paths import LOG_FILE_PATH

MAX_EVENTS = 60
# Xoay vòng voice_session.log: quá LOG_MAX_BYTES -> đổi thành .1 (.1 -> .2 ...), giữ LOG_BACKUPS bản cũ
LOG_MAX_BYTES = int(os.environ.get("LOG_MAX_MB", "10")) * 1024 * 1024
LOG_BACKUPS = 3
_log_lock = threading.Lock()
SYSTEM_EVENTS: List[Dict[str, str]] = []


def write_log(stage: str, message: str) -> None:
    """Ghi log kèm timestamp ra Terminal, File voice_session.log và Web Dashboard"""
    ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    line = f"[{ts}] [{stage}] {message}"
    print(f"\n{line}", flush=True)
    SYSTEM_EVENTS.append({"time": ts, "stage": stage, "message": message})
    if len(SYSTEM_EVENTS) > MAX_EVENTS:
        del SYSTEM_EVENTS[:-MAX_EVENTS]
    try:
        with _log_lock:
            _rotate_if_needed()
            with open(LOG_FILE_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass


def _rotate_if_needed() -> None:
    try:
        if os.path.getsize(LOG_FILE_PATH) < LOG_MAX_BYTES:
            return
    except OSError:
        return
    for i in range(LOG_BACKUPS - 1, 0, -1):
        src = f"{LOG_FILE_PATH}.{i}"
        if os.path.exists(src):
            os.replace(src, f"{LOG_FILE_PATH}.{i + 1}")
    os.replace(LOG_FILE_PATH, f"{LOG_FILE_PATH}.1")


class EndpointFilter(logging.Filter):
    """Ẩn log polling GET /api/state của trình duyệt để không làm rối cửa sổ Terminal"""

    def filter(self, record: logging.LogRecord) -> bool:
        return "/api/state" not in record.getMessage()
