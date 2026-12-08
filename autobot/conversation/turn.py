"""Xử lý trọn 1 lượt nói: lưu WAV chẩn đoán -> DSP + STT (song song: đoán giới tính) -> (làm mới ngữ cảnh nếu cần) -> pipeline AI + TTS.

Xưng hô (ưu tiên lần lượt): camera nhận ra người quen (autobot/vision) -> người đang trò chuyện (conversation/speaker_track:
nhận ra giọng / tiếp nối mạch trò chuyện / gần giống thì hỏi lại) -> đoán anh/chị theo giọng (audio/gender, mặc định tắt)."""
import asyncio
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

from fastapi import WebSocket

from autobot.audio.diagnostics import save_turn_wav
from autobot.audio import speaker
from autobot.audio.gender import GenderGuess, ai_hint, detect_gender_async
from autobot.audio.vad import CapturedSpeech
from autobot.config.store import CFG
from autobot.conversation import addressing, history, music, singing, speaker_track, voice_enroll, volume
from autobot.music import library
from autobot.conversation.pipeline import stream_ai_and_tts_clauses
from autobot.conversation.sessions import reset_session_if_stale
from autobot.core.audio_format import BYTES_PER_SECOND
from autobot.core.logger import write_log
from autobot.stt.recognizer import transcribe
from autobot.tts import expressive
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
    user_text: Optional[str] = None
    live = speech.live_stt
    if live is not None:  # đã nghe trong lúc người dùng nói -> chỉ chờ chữ chốt (~0.25s)
        user_text = await live.result()
        stt_name = f"ElevenLabs {live.model} realtime, mở {live.connect_seconds:.2f}s, {live.partials} partial"
    if user_text is None:  # không có phiên realtime / lỗi / quá hạn -> gửi cả đoạn như cũ
        user_text, stt_name = await asyncio.to_thread(transcribe, speech.pcm)
    stt_elapsed = time.perf_counter() - t_stt

    if not user_text:
        gender_task.cancel()
        speaker_task.cancel()
        await _handle_no_text(ctx, speech, stt_elapsed)
        return

    write_log("STT_DONE", f"Nhận diện giọng nói ({stt_name}) trong {stt_elapsed:.2f}s -> \"{user_text}\"")
    # Chế độ "chỉ trả lời khi được gọi": không gọi tên bot, không đang trò chuyện -> bỏ qua, không gọi AI
    decision = addressing.decide(user_text, ctx.session_state, ctx.vad_mode)
    if not decision.reply:
        gender_task.cancel()
        speaker_task.cancel()
        await _ignore_not_addressed(ctx, user_text, decision)
        return
    if CFG["reply_mode"] == addressing.MODE_NAME:
        write_log("ADDRESS", f"👂 Trả lời vì {decision.reason}")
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
    # Người đang trò chuyện: phát hiện đổi người, tiếp nối mạch trò chuyện, gần giống thì hỏi lại
    track = speaker_track.observe(ctx.session_state, spk) if CFG["speaker_recognition"] else None
    # Câu xưng tên trước đó chưa đủ rõ -> câu rõ này của giọng chưa quen dùng để ghi nhớ luôn
    track = voice_enroll.enroll_waiting(spk, track, ctx.session_state) or track

    # Vừa ghi nhớ giọng -> giữ hẳn hồ sơ tạm / gom thêm mẫu nếu câu rõ, cùng giọng; người quen nói rõ -> tự củng cố
    added = voice_enroll.collect_followup(spk, track, ctx.session_state)
    if added:
        write_log("VOICE", f"🗣️ Đã gom thêm 1 mẫu giọng cho {added} từ câu vừa nói")
    elif (added := voice_enroll.reinforce(spk)):
        write_log("VOICE", f"🗣️ Nhận ra rất chắc -> tự thêm 1 mẫu giọng cho {added}")

    # Ghi chú cho AI: xưng hô (camera -> giọng người quen -> giới tính) + quy tắc ghi nhớ giọng + âm lượng loa
    # + được chèn emoji cười khi giọng đọc ElevenLabs hiểu audio tags
    # (AI tự hiểu ý người dùng rồi chèn thẻ lệnh, không bắt lệnh bằng luật cứng)
    # + giờ hiện tại (AI không tự biết giờ)
    voice_hint = speaker_track.ai_hint(track) if track is not None else speaker.ai_hint(spk)
    if track is not None and track.status == "unknown" and guess is not None:
        voice_hint = ai_hint(guess)  # chưa nhận ra ai mà có đoán giới tính (nếu bật) -> xưng anh/chị theo giọng
    # Nhãn người nói gắn trước câu trong ngữ cảnh AI: nhiều người thay nhau nói thì AI biết câu nào của ai
    speaker_label = speaker_track.label(track, seen.name if seen is not None and seen.person_id else "")
    hint = "\n".join(h for h in (speaker_track.time_hint(), addressing.ai_rule(decision),
                                 presence.ai_hint(seen) or voice_hint or ai_hint(guess),
                                 speaker_track.label_rule() if speaker_label else "",
                                 voice_enroll.ai_rule(track, ctx.session_state), voice_enroll.memory_rule(),
                                 volume.ai_rule(volume.current_volume(ctx.device)),
                                 music.ai_rule(ctx.tts_enabled), singing.ai_rule(ctx.tts_enabled),
                                 expressive.ai_rule()) if h)
    gender_label = guess.label if guess else None
    volume_changed = False
    song_task: "Optional[asyncio.Task[singing.Song]]" = None
    music_query = ""
    music_task: "Optional[asyncio.Task]" = None
    found_track: Optional[library.Track] = None

    async def on_live_tags(tags) -> None:
        nonlocal volume_changed, song_task, music_query, music_task
        volume_changed |= await _apply_volume_tags(ctx, tags, user_text)
        if not ctx.tts_enabled:
            return
        # Thẻ mở nhạc / sáng tác: tìm-tải / tạo bài NGAY (song song với lúc bot đọc câu dẫn), phát sau câu trả lời
        if music_task is None and song_task is None and music.enabled():
            q = music.query_from_tags(tags)
            if q:
                music_query = q
                write_log("MUSIC", f"🔎 AI muốn mở bài \"{q}\" (câu: \"{user_text}\")")
                music_task = asyncio.create_task(asyncio.to_thread(library.find_or_fetch, q))
        if song_task is None and music_task is None and singing.enabled():
            req = singing.request_from_tags(tags)
            if req is not None:
                song_task = asyncio.create_task(singing.compose(req))

    async def on_reply_tags(tags, ai_said: bool):
        nonlocal found_track
        extra = voice_enroll.apply_tags(tags, spk, gender_label, ctx.session_state, ai_said)
        if music_task is not None:
            # Chờ kết quả tìm bài (câu dẫn vẫn đang được đọc); không thấy -> câu báo vào ngữ cảnh để AI hiểu lượt sau
            try:
                found_track, reason = await asyncio.wait_for(music_task, timeout=MUSIC_WAIT_SECONDS)
            except Exception as e:
                found_track, reason = None, f"{type(e).__name__}: {e}"
            if found_track is None:
                write_log("MUSIC", f"❌ Không mở được \"{music_query}\": {reason}")
                return music.not_found_reply(music_query, singing.enabled(), reason)
        if extra is None and not ai_said:  # AI chỉ trả về thẻ, không nói gì
            if found_track is not None:
                return f"Mình mở bài {music_query} nhé!"
            if song_task is not None:
                return "Nghe mình hát nhé!"
            if volume_changed:
                return "Dạ, đã chỉnh âm lượng xong."
        return extra

    # Chạy luồng cuốn chiếu: Gemini Stream tới đâu -> cắt Chunk mệnh đề -> TTS & gửi PCM về loa tới đó
    replied = await stream_ai_and_tts_clauses(
        websocket=ws,
        user_text=user_text,
        session_state=ctx.session_state,
        output_format=ctx.output_format,
        turn_start_time=turn_start_time,
        tts_enabled=ctx.tts_enabled,
        send_lead=ctx.send_lead,
        ai_hint=hint,
        speaker=speaker_label,
        voice_note=" · ".join(n for n in ((guess.note() if guess else ""), (spk.note() if spk else ""),
                                          (seen.note() if seen else "")) if n),
        on_reply_tags=on_reply_tags,
        on_live_tags=on_live_tags,
    )
    if found_track is not None:
        await _play_track(ctx, found_track)
    elif song_task is not None:
        await _play_song(ctx, song_task)
    # Bot vừa nói xong -> người dùng đáp tiếp trong ít giây tới không cần gọi tên; AI chọn im lặng -> đóng cửa sổ
    if replied:
        addressing.mark_replied(ctx.session_state)
    else:
        addressing.close_window(ctx.session_state)
    await ws.send_text("END_OF_TTS")


