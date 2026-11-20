"""
Mật khẩu đăng nhập Dashboard (1 tài khoản quản trị).

- auth.json trong DATA_DIR (k3s: /data, nằm trong PVC): hash PBKDF2-SHA256 + salt, không lưu mật khẩu gốc.
- Phiên = cookie ký HMAC "<phiên bản mật khẩu>.<hết hạn>.<chữ ký>". Đổi mật khẩu -> tăng phiên bản -> mọi phiên cũ hết hiệu lực.
- Chưa có auth.json -> lần đầu mở trang được yêu cầu tạo mật khẩu.
- Quên mật khẩu: xóa auth.json rồi mở lại trang để tạo mới.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from typing import Any, Dict, Optional

from autobot.core.paths import AUTH_FILE

PBKDF2_ITERATIONS = 240_000
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
SESSION_SECONDS = 30 * 24 * 3600
COOKIE_NAME = "autobot_session"

# Chặn dò mật khẩu: sai MAX_FAILURES lần liên tiếp từ 1 IP -> khóa LOCK_SECONDS
MAX_FAILURES = 5
LOCK_SECONDS = 60

_lock = threading.Lock()
_cache: Optional[Dict[str, Any]] = None
_failures: Dict[str, list] = {}  # ip -> [số lần sai, khóa đến (time.monotonic)]


class AuthError(Exception):
    """Lỗi hiển thị được cho người dùng"""


def _load() -> Optional[Dict[str, Any]]:
    global _cache
    if _cache is None:
        try:
            with open(AUTH_FILE, encoding="utf-8") as f:
                data = json.load(f)
            _cache = data if data.get("hash") and data.get("session_key") else None
        except Exception:
            _cache = None
    return _cache


def _save(data: Dict[str, Any]) -> None:
    global _cache
    tmp = AUTH_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, AUTH_FILE)
    _cache = data


def _hash(password: str, salt: bytes, iterations: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations).hex()


def _validate_new(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(f"Mật khẩu cần ít nhất {MIN_PASSWORD_LENGTH} ký tự")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise AuthError(f"Mật khẩu tối đa {MAX_PASSWORD_LENGTH} ký tự")


def _new_record(password: str, version: int, session_key: Optional[str] = None) -> Dict[str, Any]:
    salt = secrets.token_bytes(16)
    return {
        "salt": salt.hex(),
        "iterations": PBKDF2_ITERATIONS,
        "hash": _hash(password, salt, PBKDF2_ITERATIONS),
        "version": version,
        "session_key": session_key or secrets.token_hex(32),
        "updated_at": int(time.time()),
    }


def is_configured() -> bool:
    return _load() is not None


def _check_password(password: str) -> bool:
    data = _load()
    if data is None:
        return False
    digest = _hash(password, bytes.fromhex(data["salt"]), int(data["iterations"]))
    return hmac.compare_digest(digest, data["hash"])


# ---------- chặn dò mật khẩu ----------

def _ensure_not_locked(ip: str) -> None:
    rec = _failures.get(ip)
    if rec and rec[1] > time.monotonic():
        raise AuthError(f"Sai quá nhiều lần, thử lại sau {int(rec[1] - time.monotonic()) + 1} giây")


def _record_failure(ip: str) -> None:
    rec = _failures.setdefault(ip, [0, 0.0])
    rec[0] += 1
    if rec[0] >= MAX_FAILURES:
        rec[0], rec[1] = 0, time.monotonic() + LOCK_SECONDS


# ---------- thao tác ----------

def setup(password: str) -> str:
    """Tạo mật khẩu lần đầu. Trả về token phiên"""
    _validate_new(password)
    with _lock:
        if is_configured():
            raise AuthError("Đã có mật khẩu, hãy đăng nhập")
        _save(_new_record(password, version=1))
    return make_token()


def login(password: str, ip: str) -> str:
    _ensure_not_locked(ip)
    if not is_configured():
        raise AuthError("Chưa tạo mật khẩu")
    if not _check_password(password):
        _record_failure(ip)
        raise AuthError("Mật khẩu không đúng")
    _failures.pop(ip, None)
    return make_token()


def change(current: str, new: str, ip: str) -> str:
    """Đổi mật khẩu (phải đúng mật khẩu cũ). Mọi phiên cũ hết hiệu lực; trả về token mới cho phiên đang đổi"""
    _ensure_not_locked(ip)
    if not _check_password(current):
        _record_failure(ip)
        raise AuthError("Mật khẩu hiện tại không đúng")
    _validate_new(new)
    if current == new:
        raise AuthError("Mật khẩu mới phải khác mật khẩu cũ")
    with _lock:
        old = _load() or {}
        _save(_new_record(new, version=int(old.get("version", 1)) + 1, session_key=old.get("session_key")))
    _failures.pop(ip, None)
    return make_token()


# ---------- phiên ----------

def _sign(payload: str) -> str:
    key = bytes.fromhex(_load()["session_key"])
    sig = hmac.new(key, payload.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(sig).decode().rstrip("=")


def make_token() -> str:
    data = _load()
    payload = f"{data['version']}.{int(time.time()) + SESSION_SECONDS}"
    return f"{payload}.{_sign(payload)}"


def check_token(token: Optional[str]) -> bool:
    data = _load()
    if not token or data is None:
        return False
    try:
        version, expires, sig = token.split(".", 2)
        if int(version) != int(data["version"]) or int(expires) < time.time():
            return False
        return hmac.compare_digest(sig, _sign(f"{version}.{expires}"))
    except Exception:
        return False
