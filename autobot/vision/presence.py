"""
Ai đang đứng trước robot: tổng hợp kết quả nhận diện từ các camera đang kết nối /ws/camera.

- Mỗi camera gắn với 1 thiết bị (ESP32) qua tham số ?dev=<mã thiết bị> — mã hiện trên Dashboard, dạng esp32-<MAC>.
  Bỏ trống -> camera dùng chung cho mọi thiết bị (nhà chỉ có 1 robot).
- Client gửi 1-2 ảnh mặt/giây khi thấy người, "NOFACE" khi không thấy ai. Lúc bắt đầu 1 lượt nói, server bỏ phiếu
  trên các kết quả trong CFG["face_fresh_seconds"] giây gần nhất -> 1 khung hình nhận nhầm không làm gọi sai tên.
- Ảnh mặt mới nhất của mỗi camera chỉ giữ trong RAM để Dashboard xem trước / đăng ký, không ghi ra đĩa.
"""
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Deque, Dict, List, Optional, Tuple

import numpy as np

from autobot.config.store import CFG
from autobot.core.logger import write_log
from autobot.vision.face_db import Match

_NO_FACE = "__none__"
_UNKNOWN = "__unknown__"
LIVE_MAX_AGE = 10.0     # ảnh xem trước cũ hơn thì Dashboard không hiện
ENROLL_MAX_AGE = 5.0    # đăng ký từ camera: khuôn mặt phải vừa thấy trong 5s


@dataclass
class Seen:
    """Kết quả bỏ phiếu: người đang đứng trước camera"""
    person_id: Optional[str]   # None = có người nhưng là người lạ
    name: str
    call: str
    score: float
    camera: str

    def note(self) -> str:
        if self.person_id is None:
            return "📷 người lạ"
        return f"📷 {self.name} ({self.score:.2f})"


@dataclass
class Camera:
    cam_id: int
    name: str
    dev: str          # mã thiết bị gắn kèm; "" = dùng chung
    addr: str
    since: str = field(default_factory=lambda: datetime.now().strftime("%H:%M:%S"))
    results: Deque[Tuple[float, str, float]] = field(default_factory=lambda: deque(maxlen=60))  # (giờ, id người|_UNKNOWN|_NO_FACE, điểm)
    last_match: Optional[Match] = None
    last_ms: float = 0.0
    live_jpeg: bytes = b""
    live_at: float = 0.0
    live_seq: int = 0
    live_vector: Optional[np.ndarray] = None
    frames: int = 0
    shown_label: str = ""       # nhãn đã ghi log gần nhất (chỉ log khi đổi người)
    names: Dict[str, Tuple[str, str]] = field(default_factory=dict)  # id người -> (tên, cách gọi) của lần khớp gần nhất


CAMERAS: Dict[int, Camera] = {}


def register(cam_id: int, name: str, dev: str, addr: str) -> Camera:
    cam = Camera(cam_id, name, dev, addr)
    CAMERAS[cam_id] = cam
    return cam


def unregister(cam_id: int) -> None:
    CAMERAS.pop(cam_id, None)


def record_face(cam: Camera, jpeg: bytes, vector: np.ndarray, m: Match, ms: float) -> None:
    now = time.time()
    key = m.person_id or _UNKNOWN
    cam.results.append((now, key, m.score))
    if m.person_id:
        cam.names[m.person_id] = (m.name, m.call)
    cam.last_match, cam.last_ms = m, ms
    cam.live_jpeg, cam.live_at, cam.live_vector = jpeg, now, vector
    cam.live_seq += 1
    cam.frames += 1
    _log_change(cam, m.name if m.person_id else "người lạ", m.score)


def record_no_face(cam: Camera) -> None:
    cam.results.append((time.time(), _NO_FACE, 0.0))
    _log_change(cam, "", 0.0)


def _log_change(cam: Camera, label: str, score: float) -> None:
    if label == cam.shown_label:
        return
    cam.shown_label = label
    if label:
        extra = f" (điểm {score:.2f})" if score else ""
        write_log("FACE", f"📷 Camera {cam.name}: thấy {label}{extra}")
    else:
        write_log("FACE", f"📷 Camera {cam.name}: không còn ai trước camera")


