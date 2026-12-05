"""API thư viện nhạc cho Dashboard: danh sách, tải file lên, tự tìm & tải, phát thử ra loa, xóa."""
import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from autobot.devices.test_playback import play_audio_file
from autobot.music import library

router = APIRouter(prefix="/api/music")

MAX_UPLOAD_BYTES = 40 * 1024 * 1024


def _err(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "message": message}, status_code=status)


def _tracks() -> list:
    return [{**t.__dict__, "credit": t.credit()} for t in library.list_tracks()]


@router.get("")
async def list_music():
    return JSONResponse({"tracks": await asyncio.to_thread(_tracks)})


@router.post("/upload")
async def upload(request: Request, title: str = "", artist: str = ""):
    """Thân request = nội dung file (MP3 / OGG / FLAC / WAV). ?title=&artist="""
    data = await request.body()
    if not data:
        return _err("Chưa chọn file")
    if len(data) > MAX_UPLOAD_BYTES:
        return _err(f"File quá lớn (tối đa {MAX_UPLOAD_BYTES // 1024 // 1024}MB)", 413)
    try:
        track = await asyncio.to_thread(library.add_upload, data, title, artist)
    except ValueError as e:
        return _err(str(e))
    return JSONResponse({"ok": True, "message": f"Đã thêm \"{track.title}\" ({track.seconds:.0f}s)", "tracks": _tracks()})


@router.post("/fetch")
async def fetch(request: Request):
    """{query} -> tự tìm & tải bản thu hợp pháp về thư viện (thử trước khi hỏi bot)"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    query = str((body or {}).get("query") or "").strip()[:100]
    if not query:
        return _err("Chưa nhập tên bài")
    track = await asyncio.to_thread(library.find_local, query)
    if track is not None:
        return JSONResponse({"ok": True, "message": f"Thư viện đã có \"{track.title}\"", "tracks": _tracks()})
    track, reason = await asyncio.to_thread(library.fetch_online, query)
    if track is None:
        if reason == library.RATE_LIMITED:
            return _err("Wikimedia đang giới hạn lượt tải từ máy này, thử lại sau ít phút", 429)
        return _err(f"Không tìm được \"{query}\": {reason}", 404)
    return JSONResponse({"ok": True, "message": f"Đã tải \"{track.title}\" ({track.credit() or track.source})",
                         "tracks": _tracks()})


@router.post("/{track_id}/play")
async def play(track_id: str):
    track = library.get(track_id)
    if track is None:
        return _err("Không có bài này", 404)
    try:
        pcm = await asyncio.to_thread(library.load_pcm, track)
    except OSError:
        return _err("File bài hát bị lỗi", 500)
    status, payload = await play_audio_file(pcm, f"Đang phát: {track.title}")
    return JSONResponse(payload, status_code=status)


@router.post("/{track_id}/delete")
async def delete(track_id: str):
    if not await asyncio.to_thread(library.delete, track_id):
        return _err("Không có bài này", 404)
    return JSONResponse({"ok": True, "message": "Đã xóa", "tracks": _tracks()})
