"""
Đoán giới tính người nói từ âm thanh mỗi lượt (chạy trên server, không gọi API) -> AI xưng "anh" / "chị" / "bạn".

Model: ECAPA-TDNN phân loại nam/nữ (JaesungHuh/voice-gender-classifier, MIT), bản ONNX cerebrimceo/voice-gender-ecapa.
Đầu vào float32 [1, samples] 16kHz mono, đầu ra logits [nam, nữ]. Tải 1 lần (~63MB) vào cache HuggingFace.

Đo trên 120 câu tiếng Việt người thật (FLEURS vi, 60 nam / 60 nữ), cắt 3s to nhất:
- nữ >= 0.90 / nam < 0.50: kết luận ~90% lượt, đúng 100% (sạch) / 98% (nhiễu 10dB); còn lại xưng "bạn".
- Model hay đẩy giọng nam tiếng Việt lên 0.5-0.8 nhưng gần như không kéo giọng nữ xuống -> ngưỡng nữ cao, ngưỡng nam thấp.

LƯU Ý TỐC ĐỘ: ~62% trọng số khối attention là số denormal (~1e-38). CPU Intel tính số denormal chậm hàng chục lần
(3s âm thanh: ~1.5s thay vì ~0.1s). Bật session.set_denormal_as_zero + intra_op_num_threads >= 2 (cờ này chỉ áp
dụng cho luồng của thread pool) -> ~60ms / 3s trên i7-7700, kết quả giữ nguyên.
Cờ DAZ là thiết lập RIÊNG TỪNG LUỒNG và chỉ được bật ở luồng TẠO session: gọi run() từ luồng khác (asyncio.to_thread)
lại chậm ~790ms. Vì vậy nạp + suy luận đều chạy trên 1 luồng riêng cố định (_EXECUTOR).
"""
import asyncio
import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np

from autobot.config.store import CFG
from autobot.core.audio_format import SAMPLE_RATE
from autobot.core.logger import write_log

MODEL_REPO = "cerebrimceo/voice-gender-ecapa"
MODEL_REVISION = "78078cef33d0cb34b49ecbe34c1b37073713b304"  # ghim commit: không tự nhận bản khác
MODEL_FILE = "ecapa_gender.onnx"
MODEL_SHA256 = "39776e6bbd3af6649973e670aaca03f6b0913e060184737d2ea37bff895efb99"

WINDOW_SECONDS = 3.0      # chỉ đưa vào model đoạn 3s to nhất của lượt nói
MIN_SECONDS = 0.8         # ngắn hơn thì không đoán
_THREADS = 2              # >= 2 để cờ denormal-as-zero có tác dụng (xem docstring)
_RETRY_SECONDS = 600      # tải / nạp lỗi -> thử lại sau 10 phút

_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gender")
_session: Optional[Any] = None
_load_lock = threading.Lock()
_last_fail = 0.0


@dataclass
class GenderGuess:
    p_female: float
    label: Optional[str]   # "female" / "male" / None (chưa chắc)
    seconds: float         # độ dài đoạn đã đưa vào model
    ms: float              # thời gian suy luận

    def note(self) -> str:
        """Ghi chú ngắn cho log / Dashboard"""
        sym = {"female": "♀ nữ", "male": "♂ nam"}.get(self.label or "", "? chưa chắc")
        return f"{sym} (P nữ {self.p_female:.2f})"


def _load() -> Any:
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download

    t0 = time.perf_counter()
    path = hf_hub_download(MODEL_REPO, MODEL_FILE, revision=MODEL_REVISION)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    if h.hexdigest() != MODEL_SHA256:
        raise RuntimeError(f"sai SHA-256 ({h.hexdigest()[:12]}…), không dùng file {path}")
    so = ort.SessionOptions()
    so.intra_op_num_threads = _THREADS
    so.inter_op_num_threads = 1
    so.add_session_config_entry("session.set_denormal_as_zero", "1")
    sess = ort.InferenceSession(path, so, providers=["CPUExecutionProvider"])
    # Chạy thử 3s để đo tốc độ thật trên máy này (và làm nóng)
    x = np.zeros((1, int(SAMPLE_RATE * WINDOW_SECONDS)), np.float32)
    t1 = time.perf_counter()
    sess.run(None, {"audio": x})
    write_log("GENDER", f"Đã nạp model đoán giới tính trong {t1 - t0:.1f}s, suy luận 3s mất {(time.perf_counter() - t1) * 1000:.0f} ms")
    return sess


