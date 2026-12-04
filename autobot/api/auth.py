"""
Đăng nhập Dashboard: trang /login, API /api/auth/*, và middleware chặn trang + API khi chưa đăng nhập.

KHÔNG chặn: /ws/audio, /ws/camera (thiết bị, kiểm bằng mã kết nối thiết bị), /static/*, /healthz (k8s probe), /login, /api/auth/*.
"""
import os
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

from autobot.core import auth
from autobot.core.logger import write_log
from autobot.core.paths import WEB_DIR

router = APIRouter()

_PUBLIC_PATHS = {"/login", "/healthz", "/favicon.ico", "/api/auth/status", "/api/auth/setup", "/api/auth/login", "/api/auth/logout"}
_PUBLIC_PREFIXES = ("/static/",)


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")


def _is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


def _with_session(request: Request, payload: Any, token: str) -> JSONResponse:
    resp = JSONResponse(payload)
    resp.set_cookie(auth.COOKIE_NAME, token, max_age=auth.SESSION_SECONDS, httponly=True,
                    samesite="lax", secure=_is_https(request), path="/")
    return resp


def is_logged_in(request: Request) -> bool:
    return auth.check_token(request.cookies.get(auth.COOKIE_NAME))


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def install(app: FastAPI) -> None:
    """Gắn router + middleware bảo vệ vào app"""
    app.include_router(router)

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        path = request.url.path
        if path in _PUBLIC_PATHS or path.startswith(_PUBLIC_PREFIXES) or is_logged_in(request):
            return await call_next(request)
        if path.startswith("/api/"):
            return JSONResponse({"ok": False, "message": "Chưa đăng nhập", "login_required": True}, status_code=401)
        return RedirectResponse("login", status_code=303)


@router.get("/healthz")
async def healthz():
    return Response("ok", media_type="text/plain")


@router.get("/login")
async def login_page():
    return FileResponse(os.path.join(WEB_DIR, "login.html"), media_type="text/html")


@router.get("/api/auth/status")
async def status(request: Request):
    return JSONResponse({"configured": auth.is_configured(), "logged_in": is_logged_in(request),
                         "min_length": auth.MIN_PASSWORD_LENGTH})


@router.post("/api/auth/setup")
async def setup(request: Request):
    body = await _body(request)
    try:
        token = auth.setup(str(body.get("password") or ""))
    except auth.AuthError as e:
        return JSONResponse({"ok": False, "message": str(e)}, status_code=400)
    write_log("AUTH", f"🔐 Đã tạo mật khẩu Dashboard (từ {_client_ip(request)})")
    return _with_session(request, {"ok": True, "message": "Đã tạo mật khẩu"}, token)


@router.post("/api/auth/login")
async def login(request: Request):
    body = await _body(request)
    ip = _client_ip(request)
    try:
        token = auth.login(str(body.get("password") or ""), ip)
    except auth.AuthError as e:
        write_log("AUTH", f"Đăng nhập thất bại từ {ip}: {e}")
        return JSONResponse({"ok": False, "message": str(e)}, status_code=401)
    return _with_session(request, {"ok": True}, token)


@router.post("/api/auth/logout")
async def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE_NAME, path="/")
    return resp


@router.post("/api/auth/change")
async def change(request: Request):
    # Đi qua middleware -> đã đăng nhập
    body = await _body(request)
    ip = _client_ip(request)
    try:
        token = auth.change(str(body.get("current") or ""), str(body.get("new") or ""), ip)
    except auth.AuthError as e:
        return JSONResponse({"ok": False, "message": str(e)}, status_code=400)
    write_log("AUTH", f"🔐 Đã đổi mật khẩu Dashboard (từ {ip}); các phiên đăng nhập khác đã bị đăng xuất")
    return _with_session(request, {"ok": True, "message": "Đã đổi mật khẩu. Các thiết bị khác cần đăng nhập lại."}, token)
