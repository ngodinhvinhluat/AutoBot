"""Xử lý trọn 1 lượt nói: lưu WAV chẩn đoán -> DSP + STT (song song: đoán giới tính) -> (làm mới ngữ cảnh nếu cần) -> pipeline AI + TTS.

Xưng hô (ưu tiên lần lượt): camera nhận ra người quen (autobot/vision) -> giọng khớp người đã đăng ký (audio/speaker)
-> đoán anh/chị theo giọng (audio/gender)."""
import asyncio
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

from fastapi import WebSocket

from autobot.audio.diagnostics import save_turn_wav
from autobot.audio import speaker
from autobot.audio.gender import GenderGuess, ai_hint, detect_gender_async
from autobot.audio.vad import CapturedSpeech
from autobot.conversation import voice_enroll, volume
from autobot.conversation.pipeline import stream_ai_and_tts_clauses
from autobot.conversation.sessions import reset_session_if_stale
from autobot.core.audio_format import BYTES_PER_SECOND
from autobot.core.logger import write_log
from autobot.stt.recognizer import transcribe
from autobot.tts.playback import PacedPcmSender, boost_tts_pcm
from autobot.tts.synthesizer import synth_clause_pcm
from autobot.vision import presence

MIN_TURN_SECONDS = 0.35
GENDER_WAIT_SECONDS = 0.5  # chờ thêm tối đa sau khi STT xong (đoán giới tính, nhận diện người nói)
NOT_HEARD_SHORT = "Mình chưa nghe rõ, bạn nói lại nhé."


@dataclass
class TurnContext:
    """Thông tin kết nối cần cho 1 lượt nói"""
    websocket: WebSocket
    session_state: Dict[str, Any]
    output_format: str   # "pcm" (ESP32) hoặc "mp3"
    vad_mode: str        # "auto" hoặc "manual"
    send_lead: float
    tts_enabled: bool
    device: Optional[Dict[str, Any]] = None  # bản ghi thiết bị trong registry (mức âm lượng thiết bị báo lên...)
    device_key: str = ""  # mã thiết bị (?dev=) -> tìm camera gắn với thiết bị này


