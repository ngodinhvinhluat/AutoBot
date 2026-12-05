"""
ElevenLabs qua WebSocket text-to-dialogue (wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input).

Vì sao: REST mở kết nối HTTPS mới cho MỖI mệnh đề; WebSocket mở 1 lần đầu lượt (song song lúc AI đang nghĩ) nên
mệnh đề đầu ra tiếng sớm hơn. Đo từ VN (12/2026, mẩu đầu): v4 REST ~1.33s -> WS ~0.82s; v4 Turbo ~0.9s -> ~0.14s.

- Endpoint text-to-speech/stream-input KHÔNG nhận eleven_v3 / v4 / v4 Turbo (HTTP 400 unsupported_model),
  nên dùng endpoint text-to-dialogue (model phải bắt đầu bằng eleven_v3 / eleven_v4, 1 giọng).
- voice_settings của dialogue chỉ có stability / similarity: không có speed, style, speaker boost
  -> Tốc độ đọc khác 1.0 hoặc Style > 0 thì dùng REST như cũ để giữ đúng cài đặt.
- Mỗi mệnh đề = 1 turn (new_turn + flush); audio của turn kết thúc bằng {"is_final_audio_for_turn": true}.
- Server đóng kết nối sau 20s không nhận gì (VD chờ tìm nhạc) -> mệnh đề sau tự mở lại.
"""
import asyncio
import base64
import json
import time
from contextlib import suppress
from typing import AsyncIterator, Dict, Optional, Tuple

import websockets
from websockets.protocol import State

from autobot.config.store import CFG
from autobot.core.logger import write_log
from autobot.tts.elevenlabs_engine import OUTPUT_FORMAT, api_key

WS_URL = "wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input"
CONNECT_TIMEOUT = 5.0    # mở kết nối tối đa (s)
OPEN_WAIT = 1.0          # mệnh đề đầu tới mà kết nối chưa mở xong -> chờ thêm tối đa chừng này rồi dùng REST
RECV_TIMEOUT = 10.0      # chờ tối đa giữa 2 tin nhắn trong 1 mệnh đề (s)
MAX_OPENS = 3            # số lần mở kết nối tối đa trong 1 lượt (lần đầu + mở lại)
_PERMANENT_STATUS = (400, 401, 402, 403, 404, 422)
_BLOCK_RETRY_SECONDS = 600
_blocked: Dict[Tuple[str, str, str], float] = {}  # (khóa, giọng, model) -> lúc bị từ chối hẳn (sai model, hết quota...)


def ws_usable() -> bool:
    """Cấu hình hiện tại đọc được qua WebSocket dialogue mà không bỏ sót cài đặt nào"""
    model = str(CFG["elevenlabs_model"])
    return (
        CFG["tts_engine"] == "elevenlabs" and bool(CFG["tts_stream"]) and bool(CFG["elevenlabs_websocket"])
        and model.startswith(("eleven_v3", "eleven_v4"))
        and abs(float(CFG["elevenlabs_speed"]) - 1.0) < 1e-6 and float(CFG["elevenlabs_style"]) == 0
    )


class _NotReady(Exception):
    """Kết nối chưa sẵn sàng / đã hỏng -> mệnh đề này dùng REST"""


