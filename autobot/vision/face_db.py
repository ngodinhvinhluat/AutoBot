"""
Kho khuôn mặt đã đăng ký: faces.json trong DATA_DIR (k3s/Docker: /data). KHÔNG lưu ảnh, chỉ lưu vector đặc trưng
SFace (128 số) của từng mẫu -> không dựng lại được ảnh khuôn mặt từ file này.

Mỗi người: tên, cách gọi (AI dùng để xưng hô, VD "anh Luật"), tối đa MAX_SAMPLES mẫu (nhiều góc mặt / ánh sáng
-> nhận ra chắc hơn). Điểm khớp của 1 người = cosine CAO NHẤT giữa khuôn mặt đang thấy và các mẫu của người đó.
"""
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import numpy as np

from autobot.core.logger import write_log
from autobot.core.paths import FACES_FILE

MAX_SAMPLES = 20
MAX_NAME_LENGTH = 60
MAX_PEOPLE = 200

_lock = threading.Lock()
_people: Optional[List[Dict[str, Any]]] = None
_matrix: Optional[np.ndarray] = None   # [tổng số mẫu, 128] để so khớp 1 lần bằng phép nhân ma trận
_owners: List[int] = []                # chỉ số người của từng hàng trong _matrix


class FaceDbError(Exception):
    """Lỗi hiển thị được cho người dùng"""


@dataclass
class Match:
    person_id: Optional[str]   # None = người lạ
    name: str
    call: str
    score: float               # cosine cao nhất (với người khớp nhất, kể cả khi dưới ngưỡng)


def _load() -> List[Dict[str, Any]]:
    global _people
    if _people is None:
        try:
            with open(FACES_FILE, encoding="utf-8") as f:
                data = json.load(f)
            _people = [p for p in data.get("people", []) if p.get("id") and p.get("name")]
        except FileNotFoundError:
            _people = []
        except Exception as e:
            write_log("FACE", f"Không đọc được {FACES_FILE}: {e} -> coi như chưa đăng ký ai")
            _people = []
        _rebuild()
    return _people


def _rebuild() -> None:
    global _matrix, _owners
    rows, owners = [], []
    for i, p in enumerate(_people or []):
        for s in p.get("samples", []):
            rows.append(s)
            owners.append(i)
    _matrix = np.asarray(rows, np.float32) if rows else None
    _owners = owners


def _save() -> None:
    tmp = FACES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "model": "sface_2021dec", "people": _people}, f, ensure_ascii=False)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, FACES_FILE)
    _rebuild()


def _clean_text(value: Any, what: str) -> str:
    v = " ".join(str(value or "").split())
    if not v:
        raise FaceDbError(f"Chưa nhập {what}")
    if len(v) > MAX_NAME_LENGTH:
        raise FaceDbError(f"{what.capitalize()} tối đa {MAX_NAME_LENGTH} ký tự")
    return v


def list_people() -> List[Dict[str, Any]]:
    """Danh sách cho Dashboard (không kèm vector)"""
    with _lock:
        return [{"id": p["id"], "name": p["name"], "call": p.get("call") or p["name"],
                 "samples": len(p.get("samples", [])), "created": p.get("created", 0)} for p in _load()]


def add_sample(name: str, call: str, vector: np.ndarray) -> Dict[str, Any]:
    """Thêm 1 mẫu khuôn mặt. Tên đã có (không phân biệt hoa thường) -> thêm mẫu cho người đó + cập nhật cách gọi"""
    name = _clean_text(name, "tên")
    call = _clean_text(call or name, "cách gọi")
    sample = [round(float(x), 6) for x in vector.reshape(-1)]
    with _lock:
        people = _load()
        person = next((p for p in people if p["name"].casefold() == name.casefold()), None)
        if person is None:
            if len(people) >= MAX_PEOPLE:
                raise FaceDbError(f"Đã đủ {MAX_PEOPLE} người, hãy xóa bớt")
            person = {"id": secrets.token_hex(6), "name": name, "call": call, "samples": [], "created": int(time.time())}
            people.append(person)
        person["call"] = call
        person["samples"] = (person.get("samples", []) + [sample])[-MAX_SAMPLES:]
        _save()
        return {"id": person["id"], "name": person["name"], "call": call, "samples": len(person["samples"])}


def delete_person(person_id: str) -> bool:
    with _lock:
        people = _load()
        keep = [p for p in people if p["id"] != person_id]
        if len(keep) == len(people):
            return False
        people[:] = keep
        _save()
        return True


def update_person(person_id: str, call: str) -> Dict[str, Any]:
    call = _clean_text(call, "cách gọi")
    with _lock:
        person = next((p for p in _load() if p["id"] == person_id), None)
        if person is None:
            raise FaceDbError("Không tìm thấy người này")
        person["call"] = call
        _save()
        return {"id": person["id"], "name": person["name"], "call": call}


def match(vector: np.ndarray, threshold: float) -> Match:
    """Người khớp nhất; điểm dưới ngưỡng -> người lạ (person_id None) nhưng vẫn trả điểm để hiệu chỉnh ngưỡng"""
    with _lock:
        people = _load()
        if _matrix is None:
            return Match(None, "", "", 0.0)
        scores = _matrix @ vector.reshape(-1).astype(np.float32)
        k = int(np.argmax(scores))
        best = float(scores[k])
        p = people[_owners[k]]
    if best < threshold:
        return Match(None, p["name"], "", best)
    return Match(p["id"], p["name"], p.get("call") or p["name"], best)
