"""
Nhận giọng realtime: gửi âm thanh lên ElevenLabs Scribe (wss://api.elevenlabs.io/v1/speech-to-text/realtime)
NGAY TRONG LÚC người dùng đang nói. VAD của mình chốt câu -> gửi gói cuối kèm commit -> chữ về sau ~0.25s
(batch gửi cả đoạn sau khi nói xong mất ~0.85s).

Đo trên bản ghi thật máy 121 (12/2026, 20 đoạn: 7 câu có lời + 13 tạp âm):
  batch scribe_v3 0.87s | scribe_v3_live 0.24s, chữ khớp batch cả 7 câu, tạp âm đều rỗng |
  scribe_v2_realtime 0.24s nhưng sai 3/7 câu -> dùng scribe_v3_live.
  Không chuẩn hóa âm lượng (AGC cả đoạn không làm được khi gửi dần) vẫn ra chữ y hệt -> chỉ lọc tần thấp 80Hz.

- VAD bật: start(phần đã đệm, gồm ~640ms trước lúc bật) -> mở kết nối nền (~0.45s, người dùng vẫn đang nói).
- Mỗi gói mic: feed() -> lọc 80Hz có trạng thái -> gửi. Giữ lại 1 gói để gói cuối mang cờ commit.
- VAD chốt câu: commit() rồi result(): chữ chốt / "" (không có lời) / None (lỗi, quá hạn -> bên gọi dùng batch).
- VAD bỏ đoạn quá ngắn / mất kết nối thiết bị: cancel().
"""
import asyncio
import base64
import json
import time
from contextlib import suppress
from typing import Optional

import numpy as np
import websockets
from scipy.signal import sosfilt

from autobot.audio.dsp import STT_HIGHPASS_SOS
from autobot.config.store import CFG
from autobot.core.logger import write_log
from autobot.stt.elevenlabs_stt import api_key

WS_URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
MODEL = "scribe_v3_live"
CONNECT_TIMEOUT = 3.0
RESULT_TIMEOUT = 1.5     # chờ chữ chốt tối đa sau commit, quá thì dùng batch
SEND_PIECE = 3200        # phần đệm đầu câu gửi thành mẩu 0.1s
_COMMIT = object()
_NO_SPEECH_ERRORS = ("insufficient_audio_activity",)  # lỗi nghĩa là "không có lời" -> coi như chữ rỗng


def realtime_usable() -> bool:
    return CFG["stt_engine"] == "elevenlabs" and bool(CFG["elevenlabs_stt_realtime"]) and bool(api_key())


