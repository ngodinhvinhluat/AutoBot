"""
Kho giọng nói đã đăng ký: voices.json trong DATA_DIR (Docker: /data). KHÔNG lưu âm thanh, chỉ lưu "dấu giọng"
(vector ECAPA 192 số) của từng mẫu -> không dựng lại được tiếng nói từ file này.

Mỗi người: tên, cách gọi (AI dùng để xưng hô, VD "anh Luật"), tối đa MAX_SAMPLES mẫu (mỗi mẫu = 1 lượt nói thật qua
thiết bị). Điểm khớp của 1 người = cosine giữa lượt đang nói và TRUNG BÌNH các mẫu của người đó.
Nhận là người quen khi: điểm >= ngưỡng VÀ cao hơn người giống thứ hai ít nhất `margin` (tránh nhận nhầm người lạ).
Chống mẫu lạc giọng: mẫu mới phải giống trung bình các mẫu còn lại của người đó >= MIN_CONSISTENCY (đo thật trên mic
ESP32: mẫu đúng người >= 0.57, lượt "Hello Hello" của người khác bị gán nhầm chỉ 0.33 và kéo tụt điểm cả người đó).
Cùng khuôn với autobot/vision/face_db.py (khuôn mặt).
"""
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from autobot.core.logger import write_log
from autobot.core.paths import VOICES_FILE

MAX_SAMPLES = 30   # mỗi người; tự thêm mẫu khi nhận ra chắc -> càng nói càng chắc, đầy thì bỏ mẫu cũ nhất
MAX_NAME_LENGTH = 60
MAX_PEOPLE = 100
MODEL_TAG = "speechbrain_ecapa_voxceleb"  # đổi model thì dấu giọng cũ không dùng được -> phải đăng ký lại
MIN_CONSISTENCY = 0.40

_lock = threading.Lock()
_people: Optional[List[Dict[str, Any]]] = None
_centroids: Optional[np.ndarray] = None  # [số người, 192] trung bình mẫu đã chuẩn hóa


class VoiceDbError(Exception):
    """Lỗi hiển thị được cho người dùng"""


@dataclass
class Match:
    person_id: Optional[str]   # None = người lạ / chưa đủ chắc
    name: str                  # người giống nhất (kể cả khi dưới ngưỡng, để hiệu chỉnh)
    call: str
    score: float               # cosine với người giống nhất
    margin: float              # chênh lệch với người giống thứ hai (1.0 nếu chỉ có 1 người)


def _load() -> List[Dict[str, Any]]:
    global _people
    if _people is None:
        try:
            with open(VOICES_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("model") not in (None, MODEL_TAG):
                write_log("VOICE", f"{VOICES_FILE} tạo bởi model khác ({data.get('model')}) -> bỏ qua, cần đăng ký lại")
                _people = []
            else:
                _people = [p for p in data.get("people", []) if p.get("id") and p.get("name")]
        except FileNotFoundError:
            _people = []
        except Exception as e:
            write_log("VOICE", f"Không đọc được {VOICES_FILE}: {e} -> coi như chưa đăng ký ai")
            _people = []
        _rebuild()
    return _people


def _rebuild() -> None:
    global _centroids
    rows = []
    for p in _people or []:
        s = np.asarray(p.get("samples") or [], np.float32)
        c = s.mean(0) if len(s) else np.zeros(1, np.float32)
        rows.append(c / (np.linalg.norm(c) + 1e-9))
    _centroids = np.stack(rows) if rows and all(r.shape == rows[0].shape for r in rows) and rows[0].size > 1 else None


def _save() -> None:
    tmp = VOICES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "model": MODEL_TAG, "people": _people}, f, ensure_ascii=False)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, VOICES_FILE)
    _rebuild()


def _clean_text(value: Any, what: str) -> str:
    v = " ".join(str(value or "").split())
    if not v:
        raise VoiceDbError(f"Chưa nhập {what}")
    if len(v) > MAX_NAME_LENGTH:
        raise VoiceDbError(f"{what.capitalize()} tối đa {MAX_NAME_LENGTH} ký tự")
    return v


def _unit(v: Any) -> np.ndarray:
    v = np.asarray(v, np.float32).reshape(-1)
    return v / (np.linalg.norm(v) + 1e-9)


def consistency(others: List[Any], vector: Any) -> Optional[float]:
    """Cosine giữa 1 mẫu và trung bình các mẫu khác của cùng người; ít hơn 2 mẫu khác -> None (chưa đủ để so)"""
    if len(others) < 2:
        return None
    return float(_unit(np.mean([_unit(o) for o in others], 0)) @ _unit(vector))