def get_session(blocking: bool = True) -> Optional[Any]:
    """Model đã nạp; chưa có thì nạp (blocking=False: đang có luồng khác nạp thì trả None ngay)"""
    global _session, _last_fail
    if _session is not None:
        return _session
    if time.monotonic() - _last_fail < _RETRY_SECONDS and _last_fail:
        return None
    if not _load_lock.acquire(blocking=blocking):
        return None
    try:
        if _session is None:
            try:
                _session = _load()
            except Exception as e:
                _last_fail = time.monotonic()
                write_log("GENDER", f"Không nạp được model đoán giới tính: {e} -> tạm không xưng hô theo giọng, "
                                    f"thử lại sau {_RETRY_SECONDS // 60} phút")
        return _session
    finally:
        _load_lock.release()


def preload_in_background() -> None:
    """Nạp model ở luồng nền (lần đầu phải tải ~63MB) để lượt nói không phải chờ"""
    if _session is None:
        _EXECUTOR.submit(get_session)


def _loudest_window(x: np.ndarray, seconds: float) -> np.ndarray:
    """Đoạn `seconds` giây có năng lượng lớn nhất (bước 0.1s)"""
    n = int(seconds * SAMPLE_RATE)
    if len(x) <= n:
        return x
    hop = SAMPLE_RATE // 10
    energy = np.add.reduceat(x * x, np.arange(0, len(x) - hop + 1, hop))
    w = int(seconds * 10)
    k = int(np.argmax(np.convolve(energy, np.ones(w), "valid")))
    return x[k * hop:k * hop + n]


def detect_gender(raw_pcm: bytes) -> Optional[GenderGuess]:
    """
    Âm thanh GỐC (chưa lọc thông dải: bộ lọc 300Hz cắt mất tần số cơ bản giọng nam) của 1 lượt -> GenderGuess.
    None = tắt tính năng / đoạn quá ngắn / model chưa sẵn sàng (đang tải thì không chờ, lượt này không xưng hô).
    """
    if not CFG["gender_detect"]:
        return None
    x = np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if len(x) < MIN_SECONDS * SAMPLE_RATE:
        return None
    sess = get_session(blocking=False)
    if sess is None:
        preload_in_background()
        return None
    seg = _loudest_window(x, WINDOW_SECONDS)
    t0 = time.perf_counter()
    logits = sess.run(None, {"audio": seg[None, :]})[0][0]
    ms = (time.perf_counter() - t0) * 1000
    e = np.exp(logits - logits.max())
    p = float(e[1] / e.sum())
    if p >= float(CFG["gender_female_threshold"]):
        label = "female"
    elif p < float(CFG["gender_male_threshold"]):
        label = "male"
    else:
        label = None
    return GenderGuess(p, label, len(seg) / SAMPLE_RATE, ms)


async def detect_gender_async(raw_pcm: bytes) -> Optional[GenderGuess]:
    """detect_gender chạy trên luồng riêng của model (luồng có cờ denormal-as-zero)"""
    return await asyncio.get_running_loop().run_in_executor(_EXECUTOR, detect_gender, raw_pcm)


def ai_hint(guess: Optional[GenderGuess]) -> str:
    """Ghi chú gửi kèm câu nói cho AI. Không đoán được (tắt / lỗi) -> "" (không thêm gì)"""
    if guess is None:
        return ""
    if guess.label == "female":
        who = 'giọng người đang nói nghe như nữ: gọi người dùng là "chị"'
    elif guess.label == "male":
        who = 'giọng người đang nói nghe như nam: gọi người dùng là "anh"'
    else:
        who = 'chưa rõ người đang nói là nam hay nữ: gọi người dùng là "bạn"'
    return (f"[Ghi chú hệ thống, không đọc ra: {who}. Mỗi lượt có thể là người khác nên chỉ theo ghi chú của lượt này. "
            f"Người dùng tự xưng hoặc muốn được gọi khác thì cứ theo họ, không giải thích. "
            f"Không nhắc tới ghi chú hay việc nhận diện giọng.]")