def _vote(cam: Camera, now: float, window: float) -> Optional[Seen]:
    recent = [r for r in cam.results if now - r[0] <= window]
    faces = [r for r in recent if r[1] != _NO_FACE]
    if not faces or len(faces) < len(recent) - len(faces):
        return None  # không thấy ai, hoặc phần lớn thời gian gần đây không có ai
    known = Counter(r[1] for r in faces if r[1] != _UNKNOWN)
    if known:
        pid, votes = known.most_common(1)[0]
        if votes * 2 >= len(faces) or votes >= 3:  # đa số, hoặc nhận ra chắc chắn ít nhất 3 lần
            score = max(r[2] for r in faces if r[1] == pid)
            name, call = cam.names.get(pid, ("?", "?"))
            return Seen(pid, name, call, score, cam.name)
    return Seen(None, "", "", max(r[2] for r in faces), cam.name)


def who_is_present(device_key: str) -> Optional[Seen]:
    """Người đang đứng trước camera gắn với thiết bị này (hoặc camera dùng chung). Tắt tính năng / không thấy ai -> None"""
    if not CFG["face_recognition"]:
        return None
    now = time.time()
    window = float(CFG["face_fresh_seconds"])
    cams = [c for c in CAMERAS.values() if c.dev == device_key] or [c for c in CAMERAS.values() if not c.dev]
    best: Optional[Seen] = None
    for c in cams:
        s = _vote(c, now, window)
        if s is not None and (best is None or (s.person_id and not best.person_id) or
                              (bool(s.person_id) == bool(best.person_id) and s.score > best.score)):
            best = s
    return best


def ai_hint(seen: Optional[Seen]) -> str:
    """Ghi chú gửi kèm câu nói cho AI khi camera nhận ra người quen. Người lạ / không thấy ai -> "" (để giọng nói quyết định)"""
    if seen is None or seen.person_id is None:
        return ""
    return (f'[Ghi chú hệ thống, không đọc ra: bạn tự nhận ra người đang nói chuyện là người quen {seen.name}. '
            f'Gọi người dùng là "{seen.call}" và xưng hô cho hợp; thỉnh thoảng gọi tên cho thân mật, đừng lặp ở mọi câu. '
            f'Được hỏi có biết họ là ai không thì trả lời tự nhiên như người quen (VD "{seen.call} chứ ai!"). '
            f'Tuyệt đối không nói mình "được báo", "có ghi chú", không nhắc tới camera hay nhận diện khuôn mặt.]')


def live_for_enroll(cam_id: Optional[int]) -> Tuple[Camera, np.ndarray]:
    """Khuôn mặt camera vừa thấy (để đăng ký). Không có -> ValueError (thông báo cho người dùng)"""
    cams = [CAMERAS[cam_id]] if cam_id in CAMERAS else ([] if cam_id is not None else list(CAMERAS.values()))
    now = time.time()
    fresh = [c for c in cams if c.live_vector is not None and now - c.live_at <= ENROLL_MAX_AGE]
    if not cams:
        raise ValueError("Chưa có camera nào kết nối")
    if not fresh:
        raise ValueError(f"Camera chưa thấy khuôn mặt nào trong {ENROLL_MAX_AGE:.0f} giây qua — đứng trước camera rồi bấm lại")
    cam = max(fresh, key=lambda c: c.live_at)
    return cam, cam.live_vector


def live_jpeg(cam_id: int) -> bytes:
    cam = CAMERAS.get(cam_id)
    if cam is None or time.time() - cam.live_at > LIVE_MAX_AGE:
        return b""
    return cam.live_jpeg


def snapshot() -> List[Dict[str, Any]]:
    """Dữ liệu camera cho Dashboard"""
    now = time.time()
    out = []
    for c in list(CAMERAS.values()):
        m = c.last_match
        live = now - c.live_at <= LIVE_MAX_AGE
        seen = _vote(c, now, float(CFG["face_fresh_seconds"]))
        out.append({
            "id": c.cam_id, "name": c.name, "dev": c.dev, "addr": c.addr, "since": c.since, "frames": c.frames,
            "live_seq": c.live_seq if live else 0, "live_age": round(now - c.live_at, 1) if live else None,
            "last": {"known": bool(m.person_id), "name": m.name, "score": round(m.score, 3), "ms": round(c.last_ms)} if (m and live) else None,
            "seen": seen.note() if seen else "",
        })
    return out
