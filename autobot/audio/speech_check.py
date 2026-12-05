"""
Chấm ĐỘ RÕ TIẾNG NGƯỜI của 1 lượt nói (Silero VAD v6.3, MIT, ONNX ~2MB, chạy server) -> quyết định có dùng dấu giọng
của lượt đó hay không.

Vì sao cần: đứng xa thiết bị / phòng ồn thì máy nhận chữ vẫn nghe ra lời (thậm chí "nghe" ra chữ từ tiếng ồn), nhưng
dấu giọng khi đó chủ yếu là TIẾNG NỀN -> mọi câu giống nhau 0.3-0.5, tiếng ồn cũng giống người đang nói.
Gặp thật 05/12 17:2x: câu đăng ký "Tôi là Thu Tuyết" chỉ có 10% khung có tiếng người, câu của Luật 19% (chỉ giống hồ sơ
của chính Luật 0.22), trong khi Luật nói gần lúc 15h: 53-71%.

Đo trên 140 lượt (04-05/12, mic ESP32):
- dùng để nhận / theo dõi người nói: >= 0.6s tiếng người và >= 20% -> 98% lượt nhận ra chắc vẫn qua
- dùng làm MẪU giọng (ghi nhớ, gom thêm, củng cố): >= 1.0s và >= 35% -> 81% lượt tốt qua; đoạn 17:2x chỉ 1/9 câu qua
Chỉ lấy khung có tiếng người để tính dấu giọng thì KHÔNG tốt hơn (cùng người: trung vị 0.48 -> 0.41) nên không làm.
"""
import hashlib
import os
import threading
import time
import urllib.request
from typing import Any, Optional, Tuple

import numpy as np

from autobot.core.audio_format import SAMPLE_RATE
from autobot.core.logger import write_log
from autobot.core.paths import DATA_DIR

MODEL_COMMIT = "57053ec6ef95ab4704d380e3ff5b98c2f093586c"  # ghim commit "v6.3 models"
MODEL_URL = (f"https://raw.githubusercontent.com/snakers4/silero-vad/{MODEL_COMMIT}"
             f"/src/silero_vad/data/silero_vad.onnx")
MODEL_SHA256 = "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"
MODEL_PATH = os.path.join(DATA_DIR, "cache", "silero_vad", f"silero_vad-{MODEL_COMMIT[:8]}.onnx")

CHUNK = 512          # 32ms ở 16kHz (cỡ khung bắt buộc của Silero 16kHz)
CONTEXT = 64         # Silero v5+: ghép 64 mẫu cuối của khung trước vào đầu khung sau
SPEECH_PROB = 0.5
_RETRY_SECONDS = 600

_session: Optional[Any] = None
_lock = threading.Lock()
_last_fail = 0.0


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _load() -> Any:
    import onnxruntime as ort

    t0 = time.perf_counter()
    if not os.path.exists(MODEL_PATH) or _sha256(MODEL_PATH) != MODEL_SHA256:
        os.makedirs(os.path.dirname(MODEL_PATH), exist_ok=True)
        tmp = MODEL_PATH + ".part"
        with urllib.request.urlopen(MODEL_URL, timeout=30) as r, open(tmp, "wb") as f:
            f.write(r.read())
        got = _sha256(tmp)
        if got != MODEL_SHA256:
            os.remove(tmp)
            raise RuntimeError(f"sai SHA-256 ({got[:12]}…)")
        os.replace(tmp, MODEL_PATH)
    so = ort.SessionOptions()
    so.intra_op_num_threads = 1
    so.inter_op_num_threads = 1
    so.add_session_config_entry("session.set_denormal_as_zero", "1")
    sess = ort.InferenceSession(MODEL_PATH, so, providers=["CPUExecutionProvider"])
    write_log("VOICE", f"Đã nạp model phát hiện tiếng người (Silero VAD) trong {time.perf_counter() - t0:.1f}s")
    return sess


def get_session() -> Optional[Any]:
    """Gọi trong luồng nhận diện người nói. Lỗi tải -> None (coi như không chấm được, thử lại sau 10 phút)"""
    global _session, _last_fail
    if _session is not None:
        return _session
    if _last_fail and time.monotonic() - _last_fail < _RETRY_SECONDS:
        return None
    with _lock:
        if _session is None:
            try:
                _session = _load()
            except Exception as e:
                _last_fail = time.monotonic()
                write_log("VOICE", f"Không nạp được model phát hiện tiếng người: {e} -> tạm bỏ qua kiểm tra độ rõ")
        return _session


def speech_stats(x: np.ndarray) -> Optional[Tuple[float, float]]:
    """Âm thanh float32 16kHz -> (số giây có tiếng người, tỉ lệ khung có tiếng người). None = không chấm được"""
    sess = get_session()
    if sess is None or len(x) < CHUNK:
        return None
    state = np.zeros((2, 1, 128), np.float32)
    ctx = np.zeros(CONTEXT, np.float32)
    sr = np.array(SAMPLE_RATE, np.int64)
    speech = total = 0
    for i in range(0, len(x) - CHUNK + 1, CHUNK):
        chunk = x[i:i + CHUNK]
        prob, state = sess.run(None, {"input": np.concatenate([ctx, chunk])[None, :], "state": state, "sr": sr})
        ctx = chunk[-CONTEXT:]
        total += 1
        speech += float(prob.reshape(-1)[0]) > SPEECH_PROB
    return speech * CHUNK / SAMPLE_RATE, speech / total