SONG_WAIT_SECONDS = 180  # chờ Eleven Music tạo bài tối đa
MUSIC_WAIT_SECONDS = 45  # chờ tìm + tải bài nhạc tối đa


async def _send_music(ctx: TurnContext, pcm: bytes, caption: str) -> None:
    ws = ctx.websocket
    await ws.send_text(f"AI:{caption}")
    if ctx.output_format == "pcm":
        await PacedPcmSender(ws, ctx.send_lead).send(pcm)
    else:
        await ws.send_bytes(pcm)


async def _play_track(ctx: TurnContext, track: "library.Track") -> None:
    try:
        pcm = await asyncio.to_thread(library.load_pcm, track)
    except OSError as e:
        write_log("MUSIC", f"❌ Không đọc được file bài \"{track.title}\": {e}")
        await _speak_short(ctx, "Xin lỗi, file bài hát bị lỗi, bạn thử bài khác nhé.")
        return
    write_log("MUSIC", f"🎵 Phát \"{track.title}\" ({track.source}{', ' + track.credit() if track.credit() else ''}, "
                       f"{len(pcm) / BYTES_PER_SECOND:.0f}s)")
    await _send_music(ctx, pcm, f"Đang phát: {track.title}")


async def _play_song(ctx: TurnContext, task: "asyncio.Task[singing.Song]") -> None:
    """Đọc xong câu dẫn -> chờ bài hát tạo xong -> phát ra loa. Không hát được thì đọc lời xin lỗi."""
    ws = ctx.websocket
    if not task.done():
        await ws.send_text("AI:Đang chuẩn bị bài hát...")
    t0 = time.perf_counter()
    try:
        song = await asyncio.wait_for(task, timeout=SONG_WAIT_SECONDS)
    except asyncio.TimeoutError:
        write_log("SING", f"❌ Tạo bài hát quá {SONG_WAIT_SECONDS}s -> bỏ")
        await _speak_short(ctx, "Xin lỗi, bài hát tạo lâu quá, bạn thử lại sau nhé.")
        return
    except Exception as e:
        write_log("SING", f"❌ Lỗi tạo bài hát: {type(e).__name__}: {e}")
        await _speak_short(ctx, "Xin lỗi, mình chưa tạo được bài hát lúc này, bạn thử lại sau nhé.")
        return
    if song.error or not song.pcm:
        await _speak_short(ctx, song.error or "Xin lỗi, mình chưa tạo được bài hát lúc này.")
        return

    dur = len(song.pcm) / BYTES_PER_SECOND
    source = "bài đã lưu" if song.cached else f"tạo trong {song.seconds:.1f}s"
    write_log("SING", f"🎵 Hát \"{song.request.title}\" ({source}, dài {dur:.1f}s, "
                      f"loa chờ thêm {time.perf_counter() - t0:.1f}s sau câu dẫn)")
    await _send_music(ctx, song.pcm, f"Đang hát: {song.request.title}")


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
                       + (f" | {res.clarity()}" if res.clarity() else "")
                       + (f" -> gọi \"{m.call}\"" if m.person_id else ""))
    return res


async def _ignore_not_addressed(ctx: TurnContext, user_text: str, decision: "addressing.Decision") -> None:
    """Câu không nói với bot: ghi log + Dashboard, không gửi gì cho AI / loa, mở lại mic"""
    write_log("ADDRESS", f"🙉 Bỏ qua \"{user_text}\": {decision.reason}")
    entry = history.add_turn(0, user_text)
    entry.update(turn="-", ai="🙉 (chưa gọi tên bot - bỏ qua)", latency="-")
    await ctx.websocket.send_text("END_OF_TTS")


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