class RealtimeSTT:
    """1 phiên = 1 câu nói"""

    def __init__(self) -> None:
        self.model = MODEL
        self._outbox: "asyncio.Queue[object]" = asyncio.Queue()
        self._result: asyncio.Future = asyncio.get_running_loop().create_future()
        self._zi = np.zeros((STT_HIGHPASS_SOS.shape[0], 2))
        self._task: Optional[asyncio.Task] = None
        self.partials = 0
        self.connect_seconds = 0.0
        self._t_commit = 0.0
        self.result_seconds = 0.0  # từ lúc commit tới lúc có chữ chốt

    # ------------------------------------------------------------------
    @classmethod
    def start(cls, initial_pcm: bytes) -> Optional["RealtimeSTT"]:
        if not realtime_usable():
            return None
        s = cls()
        pcm = s._highpass(initial_pcm)
        for i in range(0, len(pcm), SEND_PIECE):
            s._outbox.put_nowait(pcm[i:i + SEND_PIECE])
        s._task = asyncio.create_task(s._run())
        return s

    def feed(self, chunk: bytes) -> None:
        if not self._result.done():
            self._outbox.put_nowait(self._highpass(chunk))

    def commit(self) -> None:
        self._t_commit = time.perf_counter()
        self._outbox.put_nowait(_COMMIT)

    async def result(self) -> Optional[str]:
        """Chữ chốt ("" = không có lời) hoặc None (lỗi / quá hạn -> dùng batch). Luôn đóng phiên."""
        try:
            return await asyncio.wait_for(asyncio.shield(self._result), RESULT_TIMEOUT)
        except asyncio.TimeoutError:
            write_log("STT_WARN", f"Nhận giọng realtime chưa trả chữ sau {RESULT_TIMEOUT:.1f}s -> dùng batch")
            return None
        except Exception as e:
            write_log("STT_WARN", f"Nhận giọng realtime lỗi ({type(e).__name__}: {e}) -> dùng batch")
            return None
        finally:
            self.cancel()

    def cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()

    # ------------------------------------------------------------------
    def _highpass(self, pcm: bytes) -> bytes:
        """Lọc 80Hz có trạng thái (nối liền giữa các gói) như clean_and_normalize_pcm, không AGC"""
        x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32)
        if len(x) == 0:
            return b""
        y, self._zi = sosfilt(STT_HIGHPASS_SOS, x, zi=self._zi)
        return np.clip(y, -32767, 32767).astype(np.int16).tobytes()

    def _set(self, value: object = None, error: Optional[BaseException] = None) -> None:
        if self._result.done():
            return
        if error is not None:
            self._result.set_exception(error)
            self._result.exception()  # đánh dấu đã đọc: không cảnh báo khi bên gọi không chờ (câu bị bỏ)
        else:
            self.result_seconds = time.perf_counter() - self._t_commit if self._t_commit else 0.0
            self._result.set_result(value)

    async def _run(self) -> None:
        url = (f"{WS_URL}?model_id={self.model}&audio_format=pcm_16000&commit_strategy=manual"
               f"&language_code={str(CFG['stt_language']).split('-')[0].lower()}")
        t0 = time.perf_counter()
        try:
            async with websockets.connect(url, additional_headers={"xi-api-key": api_key()}, max_size=None,
                                          open_timeout=CONNECT_TIMEOUT, ping_interval=None) as ws:
                self.connect_seconds = time.perf_counter() - t0
                reader = asyncio.create_task(self._read(ws))
                try:
                    await self._send(ws)
                    await reader
                finally:
                    reader.cancel()
        except asyncio.CancelledError:
            self._set(error=RuntimeError("đã hủy"))
            raise
        except websockets.exceptions.InvalidStatus as e:
            body = e.response.body.decode("utf-8", "replace")[:200] if e.response.body else ""
            self._set(error=RuntimeError(f"HTTP {e.response.status_code} {body}"))
        except Exception as e:
            self._set(error=e)

    async def _send(self, ws: websockets.ClientConnection) -> None:
        held: Optional[bytes] = None  # giữ 1 gói: gói cuối phải mang cờ commit
        while True:
            item = await self._outbox.get()
            if item is _COMMIT:
                await ws.send(self._msg(held or b"\x00\x00" * 160, commit=True))
                return
            if held is not None:
                await ws.send(self._msg(held, commit=False))
            held = item  # type: ignore[assignment]

    @staticmethod
    def _msg(pcm: bytes, commit: bool) -> str:
        return json.dumps({"message_type": "input_audio_chunk", "audio_base_64": base64.b64encode(pcm).decode(),
                           "commit": commit, "sample_rate": 16000})

    async def _read(self, ws: websockets.ClientConnection) -> None:
        while not self._result.done():
            m = json.loads(await ws.recv())
            kind = m.get("message_type")
            if kind == "partial_transcript":
                if m.get("text"):
                    self.partials += 1
            elif kind == "committed_transcript":
                self._set(str(m.get("text") or "").strip())
            elif kind in _NO_SPEECH_ERRORS:
                self._set("")
            elif "error" in m or kind not in ("session_started", "committed_transcript_with_timestamps", "warning"):
                self._set(error=RuntimeError(f"{kind}: {m.get('error') or m}"))
        with suppress(Exception):
            await ws.close()
