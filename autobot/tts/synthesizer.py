"""Điểm vào chung để tổng hợp 1 mệnh đề thành PCM 16kHz theo bộ tổng hợp đang chọn trên Dashboard."""
import asyncio
import threading
from contextlib import aclosing
from typing import AsyncIterator, Callable, Iterator, Optional

from autobot.config.store import CFG
from autobot.core.logger import write_log
from autobot.tts.edge_engine import mp3_to_pcm_bytes, text_to_speech_bytes
from autobot.tts.elevenlabs_engine import elevenlabs_stream_pcm, elevenlabs_synth_pcm
from autobot.tts.elevenlabs_ws import DialogueSession
from autobot.tts.expressive import speech_text
from autobot.tts.vieneu_engine import vieneu_stream_pcm, vieneu_synth_pcm


async def synth_clause_pcm(text: str) -> tuple[bytes, str]:
    """Tổng hợp 1 mệnh đề thành PCM 16kHz (VieNeu/ElevenLabs lỗi -> dự phòng Edge/gTTS). Trả về (pcm, tên engine)"""
    text = speech_text(text)  # emoji -> [laughs]... (model hiểu thẻ) hoặc bỏ đi
    if not text:
        return b"", ""
    if CFG["tts_engine"] == "elevenlabs":
        pcm = await asyncio.to_thread(elevenlabs_synth_pcm, text)
        if pcm:
            return pcm, f"ElevenLabs ({CFG['elevenlabs_model']})"
    if CFG["tts_engine"] == "vieneu":
        pcm = await asyncio.to_thread(vieneu_synth_pcm, text)
        if pcm:
            return pcm, f"VieNeu ({CFG['vieneu_voice']})"
    mp3_bytes, engine_name = await text_to_speech_bytes(text)
    if not mp3_bytes:
        return b"", engine_name
    return await asyncio.to_thread(mp3_to_pcm_bytes, mp3_bytes), engine_name


async def _iterate_in_thread(gen_fn: Callable[[str, threading.Event], Iterator[bytes]], text: str) -> AsyncIterator[bytes]:
    """Chạy generator đồng bộ (nặng CPU) ở luồng riêng, chuyển từng mẩu về event loop ngay khi có"""
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue()
    stop = threading.Event()
    done = object()

    def put(item: object) -> None:
        try:
            loop.call_soon_threadsafe(q.put_nowait, item)
        except RuntimeError:  # event loop đã đóng (tắt server)
            stop.set()

    def run() -> None:
        try:
            for item in gen_fn(text, stop):
                put(item)
        finally:
            put(done)

    loop.run_in_executor(None, run)
    try:
        while True:
            item = await q.get()
            if item is done:
                break
            yield item
    finally:
        stop.set()  # người nhận dừng giữa chừng (mất kết nối...) -> luồng tổng hợp dừng ở mẩu kế tiếp


async def stream_clause_pcm(text: str, ws_session: Optional[DialogueSession] = None) -> AsyncIterator[tuple[bytes, str, bool]]:
    """
    Tổng hợp 1 mệnh đề, trả dần từng mẩu (pcm 16kHz, tên engine, có_phải_stream).
    ws_session: kết nối WebSocket ElevenLabs mở sẵn cho lượt này (nhanh hơn REST); lỗi trước mẩu đầu -> REST.
    VieNeu / ElevenLabs + bật "phát dần": nhiều mẩu nhỏ ngay khi tạo ra. Còn lại (Edge/gTTS, hoặc stream lỗi
    trước khi ra mẩu nào): 1 mẩu duy nhất chứa cả mệnh đề.
    """
    text = speech_text(text)
    if not text:
        return
    if ws_session is not None and not ws_session.dead and CFG["tts_engine"] == "elevenlabs":
        got_any = False
        try:
            async with aclosing(ws_session.stream(text)) as chunks:
                async for pcm in chunks:
                    got_any = True
                    yield pcm, ws_session.engine_name, True
        except Exception as e:
            write_log("TTS_WARN", f"ElevenLabs WebSocket chưa dùng được cho mệnh đề này ({type(e).__name__}: {e}) -> REST")
        if got_any:
            return
    engine = CFG["tts_engine"]
    if CFG["tts_stream"] and engine in ("vieneu", "elevenlabs"):
        if engine == "vieneu":
            gen_fn, name = vieneu_stream_pcm, f"VieNeu ({CFG['vieneu_voice']}, stream)"
        else:
            gen_fn, name = elevenlabs_stream_pcm, f"ElevenLabs ({CFG['elevenlabs_model']}, stream)"
        got_any = False
        async for pcm in _iterate_in_thread(gen_fn, text):
            got_any = True
            yield pcm, name, True
        if got_any:
            return
    pcm, name = await synth_clause_pcm(text)
    if pcm:
        yield pcm, name, False