class DialogueSession:
    """1 kết nối WebSocket cho 1 lượt trả lời. Các mệnh đề đọc LẦN LƯỢT (tầng tổng hợp của pipeline vốn tuần tự)."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.model = str(CFG["elevenlabs_model"])
        self.voice = str(CFG["elevenlabs_voice"])
        self.settings = {"stability": float(CFG["elevenlabs_stability"]), "similarity": float(CFG["elevenlabs_similarity"])}
        self.engine_name = f"ElevenLabs ({self.model}, websocket)"
        self._ws: Optional[websockets.ClientConnection] = None
        self._open_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self._opens = 0
        self.dead = False  # bị từ chối hẳn / lỗi lặp lại -> cả lượt dùng REST

    # ------------------------------------------------------------------
    @classmethod
    def start_if_usable(cls) -> Optional["DialogueSession"]:
        """Mở kết nối chạy nền ngay (đầu lượt); None nếu cấu hình không dùng WebSocket"""
        if not ws_usable():
            return None
        key = api_key()
        if not key:
            return None
        s = cls(key)
        since = _blocked.get((key, s.voice, s.model))
        if since is not None:
            if time.monotonic() - since < _BLOCK_RETRY_SECONDS:
                return None
            _blocked.pop((key, s.voice, s.model), None)
        s._begin_open()
        return s

    def _begin_open(self) -> None:
        self._opens += 1
        self._open_task = asyncio.create_task(self._open())
        self._open_task.add_done_callback(lambda t: t.cancelled() or t.exception())  # không cảnh báo "never retrieved"

    async def _open(self) -> websockets.ClientConnection:
        t0 = time.perf_counter()
        url = f"{WS_URL}?model_id={self.model}&output_format={OUTPUT_FORMAT}&language_code=vi"
        try:
            ws = await websockets.connect(url, additional_headers={"xi-api-key": self.key}, max_size=None,
                                          open_timeout=CONNECT_TIMEOUT, ping_interval=None)
            await ws.send(json.dumps({"voices": [self.voice], "voice_settings": self.settings}))
        except websockets.exceptions.InvalidStatus as e:
            code = e.response.status_code
            detail = e.response.body.decode("utf-8", "replace")[:300] if e.response.body else ""
            if code in _PERMANENT_STATUS:
                _blocked[(self.key, self.voice, self.model)] = time.monotonic()
                self.dead = True
            write_log("TTS_WARN", f"ElevenLabs WebSocket HTTP {code}: {detail} -> dùng REST"
                                  + (f" trong {_BLOCK_RETRY_SECONDS // 60} phút hoặc tới khi đổi giọng/model" if self.dead else ""))
            raise
        except Exception as e:
            write_log("TTS_WARN", f"Không mở được ElevenLabs WebSocket ({type(e).__name__}: {e}) -> dùng REST")
            raise
        self._ws = ws
        write_log("TTS", f"🔌 ElevenLabs WebSocket ({self.model}) mở sau {time.perf_counter() - t0:.2f}s")
        return ws

    async def _ready(self) -> websockets.ClientConnection:
        if self.dead:
            raise _NotReady("đã tắt cho lượt này")
        ws = self._ws
        if ws is not None:
            if ws.state is State.OPEN:
                return ws
            self._ws = None  # server đã đóng (im lặng > 20s, VD chờ tìm nhạc)
        t = self._open_task
        if t is None or t.done():
            # Chưa mở / lần mở trước lỗi / kết nối cũ đã bỏ -> mở lại (tối đa MAX_OPENS lần mỗi lượt)
            if self._opens >= MAX_OPENS:
                self.dead = True
                raise _NotReady(f"đã mở lại {MAX_OPENS} lần")
            self._begin_open()
        try:
            return await asyncio.wait_for(asyncio.shield(self._open_task), OPEN_WAIT)
        except asyncio.TimeoutError:
            raise _NotReady("kết nối chưa mở xong")  # vẫn mở tiếp ở nền cho mệnh đề sau
        except Exception as e:
            raise _NotReady(f"{type(e).__name__}: {e}")

    # ------------------------------------------------------------------
    async def stream(self, text: str) -> AsyncIterator[bytes]:
        """
        Đọc 1 mệnh đề, trả dần PCM 16kHz. Lỗi trước mẩu đầu -> raise (synthesizer chuyển sang REST);
        lỗi giữa chừng -> dừng ở mẩu đã có (không đọc lặp bằng engine khác).
        """
        async with self._lock:
            ws = await self._ready()
            got_any, finished, carry = False, False, b""
            try:
                await ws.send(json.dumps({"inputs": [{"text": text, "voice_id": self.voice, "new_turn": True}], "flush": True}))
                while True:
                    msg = json.loads(await asyncio.wait_for(ws.recv(), RECV_TIMEOUT))
                    if msg.get("error"):
                        raise RuntimeError(f"{msg.get('error')}: {msg.get('message')}")
                    if msg.get("audio"):
                        data = carry + base64.b64decode(msg["audio"])
                        cut = len(data) // 2 * 2  # bảo đảm chẵn byte (mẫu 16-bit)
                        carry = data[cut:]
                        if cut:
                            got_any = True
                            yield data[:cut]
                    if msg.get("is_final_audio_for_turn") or msg.get("is_final"):
                        finished = True
                        return
            except Exception as e:
                if not got_any:
                    raise
                write_log("TTS_WARN", f"ElevenLabs WebSocket đứt giữa mệnh đề ({type(e).__name__}: {e}) -> dừng ở phần đã đọc")
            finally:
                if not finished:
                    # Còn audio dở của mệnh đề này trên đường truyền -> bỏ kết nối, mệnh đề sau mở cái mới
                    self._ws = None
                    asyncio.create_task(_close_quietly(ws))

    async def close(self) -> None:
        if self._open_task is not None and not self._open_task.done():
            self._open_task.cancel()
        ws, self._ws = self._ws, None
        if ws is not None:
            asyncio.create_task(_close_quietly(ws))


async def _close_quietly(ws: websockets.ClientConnection) -> None:
    with suppress(Exception):
        await asyncio.wait_for(ws.close(), 3)