def _find(people: List[Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    return next((p for p in people if p["name"].casefold() == name.casefold()), None)


def split_consistent(name: str, vectors: List[np.ndarray]) -> Tuple[List[int], List[Tuple[int, float]]]:
    """
    Gán nhiều lượt cùng lúc (Dashboard): (chỉ số các lượt giữ lại, [(chỉ số, điểm) các lượt lạc giọng]).
    Mỗi lượt so với các mẫu đã có của người này + các lượt còn lại trong lần gán.
    """
    with _lock:
        person = _find(_load(), " ".join(str(name or "").split()))
        existing = list((person or {}).get("samples") or [])
    keep, skipped = [], []
    for i, v in enumerate(vectors):
        score = consistency(existing + [w for j, w in enumerate(vectors) if j != i], v)
        if score is not None and score < MIN_CONSISTENCY:
            skipped.append((i, score))
        else:
            keep.append(i)
    return keep, skipped


def list_people() -> List[Dict[str, Any]]:
    """Danh sách cho Dashboard (không kèm vector)"""
    with _lock:
        return [{"id": p["id"], "name": p["name"], "call": p.get("call") or p["name"],
                 "samples": len(p.get("samples", [])), "created": p.get("created", 0),
                 "pending": bool(p.get("pending"))} for p in _load()]


def add_sample(name: str, call: str, vector: np.ndarray, check: bool = True, pending: bool = False) -> Dict[str, Any]:
    """
    Thêm 1 mẫu giọng. Tên đã có (không phân biệt hoa thường) -> thêm mẫu cho người đó; cách gọi rỗng thì giữ cách cũ.
    check: người đã có >= 2 mẫu mà mẫu mới lạc giọng (< MIN_CONSISTENCY) -> VoiceDbError, không lưu.
    pending: người MỚI tạo là hồ sơ tạm (ghi nhớ bằng lời) -> chỉ giữ khi confirm_person(), quá hạn thì prune_pending() xóa.
    """
    name = _clean_text(name, "tên")
    sample = [round(float(x), 6) for x in vector.reshape(-1)]
    with _lock:
        people = _load()
        person = _find(people, name)
        if check and person is not None:
            score = consistency(person.get("samples") or [], vector)
            if score is not None and score < MIN_CONSISTENCY:
                raise VoiceDbError(f"Giọng này không giống các mẫu đã có của {person['name']} (điểm {score:.2f})")
        call = _clean_text(call or (person or {}).get("call") or name, "cách gọi")
        if person is None:
            if len(people) >= MAX_PEOPLE:
                raise VoiceDbError(f"Đã đủ {MAX_PEOPLE} người, hãy xóa bớt")
            person = {"id": secrets.token_hex(6), "name": name, "call": call, "samples": [], "created": int(time.time())}
            if pending:
                person["pending"] = True
            people.append(person)
        person["call"] = call
        person["samples"] = (person.get("samples", []) + [sample])[-MAX_SAMPLES:]
        _save()
        return {"id": person["id"], "name": person["name"], "call": call, "samples": len(person["samples"])}


def similarity(person_id: str, vector: np.ndarray) -> Optional[float]:
    """Cosine giữa dấu giọng và trung bình các mẫu của 1 người (None = không có người này)"""
    with _lock:
        person = next((p for p in _load() if p["id"] == person_id), None)
        samples = list((person or {}).get("samples") or [])
    if not samples:
        return None
    return float(_unit(np.mean([_unit(x) for x in samples], 0)) @ _unit(vector))


def replace_samples(person_id: str, call: str, vector: np.ndarray) -> Dict[str, Any]:
    """Đăng ký lại từ đầu: bỏ hết mẫu cũ, giữ đúng 1 mẫu mới (dùng khi hồ sơ mới tạo bị gán nhầm mẫu đầu)"""
    sample = [round(float(x), 6) for x in vector.reshape(-1)]
    with _lock:
        person = next((p for p in _load() if p["id"] == person_id), None)
        if person is None:
            raise VoiceDbError("Không tìm thấy người này")
        person["call"] = _clean_text(call or person.get("call") or person["name"], "cách gọi")
        person["samples"] = [sample]
        person["created"] = int(time.time())
        _save()
        return {"id": person["id"], "name": person["name"], "call": person["call"], "samples": 1}


def update_person(person_id: str, call: str) -> Dict[str, Any]:
    call = _clean_text(call, "cách gọi")
    with _lock:
        person = next((p for p in _load() if p["id"] == person_id), None)
        if person is None:
            raise VoiceDbError("Không tìm thấy người này")
        person["call"] = call
        _save()
        return {"id": person["id"], "name": person["name"], "call": call}


def confirm_person(person_id: str) -> None:
    """Hồ sơ tạm đã đủ mẫu rõ -> giữ hẳn"""
    with _lock:
        person = next((p for p in _load() if p["id"] == person_id), None)
        if person is not None and person.pop("pending", None) is not None:
            _save()


def prune_pending(max_age: float) -> List[str]:
    """Xóa hồ sơ tạm tạo quá max_age giây mà chưa được giữ (VD server khởi động lại giữa chừng). Trả về tên đã xóa"""
    with _lock:
        people = _load()
        now = time.time()
        stale = [p for p in people if p.get("pending") and now - p.get("created", 0) > max_age]
        if not stale:
            return []
        people[:] = [p for p in people if p not in stale]
        _save()
        return [p["name"] for p in stale]


def delete_person(person_id: str) -> bool:
    with _lock:
        people = _load()
        keep = [p for p in people if p["id"] != person_id]
        if len(keep) == len(people):
            return False
        people[:] = keep
        _save()
        return True


def match(vector: np.ndarray, threshold: float, margin: float) -> Match:
    """Người giống nhất; dưới ngưỡng hoặc không cách biệt đủ với người thứ hai -> người lạ (person_id None)"""
    with _lock:
        people = _load()
        if _centroids is None or not people:
            return Match(None, "", "", 0.0, 0.0)
        scores = _centroids @ vector.reshape(-1).astype(np.float32)
        order = np.argsort(scores)[::-1]
        best = float(scores[order[0]])
        gap = best - float(scores[order[1]]) if len(order) > 1 else 1.0
        p = people[int(order[0])]
    if best < threshold or gap < margin:
        return Match(None, p["name"], "", best, gap)
    return Match(p["id"], p["name"], p.get("call") or p["name"], best, gap)