async def process_turn(ctx: TurnContext, speech: CapturedSpeech) -> None:
    """Thực thi chuỗi Bandpass DSP + AGC -> STT -> Streaming Gemini + Clause TTS -> Phát cuốn chiếu ra loa"""
    ws = ctx.websocket
    if len(speech.pcm) < int(BYTES_PER_SECOND * MIN_TURN_SECONDS):
        return

    save_turn_wav(speech.pcm)
    turn_start_time = time.perf_counter()

    # Báo hiệu Client chuẩn bị nhận luồng âm thanh (và tạm khóa thu Mic tránh vọng âm)
    await ws.send_text("START_OF_TTS")

    t_stt = time.perf_counter()
    # Đoán giới tính chạy SONG SONG với STT trên âm thanh gốc (~0.1s, STT mất 0.5-2s nên không thêm độ trễ)
    gender_task = asyncio.create_task(detect_gender_async(speech.pcm))
    # Nhận diện người nói (dấu giọng ECAPA, ~0.1-0.3s) cũng chạy song song, trên luồng riêng của nó
    speaker_task = asyncio.create_task(speaker.identify_async(speech.pcm))
    user_text, stt_name = await asyncio.to_thread(transcribe, speech.pcm)
    stt_elapsed = time.perf_counter() - t_stt

    if not user_text:
        gender_task.cancel()
        speaker_task.cancel()
        await _handle_no_text(ctx, speech, stt_elapsed)
        return

    write_log("STT_DONE", f"Nhận diện giọng nói ({stt_name}) trong {stt_elapsed:.2f}s -> \"{user_text}\"")
    guess = await _await_gender(gender_task)
    spk = await _await_speaker(speaker_task, ctx, user_text)
    # Ai đang đứng trước camera (bỏ phiếu trên vài giây gần nhất). Nhận ra người quen -> gọi theo tên, bỏ qua đoán giọng
    seen = presence.who_is_present(ctx.device_key)
    if seen is not None:
        write_log("FACE", f"Lượt này: camera {seen.camera} thấy {seen.note()[2:]}"
                          + (f" -> gọi \"{seen.call}\"" if seen.person_id else " -> xưng hô theo giọng"))
    # Gửi câu đã nhận diện xuống thiết bị (ESP32 hiển thị lên OLED "Bạn: ...")
    await ws.send_text(f"USER:{user_text}")

    reset_session_if_stale(ctx.session_state)

    # Vừa ghi nhớ giọng ở lượt trước -> gom thêm mẫu từ câu này nếu cùng giọng; người quen nói rõ -> tự củng cố
    added = voice_enroll.collect_followup(spk.vector if spk else None, ctx.session_state)
    if added:
        write_log("VOICE", f"🗣️ Đã gom thêm 1 mẫu giọng cho {added} từ câu vừa nói")
    elif (added := voice_enroll.reinforce(spk)):
        write_log("VOICE", f"🗣️ Nhận ra rất chắc -> tự thêm 1 mẫu giọng cho {added}")

    # Ghi chú cho AI: xưng hô (camera -> giọng người quen -> giới tính) + quy tắc ghi nhớ giọng + âm lượng loa
    # (AI tự hiểu ý người dùng rồi chèn thẻ lệnh, không bắt lệnh bằng luật cứng)
    hint = "\n".join(h for h in (presence.ai_hint(seen) or speaker.ai_hint(spk) or ai_hint(guess),
                                 voice_enroll.ai_rule(spk), volume.ai_rule(volume.current_volume(ctx.device))) if h)
    gender_label = guess.label if guess else None
    volume_changed = False

    async def on_live_tags(tags) -> None:
        nonlocal volume_changed
        volume_changed |= await _apply_volume_tags(ctx, tags, user_text)

    def on_reply_tags(tags, ai_said: bool):
        extra = voice_enroll.apply_tags(tags, spk, gender_label, ctx.session_state, ai_said)
        if extra is None and volume_changed and not ai_said:  # AI chỉ trả về thẻ, không nói gì
            return "Dạ, đã chỉnh âm lượng xong."
        return extra

    # Chạy luồng cuốn chiếu: Gemini Stream tới đâu -> cắt Chunk mệnh đề -> TTS & gửi PCM về loa tới đó
    await stream_ai_and_tts_clauses(
        websocket=ws,
        user_text=user_text,
        session_state=ctx.session_state,
        output_format=ctx.output_format,
        turn_start_time=turn_start_time,
        tts_enabled=ctx.tts_enabled,
        send_lead=ctx.send_lead,
        ai_hint=hint,
        voice_note=" · ".join(n for n in ((guess.note() if guess else ""), (spk.note() if spk else ""),
                                          (seen.note() if seen else "")) if n),
        on_reply_tags=on_reply_tags,
        on_live_tags=on_live_tags,
    )
    await ws.send_text("END_OF_TTS")


async def _await_gender(task: "asyncio.Task[Optional[GenderGuess]]") -> Optional[GenderGuess]:
    """Kết quả đoán giới tính; chưa xong sau GENDER_WAIT_SECONDS (máy chậm) thì bỏ qua cho lượt này"""
    try:
        guess = await asyncio.wait_for(task, timeout=GENDER_WAIT_SECONDS)
    except asyncio.TimeoutError:
        write_log("GENDER", f"Đoán giới tính chưa xong sau {GENDER_WAIT_SECONDS}s khi STT đã xong -> lượt này không xưng hô theo giọng")
        return None
    except Exception as e:
        write_log("GENDER", f"Lỗi đoán giới tính: {e}")
        return None
    if guess is not None:
        write_log("GENDER", f"Giọng {guess.note()} | đoạn {guess.seconds:.1f}s, {guess.ms:.0f} ms")
    return guess


