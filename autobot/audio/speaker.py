"""
Nhận diện NGƯỜI NÓI qua giọng (chạy trên server, không gọi API) -> AI gọi đúng tên / cách gọi đã đăng ký.

Model: ECAPA-TDNN của SpeechBrain (speechbrain/spkrec-ecapa-voxceleb, Apache-2.0), bản ONNX kenrunio/transcriber-speaker-onnx
(đã gói sẵn bước tính đặc trưng fbank). Vào: float32 [1, samples] 16kHz + lens [1]; ra: dấu giọng 192 số.

Đo trên VIVOS (24 người Việt, 12 câu/người ~3s; 18 người đăng ký 4 câu, 6 người lạ), ngưỡng 0.65 + cách biệt 0.10:
- sạch: người quen đúng tên 94%, nhầm người khác 0%, không nhận ra 6%; người lạ bị nhận nhầm 4%.
- nhiễu 10dB + lọc 150Hz (giống ESP32): đúng 86%, nhầm 0%, không nhận ra 14%; người lạ bị nhận nhầm 10%.
Không nhận ra -> quay về đoán anh/chị theo giọng (autobot/audio/gender.py). KHÔNG dùng để xác thực / phân quyền:
phát lại bản ghi âm là qua mặt được.

Dashboard đăng ký bằng LƯỢT NÓI THẬT qua thiết bị (đúng mic, đúng phòng): server nhớ dấu giọng RECENT_TURNS lượt gần
nhất (chỉ trong RAM, không lưu âm thanh); người dùng chọn lượt nào là của ai -> voice_db.add_sample.
"""
import asyncio
import hashlib
import secrets
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Deque, Dict, List, Optional

import numpy as np

from autobot.audio import speech_check, voice_db
from autobot.config.store import CFG
from autobot.core.audio_format import SAMPLE_RATE
from autobot.core.logger import write_log

MODEL_REPO = "kenrunio/transcriber-speaker-onnx"
MODEL_REVISION = "4467ef1f92829ca0ff4bbdaa70d31f7d7d25c12c"  # ghim commit
MODEL_FILE = "ecapa-any-length.onnx"
MODEL_SHA256 = "700b63064ee98981186f59f247d28e56f7f6ab265d8b50ebb450db5a8ce21dc7"

WINDOW_SECONDS = 4.0     # đoạn to nhất tối đa 4s (đủ chính xác, ~0.1-0.3s suy luận)
MIN_SECONDS = 1.0        # ngắn hơn thì không tính dấu giọng
# Độ rõ tiếng người (audio/speech_check.py): dưới mức này dấu giọng chủ yếu là tiếng nền
TRACK_MIN_SPEECH, TRACK_MIN_RATIO = 0.6, 0.20     # dùng để nhận ra / theo dõi người nói
SAMPLE_MIN_SPEECH, SAMPLE_MIN_RATIO = 1.0, 0.35   # dùng làm MẪU giọng (ghi nhớ, gom thêm, củng cố)
RECENT_TURNS = 30        # số lượt gần nhất giữ dấu giọng trong RAM cho Dashboard đăng ký
_THREADS = 2
_RETRY_SECONDS = 600

# 1 luồng riêng cố định: cờ denormal-as-zero của onnxruntime chỉ có ở luồng tạo session (xem audio/gender.py)
_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="speaker")
_session: Optional[Any] = None
_load_lock = threading.Lock()
_last_fail = 0.0
_recent: Deque[Dict[str, Any]] = deque(maxlen=RECENT_TURNS)
_recent_lock = threading.Lock()


@dataclass
class SpeakerResult:
    vector: np.ndarray
    match: voice_db.Match
    seconds: float
    ms: float
    speech: Optional[float] = None   # số giây có tiếng người (None = không chấm được -> coi như rõ)
    ratio: Optional[float] = None    # tỉ lệ khung có tiếng người

    def _clear(self, min_speech: float, min_ratio: float) -> bool:
        return self.speech is None or (self.speech >= min_speech and (self.ratio or 0.0) >= min_ratio)

    @property
    def usable(self) -> bool:
        """Đủ tiếng người để nhận ra / theo dõi người nói"""
        return self._clear(TRACK_MIN_SPEECH, TRACK_MIN_RATIO)

    @property
    def sample_ok(self) -> bool:
        """Đủ rõ để lưu làm mẫu giọng"""
        return self._clear(SAMPLE_MIN_SPEECH, SAMPLE_MIN_RATIO)

    def clarity(self) -> str:
        if self.speech is None:
            return ""
        flag = "" if self.sample_ok else (" ⚠️ chưa đủ rõ để làm mẫu" if self.usable else " ⚠️ quá ít tiếng người -> không dùng")
        return f"tiếng người {self.speech:.1f}s ({self.ratio * 100:.0f}%){flag}"

    def note(self) -> str:
        """Ghi chú ngắn cho log / Dashboard"""
        m = self.match
        if m.person_id:
            return f"🗣️ {m.name} ({m.score:.2f})"
        if m.name:
            return f"🗣️ người lạ (giống {m.name} nhất {m.score:.2f})"
        return "🗣️ người lạ"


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
    x = np.zeros((1, int(SAMPLE_RATE * 3)), np.float32)
    t1 = time.perf_counter()
    sess.run(None, {"wav": x, "lens": np.ones(1, np.float32)})
    write_log("VOICE", f"Đã nạp model nhận diện người nói trong {t1 - t0:.1f}s, suy luận 3s mất {(time.perf_counter() - t1) * 1000:.0f} ms")
    speech_check.get_session()  # nạp luôn model phát hiện tiếng người (cùng luồng), lỗi thì chỉ bỏ qua kiểm tra độ rõ
    return sess


