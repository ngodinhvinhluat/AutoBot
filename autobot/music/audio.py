"""Giải mã file nhạc (MP3 / OGG Vorbis / Opus / FLAC / WAV) -> PCM 16kHz mono, chuẩn hóa âm lượng, cắt độ dài."""
import io

import numpy as np

from autobot.core.audio_format import SAMPLE_RATE

PEAK_TARGET = 0.95
FADE_SECONDS = 2.0


def decode_to_pcm(data: bytes) -> bytes:
    """Mọi định dạng miniaudio / libsndfile đọc được -> PCM 16-bit 16kHz mono. Không đọc được -> ValueError."""
    try:
        import miniaudio  # MP3 / FLAC / WAV / Vorbis, tự đổi tần số
        d = miniaudio.decode(data, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=SAMPLE_RATE)
        return bytes(d.samples)
    except Exception:
        pass
    try:
        import soundfile as sf  # libsndfile: thêm Opus, MP3 (bản 1.1+)
        x, rate = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    except Exception as e:
        raise ValueError(f"không đọc được file âm thanh ({type(e).__name__})")
    x = x.mean(axis=1)
    if rate != SAMPLE_RATE and len(x):
        n_out = int(len(x) * SAMPLE_RATE / rate)
        x = np.interp(np.linspace(0, len(x) - 1, n_out), np.arange(len(x)), x)
    return np.clip(x * 32767, -32768, 32767).astype(np.int16).tobytes()


def normalize(pcm: bytes, peak: float = PEAK_TARGET) -> bytes:
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32)
    pk = float(np.max(np.abs(x))) if len(x) else 0.0
    if pk < 1.0:
        return pcm
    return np.clip(x * (peak * 32767 / pk), -32768, 32767).astype(np.int16).tobytes()


def trim(pcm: bytes, max_seconds: float, start: float = 0.0) -> bytes:
    """Đoạn [start, start + max_seconds]: vào nhẹ 0.3s (khi không bắt đầu từ đầu bài), nhỏ dần 2s cuối khi bị cắt"""
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16)
    n = int(max_seconds * SAMPLE_RATE)
    # bài ngắn: lùi điểm bắt đầu cho đủ max_seconds (VD bài 30s, lời từ giây 7 -> phát cả bài thay vì 23s)
    s = min(max(0, int(start * SAMPLE_RATE)), max(0, len(x) - n))
    if s == 0 and len(x) <= n:
        return pcm
    y = x[s:s + n].astype(np.float32)
    if s > 0:
        f = min(len(y), int(0.3 * SAMPLE_RATE))
        y[:f] *= np.linspace(0.0, 1.0, f, dtype=np.float32)
    if s + n < len(x):
        f = min(len(y), int(FADE_SECONDS * SAMPLE_RATE))
        y[-f:] *= np.linspace(1.0, 0.0, f, dtype=np.float32)
    return y.astype(np.int16).tobytes()


def seconds_of(pcm: bytes) -> float:
    return len(pcm) / 2 / SAMPLE_RATE