async def _await_speaker(task: "asyncio.Task[Optional[speaker.SpeakerResult]]", ctx: TurnContext,
                         user_text: str) -> Optional[speaker.SpeakerResult]:
    """Kết quả nhận diện người nói (+ nhớ dấu giọng của lượt này để Dashboard chọn làm mẫu đăng ký)"""
    try:
        res = await asyncio.wait_for(task, timeout=GENDER_WAIT_SECONDS)
    except asyncio.TimeoutError:
        write_log("VOICE", f"Nhận diện người nói chưa xong sau {GENDER_WAIT_SECONDS}s khi STT đã xong -> bỏ qua lượt này")
        return None
    except Exception as e:
        write_log("VOICE", f"Lỗi nhận diện người nói: {e}")
        return None
    if res is None:
        return None
    m = res.match
    device = str((ctx.device or {}).get("name") or ctx.device_key or "")
    speaker.remember_turn(user_text, device, res)
    write_log("VOICE", f"Giọng {res.note()} | cách biệt {m.margin:.2f} | đoạn {res.seconds:.1f}s, {res.ms:.0f} ms"
                       + (f" -> gọi \"{m.call}\"" if m.person_id else ""))
    return res


async def _handle_no_text(ctx: TurnContext, speech: CapturedSpeech, stt_elapsed: float) -> None:
    """STT không ra chữ: chế độ auto coi là tạp âm và bỏ qua; chế độ manual báo người dùng nói lại"""
    ws = ctx.websocket
    if ctx.vad_mode == "auto":
        write_log(
            "NOISE_IGNORED",
            f"Bỏ qua tạp âm không có chữ (Thời lượng: {speech.spoken_sec:.2f}s | MaxRMS: {speech.max_rms} | "
            f"MaxPeak: {speech.max_peak} | STT: {stt_elapsed:.2f}s)",
        )
        await ws.send_text("END_OF_TTS")
        return

    await _speak_short(ctx, NOT_HEARD_SHORT)
    await ws.send_text("END_OF_TTS")


async def _speak_short(ctx: TurnContext, display: str, spoken: str = "") -> None:
    """Đọc 1 câu ngắn (không qua AI). display: chữ hiện OLED/Dashboard; spoken: chữ đưa vào bộ đọc (mặc định = display)"""
    ws = ctx.websocket
    if ctx.output_format == "pcm" or not ctx.tts_enabled:
        await ws.send_text(f"AI:{display}")
    if not ctx.tts_enabled:
        return
    pcm_response, _ = await synth_clause_pcm(spoken or display)
    if ctx.output_format == "pcm":
        pcm_response, _, _, _ = boost_tts_pcm(pcm_response)
        await PacedPcmSender(ws, ctx.send_lead).send(pcm_response)
    else:
        await ws.send_bytes(pcm_response)


async def _apply_volume_tags(ctx: TurnContext, tags, user_text: str) -> bool:
    """Thẻ [[AM_LUONG: n]] AI chèn -> gửi "VOL:<mức>" xuống thiết bị ngay (trước câu xác nhận). True nếu đã đổi mức"""
    current = volume.current_volume(ctx.device)
    if current is None:
        return False
    changed = False
    for tag in tags:
        if tag.kind != volume.TAG_VOLUME:
            continue
        target = volume.target_from_tag(tag, current)
        if target is None:
            write_log("VOLUME", f"⚠️ AI chèn thẻ âm lượng không hợp lệ: {tag.args}")
            continue
        write_log("VOLUME", f"🔊 AI chỉnh âm lượng theo câu \"{user_text}\": {current}% -> {target}%")
        if target != current:
            await ctx.websocket.send_text(f"VOL:{target}")
            ctx.device["volume"] = current = target
            changed = True
    return changed