def get_session(blocking: bool = True) -> Optional[Any]:
    global _session, _last_fail
    if _session is not None:
        return _session
    if _last_fail and time.monotonic() - _last_fail < _RETRY_SECONDS:
        return None
    if not _load_lock.acquire(blocking=blocking):
        return None
    try:
        if _session is None:
            try:
                _session = _load()
            except Exception as e:
                _last_fail = time.monotonic()
                write_log("VOICE", f"Không nạp được model nhận diện người nói: {e} -> thử lại sau {_RETRY_SECONDS // 60} phút")
        return _session
    finally:
        _load_lock.release()


def is_ready() -> bool:
    return _session is not None


def preload_in_background() -> None:
    if _session is None:
        _EXECUTOR.submit(get_session)


def _loudest_window(x: np.ndarray, seconds: float) -> np.ndarray:
    n = int(seconds * SAMPLE_RATE)
    if len(x) <= n:
        return x
    hop = SAMPLE_RATE // 10
    energy = np.add.reduceat(x * x, np.arange(0, len(x) - hop + 1, hop))
    k = int(np.argmax(np.convolve(energy, np.ones(int(seconds * 10)), "valid")))
    return x[k * hop:k * hop + n]


def _embed_and_match(raw_pcm: bytes) -> Optional[SpeakerResult]:
    if not CFG["speaker_recognition"]:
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
    e = sess.run(None, {"wav": seg[None, :], "lens": np.ones(1, np.float32)})[0].reshape(-1)
    ms = (time.perf_counter() - t0) * 1000
    v = (e / (np.linalg.norm(e) + 1e-9)).astype(np.float32)
    margin = float(CFG["speaker_margin"])
    if len(x) < float(CFG["speaker_short_seconds"]) * SAMPLE_RATE:  # câu ngắn: dấu giọng kém chắc -> đòi cách biệt lớn hơn
        margin = max(margin, float(CFG["speaker_short_margin"]))
    m = voice_db.match(v, float(CFG["speaker_match_threshold"]), margin)
    stats = speech_check.speech_stats(x)
    res = SpeakerResult(v, m, len(seg) / SAMPLE_RATE, ms, *(stats or (None, None)))
    if not res.usable and m.person_id:  # quá ít tiếng người: dấu giọng chủ yếu là tiếng nền -> không nhận là ai
        res.match = voice_db.Match(None, m.name, "", m.score, m.margin)
    res.ms = (time.perf_counter() - t0) * 1000
    return res


async def identify_async(raw_pcm: bytes) -> Optional[SpeakerResult]:
    """Âm thanh GỐC 1 lượt -> dấu giọng + người khớp. None = tắt / quá ngắn / model chưa sẵn sàng"""
    return await asyncio.get_running_loop().run_in_executor(_EXECUTOR, _embed_and_match, raw_pcm)


def remember_turn(text: str, device: str, result: SpeakerResult) -> str:
    """Giữ dấu giọng của lượt vừa nói (RAM) để Dashboard chọn làm mẫu đăng ký. Trả về turn_id"""
    turn_id = secrets.token_hex(6)
    m = result.match
    with _recent_lock:
        _recent.append({
            "turn_id": turn_id, "time": time.strftime("%H:%M:%S"), "ts": time.time(), "text": text, "device": device,
            "seconds": round(result.seconds, 1), "match": m.name if m.person_id else "",
            "best": m.name, "score": round(m.score, 3), "vector": result.vector,
        })
    return turn_id


def recent_turns(n: int = RECENT_TURNS) -> List[Dict[str, Any]]:
    """Các lượt gần nhất có dấu giọng, MỚI NHẤT TRƯỚC (không kèm vector)"""
    with _recent_lock:
        items = list(_recent)[-n:]
    return [{k: v for k, v in it.items() if k != "vector"} for it in reversed(items)]


def turn_vector(turn_id: str) -> Optional[np.ndarray]:
    with _recent_lock:
        it = next((t for t in _recent if t["turn_id"] == turn_id), None)
    return None if it is None else it["vector"]


def ai_hint(result: Optional[SpeakerResult]) -> str:
    """Ghi chú gửi kèm câu nói cho AI khi giọng khớp người quen. Người lạ -> "" (để đoán giới tính quyết định)"""
    if result is None or result.match.person_id is None:
        return ""
    m = result.match
    return (f'[Ghi chú hệ thống, không đọc ra: bạn nhận ra giọng người đang nói là người quen {m.name}. '
            f'Gọi người dùng là "{m.call}" và xưng hô cho hợp; thỉnh thoảng gọi tên cho thân mật, đừng lặp ở mọi câu. '
            f'Mỗi lượt có thể là người khác nên chỉ theo ghi chú của lượt này. '
            f'Tuyệt đối không nói mình "được báo", "có ghi chú", không nhắc tới nhận diện giọng nói.]')
