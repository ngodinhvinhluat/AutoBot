"""
Nhận diện khuôn mặt trên server bằng 2 model ONNX của OpenCV Zoo (chạy CPU, không gọi API):
- YuNet (MIT, ~230KB): tìm khuôn mặt + 5 điểm mốc (mắt, mũi, khóe miệng).
- SFace (Apache-2.0, ~37MB): khuôn mặt đã căn thẳng 112x112 -> vector đặc trưng 128 số. Cùng người -> cosine cao.

Client camera (face_client.py) chỉ gửi ẢNH MẶT ĐÃ CẮT (~224x224 JPEG). Server chạy lại YuNet trên ảnh nhỏ đó để lấy
điểm mốc (~2ms), căn thẳng rồi trích đặc trưng. Ảnh không được lưu, chỉ giữ vector đặc trưng (xem face_db.py).

Model tải 1 lần vào cache HuggingFace (ghim commit + kiểm SHA-256). Đối tượng cv2.dnn không an toàn đa luồng ->
nạp + suy luận đều chạy trên 1 luồng riêng (_EXECUTOR), giống gender.py.
"""
import asyncio
import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Optional, Tuple

import numpy as np

from autobot.core.logger import write_log

_MODELS = {
    "det": ("opencv/face_detection_yunet", "3cc26e7f1014a5ee5d74a42acee58bafc9d0a310",
            "face_detection_yunet_2023mar.onnx", "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "rec": ("opencv/face_recognition_sface", "3d7082438a6e4551e840c9b2bb60b71e8da4b524",
            "face_recognition_sface_2021dec.onnx", "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
}

DETECT_SCORE = 0.7          # độ tin cậy tối thiểu để coi là khuôn mặt
ENROLL_SCORE = 0.85         # ảnh dùng để đăng ký phải rõ hơn
MAX_SIDE = 1280             # ảnh tải lên lớn hơn thì thu nhỏ trước khi tìm mặt
MAX_IMAGE_BYTES = 8 * 1024 * 1024
_RETRY_SECONDS = 600

_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="face")
_models: Optional[Tuple[Any, Any]] = None
_load_lock = threading.Lock()
_last_fail = 0.0


class FaceError(Exception):
    """Lỗi hiển thị được cho người dùng (ảnh hỏng, không thấy mặt...)"""


@dataclass
class FaceEmbedding:
    vector: np.ndarray      # float32[128], đã chuẩn hóa độ dài = 1 -> cosine = tích vô hướng
    det_score: float        # độ tin cậy YuNet
    box: Tuple[int, int, int, int]  # x, y, w, h trong ảnh đưa vào
    ms: float               # thời gian tìm mặt + trích đặc trưng


def _download(repo: str, revision: str, filename: str, sha256: str) -> str:
    from huggingface_hub import hf_hub_download

    path = hf_hub_download(repo, filename, revision=revision)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    if h.hexdigest() != sha256:
        raise RuntimeError(f"sai SHA-256 {filename} ({h.hexdigest()[:12]}…), không dùng file {path}")
    return path


def _load() -> Tuple[Any, Any]:
    import cv2

    t0 = time.perf_counter()
    det_path = _download(*_MODELS["det"])
    rec_path = _download(*_MODELS["rec"])
    detector = cv2.FaceDetectorYN.create(det_path, "", (320, 320), DETECT_SCORE, 0.3, 50)
    recognizer = cv2.FaceRecognizerSF.create(rec_path, "")
    write_log("FACE", f"Đã nạp model nhận diện khuôn mặt (YuNet + SFace, OpenCV {cv2.__version__}) trong {time.perf_counter() - t0:.1f}s")
    return detector, recognizer


def get_models(blocking: bool = True) -> Optional[Tuple[Any, Any]]:
    """(detector, recognizer) đã nạp; chưa có thì nạp (blocking=False: luồng khác đang nạp thì trả None ngay)"""
    global _models, _last_fail
    if _models is not None:
        return _models
    if _last_fail and time.monotonic() - _last_fail < _RETRY_SECONDS:
        return None
    if not _load_lock.acquire(blocking=blocking):
        return None
    try:
        if _models is None:
            try:
                _models = _load()
            except Exception as e:
                _last_fail = time.monotonic()
                write_log("FACE", f"Không nạp được model nhận diện khuôn mặt: {e} -> thử lại sau {_RETRY_SECONDS // 60} phút")
        return _models
    finally:
        _load_lock.release()


def is_ready() -> bool:
    return _models is not None


def preload_in_background() -> None:
    """Nạp model ở luồng nền (lần đầu tải ~37MB)"""
    if _models is None:
        _EXECUTOR.submit(get_models)


def decode_image(data: bytes) -> np.ndarray:
    import cv2

    if not data or len(data) > MAX_IMAGE_BYTES:
        raise FaceError(f"Ảnh rỗng hoặc lớn hơn {MAX_IMAGE_BYTES // 1024 // 1024}MB")
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise FaceError("Không đọc được ảnh (chỉ nhận JPEG / PNG / WebP)")
    h, w = img.shape[:2]
    if max(h, w) > MAX_SIDE:
        k = MAX_SIDE / max(h, w)
        img = cv2.resize(img, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA)
    return img


def _embed(img: np.ndarray, min_score: float, blocking: bool) -> Optional[FaceEmbedding]:
    """Khuôn mặt LỚN NHẤT trong ảnh -> FaceEmbedding. None = không thấy mặt đủ rõ. Model chưa sẵn sàng -> FaceError"""
    models = get_models(blocking=blocking)
    if models is None:
        preload_in_background()
        raise FaceError("Model nhận diện khuôn mặt đang được tải, thử lại sau ít giây")
    detector, recognizer = models
    t0 = time.perf_counter()
    h, w = img.shape[:2]
    detector.setInputSize((w, h))
    _, faces = detector.detect(img)
    if faces is None or len(faces) == 0:
        return None
    face = max(faces, key=lambda f: f[2] * f[3])
    if float(face[14]) < min_score:
        return None
    aligned = recognizer.alignCrop(img, face)
    feat = recognizer.feature(aligned).reshape(-1).astype(np.float32)
    norm = float(np.linalg.norm(feat))
    if norm <= 0:
        return None
    x, y, bw, bh = (int(v) for v in face[:4])
    return FaceEmbedding(feat / norm, float(face[14]), (x, y, bw, bh), (time.perf_counter() - t0) * 1000)


def embed_crop(jpeg: bytes) -> Optional[FaceEmbedding]:
    """Ảnh mặt đã cắt sẵn do client camera gửi lên (không chờ nạp model)"""
    return _embed(decode_image(jpeg), DETECT_SCORE, blocking=False)


def embed_photo(data: bytes) -> FaceEmbedding:
    """Ảnh tải lên để đăng ký (chờ nạp model nếu cần). Không thấy mặt rõ -> FaceError"""
    emb = _embed(decode_image(data), ENROLL_SCORE, blocking=True)
    if emb is None:
        raise FaceError("Không thấy khuôn mặt đủ rõ trong ảnh — chọn ảnh chụp chính diện, đủ sáng, mặt to rõ")
    return emb


async def embed_crop_async(jpeg: bytes) -> Optional[FaceEmbedding]:
    return await asyncio.get_running_loop().run_in_executor(_EXECUTOR, embed_crop, jpeg)


async def embed_photo_async(data: bytes) -> FaceEmbedding:
    return await asyncio.get_running_loop().run_in_executor(_EXECUTOR, embed_photo, data)
