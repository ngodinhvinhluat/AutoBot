"""
Khóa API nhập trên Dashboard, lưu ở secrets.json cạnh settings.json (DATA_DIR; trên k3s là /data trong PVC).

- Ưu tiên khóa nhập trên Dashboard; không có thì lấy biến môi trường / .env cùng tên.
- Không bao giờ trả khóa thật ra ngoài: Dashboard chỉ nhận bản che (status()). Dashboard chưa có đăng nhập nên
  người vào được trang có thể THAY khóa nhưng không ĐỌC được khóa.
- secrets.json nằm trong .gitignore; settings.json (có commit) không chứa khóa.
"""
import json
import os
import threading
from typing import Dict, Optional

from autobot.core.paths import SECRETS_FILE

SECRET_NAMES = ("DXAI_API_KEY", "GEMINI_API_KEY", "ELEVENLABS_API_KEY", "DEVICE_TOKEN")
MAX_SECRET_LENGTH = 512

_lock = threading.Lock()
_cache: Optional[Dict[str, str]] = None


def _load() -> Dict[str, str]:
    global _cache
    if _cache is None:
        try:
            with open(SECRETS_FILE, encoding="utf-8") as f:
                raw = json.load(f)
            _cache = {k: str(v).strip() for k, v in raw.items() if k in SECRET_NAMES and str(v).strip()}
        except FileNotFoundError:
            _cache = {}
        except Exception:
            _cache = {}
    return _cache


def get_secret(name: str) -> str:
    """Khóa nhập trên Dashboard, không có thì lấy biến môi trường cùng tên."""
    return _load().get(name, "") or os.environ.get(name, "").strip()


def set_secret(name: str, value: str) -> None:
    """Lưu khóa (value rỗng = xóa, quay về .env). Lỗi kiểu dữ liệu -> ValueError."""
    if name not in SECRET_NAMES:
        raise ValueError(f"không có khóa {name}")
    value = value.strip()
    if len(value) > MAX_SECRET_LENGTH or any(c.isspace() for c in value):
        raise ValueError("khóa không hợp lệ (có khoảng trắng hoặc quá dài)")
    global _cache
    with _lock:
        data = dict(_load())
        if value:
            data[name] = value
        else:
            data.pop(name, None)
        tmp = SECRETS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, SECRETS_FILE)
        _cache = data


def mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 12:
        return "•" * 6
    return f"{value[:5]}…{value[-4:]}"


def status() -> Dict[str, Dict[str, str]]:
    """{tên: {"source": dashboard|env|none, "masked": "sk_49…c40a"}} — an toàn để gửi ra Dashboard."""
    out = {}
    for name in SECRET_NAMES:
        dash = _load().get(name, "")
        env = os.environ.get(name, "").strip()
        out[name] = {"source": "dashboard" if dash else ("env" if env else "none"), "masked": mask(dash or env)}
    return out
