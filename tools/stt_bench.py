#!/usr/bin/env python
"""
Bộ đo nhận dạng giọng nói (STT) trên giọng thật + dựng bộ dữ liệu để luyện model riêng cho 1 người.

Quy trình (chạy từ thư mục gốc repo):
  1) cut    : cắt bản ghi dài (mp3/wav/m4a...) thành từng câu 1-6s    -> <thư mục>/clips/*.wav + metadata.csv
             Đưa vào 1 THƯ MỤC (VD recordings/ - WAV mỗi lượt nói do server lưu) thì mỗi file ngắn là 1 câu.
     split  : (tùy chọn) chia nhỏ các câu CHƯA DUYỆT dài hơn --max-sec - câu ngắn dễ nghe & chép đúng hơn
  2) draft  : cho 1 bộ STT chép nháp sẵn (đỡ gõ tay)
  3) review : mở trang web cục bộ nghe từng câu, sửa chữ cho ĐÚNG; câu hỏng / nói chồng / của người khác -> "Bỏ"
  4) eval   : đo tỉ lệ lỗi từ (WER) và ký tự (CER) của từng bộ STT x từng cách tiền xử lý trên các câu đã duyệt

Ví dụ:
  python tools/stt_bench.py cut "recordings/Data/INTERN_1 (mp3cut.net).mp3" --out recordings/bench/intern1 --limit 200
  python tools/stt_bench.py draft  recordings/bench/intern1 --engine gemini
  python tools/stt_bench.py review recordings/bench/intern1
  python tools/stt_bench.py eval   recordings/bench/intern1 --engines google,scribe,gemini --preprocess wide,bandpass

Bộ STT (--engine / --engines, dạng loại[:model]):
  google                 Google Speech Recognition miễn phí (đúng cái server đang dùng)
  scribe[:scribe_v2]     ElevenLabs Scribe - khóa ELEVENLABS_STT_API_KEY (hoặc ELEVENLABS_API_KEY) cần quyền Speech to Text
  gemini[:<model>]       Gemini nghe âm thanh - khóa GEMINI_API_KEY; mặc định model trong cài đặt gemini_model
  whisper:<model|thư mục> Whisper chạy trên máy qua faster-whisper (pip install faster-whisper), VD
                         whisper:large-v3-turbo, hoặc thư mục model CTranslate2 đã luyện riêng (bước 3)
Tiền xử lý (--preprocess): raw (âm gốc) | wide (chặn 80Hz + AGC - server hiện tại) | bandpass (300-3400Hz + AGC - bản cũ)

metadata.csv theo khuôn "audiofolder" của HuggingFace datasets (cột file_name, transcription) -> dùng thẳng để luyện
Whisper/PhoWhisper: lọc status=ok, chia theo cột split (train/test, ~20% test theo từng khối câu liền nhau).
Đo model đã luyện riêng thì BẮT BUỘC dùng --split test (câu train đã bị model "học thuộc").

Giọng nói là dữ liệu cá nhân: để trong recordings/ (đã .gitignore), không commit, cần người nói đồng ý.
Cần: numpy, scipy, soundfile (đọc mp3 cần libsndfile >= 1.1; không được thì tự dùng ffmpeg nếu có).
"""
import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import wave
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # Windows console cp1252 không in được tiếng Việt
    except Exception:
        pass

import numpy as np  # noqa: E402
from scipy.signal import butter, resample_poly, sosfilt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SR = 16000
FIELDS = ["file_name", "transcription", "status", "split", "source", "start", "end", "duration",
          "draft", "draft_engine", "suggest"]
# suggest: câu "AI đoán theo ngữ cảnh" (trang duyệt, Gemini) - chỉ để gợi ý khi gõ, không dùng để chấm / luyện
# status: new (chưa chép) -> draft (có bản nháp, chưa duyệt) -> ok (đã nghe & sửa đúng) | skip (bỏ: hỏng / người khác)
PREPROCESS_MODES = ("raw", "wide", "bandpass")
CLIP_RE = re.compile(r"^clips/[\w\-]+\.wav$")


# ----------------------------------------------------------------------------- dữ liệu
def meta_path(d: Path) -> Path:
    return d / "metadata.csv"


def read_meta(d: Path) -> List[Dict[str, str]]:
    p = meta_path(d)
    if not p.exists():
        return []
    with open(p, encoding="utf-8", newline="") as f:
        return [{k: (r.get(k) or "") for k in FIELDS} for r in csv.DictReader(f)]


def write_meta(d: Path, rows: Sequence[Dict[str, str]]) -> None:
    """Ghi qua file tạm rồi thay thế -> không bao giờ để metadata.csv dở dang nếu bị ngắt giữa chừng"""
    p = meta_path(d)
    tmp = p.with_suffix(".csv.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, p)


@contextmanager
def meta_lock(d: Path, timeout: float = 30.0):
    """Khóa metadata.csv giữa các TIẾN TRÌNH (trang duyệt, draft, split chạy cùng lúc) - đọc-sửa-ghi phải nằm trong khóa"""
    p = d / "metadata.csv.lock"
    t0 = time.time()
    while True:
        try:
            fd = os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                if time.time() - p.stat().st_mtime > 60:  # khóa mồ côi (tiến trình chết giữa chừng)
                    p.unlink()
                    continue
            except FileNotFoundError:
                continue
            if time.time() - t0 > timeout:
                raise TimeoutError("metadata.csv đang bị tiến trình khác khóa")
            time.sleep(0.05)
    try:
        yield
    finally:
        os.close(fd)
        try:
            p.unlink()
        except FileNotFoundError:
            pass


def unsplit_clip(d: Path, rows: List[Dict[str, str]], file_name: str) -> Optional[Dict[str, str]]:
    """
    Câu gốc đã bị split/cắt nhưng trang duyệt cũ (chưa F5) vẫn lưu theo tên gốc -> nếu MỌI câu con còn chưa duyệt
    thì gộp lại thành câu gốc (file wav gốc vẫn còn trên đĩa) để giữ chữ người dùng vừa chấm. Sửa `rows` tại chỗ.
    """
    stem = Path(file_name).stem
    if not (d / file_name).is_file():
        return None
    kid_re = re.compile(re.escape(stem) + r"(_\d+|[a-z])+$")
    idx = [i for i, r in enumerate(rows) if kid_re.fullmatch(Path(r["file_name"]).stem)]
    if not idx or any(rows[i]["status"] not in ("new", "draft") for i in idx):
        return None
    kids = [rows[i] for i in idx]
    with wave.open(str(d / file_name), "rb") as w:
        dur = w.getnframes() / SR
    st = min(float(k["start"] or 0) for k in kids)
    parent = {**kids[0], "file_name": file_name, "start": f"{st:.2f}", "end": f"{st + dur:.2f}",
              "duration": f"{dur:.2f}", "draft": "", "draft_engine": "", "suggest": "", "transcription": "",
              "status": "new"}
    rows[idx[0]] = parent
    for i in reversed(idx[1:]):
        del rows[i]
    return parent


def _find_ffmpeg() -> Optional[str]:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def load_audio(path: Path) -> np.ndarray:
    """Đọc file âm thanh bất kỳ -> float32 mono 16kHz trong [-1, 1]"""
    try:
        import soundfile as sf
        x, sr = sf.read(str(path), dtype="float32", always_2d=True)
        x = x.mean(axis=1)
    except Exception as e:
        ff = _find_ffmpeg()
        if not ff:
            raise SystemExit(f"Không đọc được {path} ({e}) và không có ffmpeg để giải mã")
        out = subprocess.run([ff, "-v", "error", "-i", str(path), "-f", "s16le", "-ac", "1", "-ar", str(SR), "-"],
                             capture_output=True, check=True).stdout
        return np.frombuffer(out, dtype=np.int16).astype(np.float32) / 32768.0
    if sr != SR:
        g = math.gcd(int(sr), SR)
        x = resample_poly(x, SR // g, int(sr) // g)
    return x.astype(np.float32)


def to_pcm16(x: np.ndarray) -> bytes:
    return (np.clip(x, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


def write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm)


def wav_bytes(pcm: bytes) -> bytes:
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm)
    return b.getvalue()


def read_clip_pcm(d: Path, file_name: str) -> bytes:
    with wave.open(str(d / file_name), "rb") as w:
        return w.readframes(w.getnframes())


# ----------------------------------------------------------------------------- cắt câu
FRAME = SR // 50  # khung 20ms


def segment(x: np.ndarray, min_sec: float, max_sec: float, merge_gap: float) -> List[Tuple[int, int]]:
    """
    VAD năng lượng ngoại tuyến: ngưỡng = nền ồn (phân vị 10% từng khối 30s, bỏ khung câm tuyệt đối) + 12dB.
    Gộp các đoạn cách nhau < merge_gap (khoảng nghỉ giữa các cụm từ) miễn tổng <= max_sec; đoạn quá dài cắt ở
    chỗ nhỏ tiếng nhất. Trả về (mẫu bắt đầu, mẫu kết thúc).
    """
    hp = sosfilt(butter(2, 80.0 / (SR / 2), btype="highpass", output="sos"), x)
    n = len(hp) // FRAME
    if n == 0:
        return []
    e = 10 * np.log10(np.mean(hp[: n * FRAME].reshape(n, FRAME) ** 2, axis=1) + 1e-12)
    thr = np.empty(n)
    blk = 1500  # 30s
    for i in range(0, n, blk):
        v = e[i:i + blk]
        v = v[v > -100]  # bỏ khung câm tuyệt đối (khử ồn của app gọi điện / cắt ghép)
        floor = float(np.percentile(v, 10)) if len(v) > 50 else -60.0
        thr[i:i + blk] = max(floor + 12.0, -50.0)
    active = e > thr

    # Lấp khoảng lặng < 0.3s bên trong câu, bỏ tiếng động < 0.2s
    runs = _runs(active)
    filled = np.zeros(n, dtype=bool)
    for s, t in runs:
        filled[s:t] = True
    for (s1, t1), (s2, _) in zip(runs, runs[1:]):
        if s2 - t1 < 15:
            filled[t1:s2] = True
    runs = [(s, t) for s, t in _runs(filled) if t - s >= 10]

    max_f, gap_f = int(max_sec * 50), int(merge_gap * 50)
    merged: List[List[int]] = []
    for s, t in runs:
        if merged and s - merged[-1][1] <= gap_f and t - merged[-1][0] <= max_f:
            merged[-1][1] = t
        else:
            merged.append([s, t])

    out: List[Tuple[int, int]] = []
    for s, t in merged:
        out.extend(_split_long(e, s, t, max_f, int(min_sec * 50)))
    pad_l, pad_r = int(0.15 * SR), int(0.2 * SR)
    res = []
    for s, t in out:
        if (t - s) / 50 < min_sec:
            continue
        res.append((max(0, s * FRAME - pad_l), min(len(x), t * FRAME + pad_r)))
    return res


def _runs(mask: np.ndarray) -> List[Tuple[int, int]]:
    d = np.diff(np.r_[0, mask.astype(np.int8), 0])
    return list(zip(np.where(d == 1)[0].tolist(), np.where(d == -1)[0].tolist()))


def _split_long(e: np.ndarray, s: int, t: int, max_f: int, min_f: int) -> List[Tuple[int, int]]:
    if t - s <= max_f:
        return [(s, t)]
    lo, hi = s + max(min_f, 25), t - max(min_f, 25)
    if hi <= lo:
        return [(s, t)]
    # Khung nhỏ tiếng nhất (làm mượt 100ms) trong vùng giữa
    sm = np.convolve(e[lo:hi], np.ones(5) / 5, mode="same")
    cut = lo + int(np.argmin(sm))
    return _split_long(e, s, cut, max_f, min_f) + _split_long(e, cut, t, max_f, min_f)


def main_speaker_segments(x: np.ndarray, segs: List[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """
    Chỉ giữ câu của người nói CHÍNH (nhóm dấu giọng ECAPA đông nhất) - bản ghi cuộc họp có nhiều người.
    Cùng model với nhận diện người nói của server; gom câu cùng người khi cosine trung bình >= 0.5.
    """
    from scipy.cluster.hierarchy import fcluster, linkage
    from autobot.audio import speaker
    sess = speaker.get_session()
    if sess is None:
        raise SystemExit("Không nạp được model ECAPA để lọc người nói")
    emb = []
    for s, t in segs:
        seg = speaker._loudest_window(x[s:t], speaker.WINDOW_SECONDS).astype(np.float32)
        e = sess.run(None, {"wav": seg[None, :], "lens": np.ones(1, np.float32)})[0].reshape(-1)
        emb.append(e / (np.linalg.norm(e) + 1e-9))
    lab = fcluster(linkage(np.asarray(emb), "average", metric="cosine"), 0.5, "distance")
    main = np.bincount(lab).argmax()
    keep = [sg for sg, l in zip(segs, lab) if l == main]
    print(f"Lọc người nói chính: giữ {len(keep)}/{len(segs)} câu "
          f"({sum(t - s for s, t in keep) / SR / 60:.1f} phút) - nghe lại vài câu để chắc đúng người")
    return keep


def cmd_cut(a: argparse.Namespace) -> None:
    out = Path(a.out)
    (out / "clips").mkdir(parents=True, exist_ok=True)
    rows = read_meta(out)
    next_id = 1 + max([int(Path(r["file_name"]).stem) for r in rows if Path(r["file_name"]).stem.isdigit()] or [0])

    src = Path(a.input)
    items: List[Tuple[str, np.ndarray, float, float]] = []  # (nguồn, âm, giây bắt đầu, giây kết thúc)
    if src.is_dir():
        files = sorted(p for p in src.iterdir() if p.suffix.lower() in (".wav", ".mp3", ".m4a", ".flac", ".ogg"))
        for p in files:
            x = load_audio(p)
            dur = len(x) / SR
            if dur < a.min_sec:
                continue
            if dur <= a.max_sec * 1.5:  # 1 lượt nói -> giữ nguyên
                items.append((p.name, x, 0.0, dur))
            else:
                items.extend((p.name, x[s:t], s / SR, t / SR) for s, t in segment(x, a.min_sec, a.max_sec, a.merge_gap))
    else:
        x = load_audio(src)
        segs = segment(x, a.min_sec, a.max_sec, a.merge_gap)
        print(f"{src.name}: {len(x) / SR / 60:.1f} phút, tìm được {len(segs)} câu "
              f"({sum(t - s for s, t in segs) / SR / 60:.1f} phút lời nói)")
        if a.main_speaker:
            segs = main_speaker_segments(x, segs)
        items = [(src.name, x[s:t], s / SR, t / SR) for s, t in segs]

    if a.limit and len(items) > a.limit:
        idx = sorted(set(np.linspace(0, len(items) - 1, a.limit).round().astype(int).tolist()))
        items = [items[i] for i in idx]  # rải đều cả bản ghi (đầu / giữa / cuối, mệt / tỉnh...)

    for k, (name, clip, st, en) in enumerate(items):
        fn = f"clips/{next_id + k:06d}.wav"
        write_wav(out / fn, to_pcm16(clip))
        rows.append({
            "file_name": fn, "transcription": "", "status": "new",
            # Khối 10 câu liền nhau, cứ khối thứ 5 vào test (~20%) -> câu test không "dính" ngữ cảnh với câu train
            "split": "test" if (k // 10) % 5 == 4 else "train",
            "source": name, "start": f"{st:.2f}", "end": f"{en:.2f}", "duration": f"{len(clip) / SR:.2f}",
            "draft": "", "draft_engine": "",
        })
    write_meta(out, rows)
    tot = sum(float(r["duration"] or 0) for r in rows)
    print(f"Đã thêm {len(items)} câu -> {out}  (tổng {len(rows)} câu, {tot / 60:.1f} phút; "
          f"test {sum(r['split'] == 'test' for r in rows)})")


def _frame_energy_db(x: np.ndarray) -> np.ndarray:
    hp = sosfilt(butter(2, 80.0 / (SR / 2), btype="highpass", output="sos"), x)
    n = len(hp) // FRAME
    return 10 * np.log10(np.mean(hp[: n * FRAME].reshape(n, FRAME) ** 2, axis=1) + 1e-12)


_SYL_SOS = butter(2, [300.0 / (SR / 2), 3000.0 / (SR / 2)], btype="band", output="sos")


def estimate_syllables(x: np.ndarray) -> int:
    """
    Ước số tiếng (âm tiết) = số đỉnh năng lượng dải 300-3000Hz (nguyên âm), cách nhau >= 80ms, nhô >= 2dB, không thấp
    hơn mức to (phân vị 95%) quá 15dB. Chỉnh trên 23 câu giọng Phong đã duyệt: lệch TB ~15% (1-2 tiếng) -> chỉ để GỢI Ý
    khi gõ (thiếu / thừa tiếng), không dùng để chấm.
    """
    from scipy.signal import find_peaks
    if len(x) < SR // 5:
        return 0
    e = _vowel_env_db(x)
    peaks, _ = find_peaks(e, prominence=2.0, distance=8, height=float(np.percentile(e, 95)) - 15.0)
    return len(peaks)


def syllable_range(x: np.ndarray) -> Tuple[int, int]:
    """
    Khoảng số tiếng (thấp, cao): đỉnh nguyên âm rõ (nhô >= 5dB) .. cả đỉnh yếu (nhô >= 0.7dB) - tiếng nhẹ như
    "thì, á, cái" khi nói nhanh chỉ nhô 1-2dB. Đo 101 câu Đúng (12/2026): số tiếng gõ nằm trong [thấp-1, cao+1] 86%.
    """
    from scipy.signal import find_peaks
    if len(x) < SR // 5:
        return 0, 0
    e = _vowel_env_db(x)
    top = float(np.percentile(e, 95))
    lo = len(find_peaks(e, prominence=5.0, distance=8, height=top - 12.0)[0])
    hi = len(find_peaks(e, prominence=0.7, distance=8, height=top - 25.0)[0])
    return lo, max(lo, hi)


def _vowel_env_db(x: np.ndarray) -> np.ndarray:
    """Đường năng lượng dải nguyên âm 300-3000Hz, khung 10ms, dB"""
    from scipy.signal import sosfiltfilt
    y = sosfiltfilt(_SYL_SOS, x)
    hop = SR // 100
    n = len(y) // hop
    e = np.sqrt(np.mean(y[: n * hop].reshape(n, hop) ** 2, axis=1))
    return 20 * np.log10(np.convolve(e, np.ones(4) / 4, mode="same") + 1e-6)


def forced_syllables(e: np.ndarray, n: int) -> Optional[List[Tuple[int, int]]]:
    """Cắt đúng n tiếng: chọn n đỉnh nguyên âm cao nhất (cách >= 80ms), ranh giới ở chỗ trũng giữa 2 đỉnh (khung 10ms)"""
    from scipy.signal import find_peaks
    pk, _ = find_peaks(e, distance=8, prominence=0.5)
    if n <= 0 or len(pk) < n:
        return None
    top = np.sort(pk[np.argsort(e[pk])[-n:]])
    bounds = [max(0, int(top[0]) - 15)]
    for p0, p1 in zip(top[:-1], top[1:]):
        bounds.append(int(p0) + int(np.argmin(e[p0:p1])))
    bounds.append(min(len(e), int(top[-1]) + 18))
    return list(zip(bounds[:-1], bounds[1:]))


def cut_clip(d: Path, rows: List[Dict[str, str]], file_name: str, at_sec: float, text: str) -> Tuple[str, str]:
    """
    Cắt 1 câu làm 2 tại ~at_sec (dò chỗ nhỏ tiếng nhất trong ±0.3s): phần đầu nhận chữ `text` (status ok, trống thì new),
    phần sau status new để nghe lại / bỏ sau. Tên mới <tên>a.wav, <tên>b.wav; file gốc giữ trên đĩa. Sửa `rows` tại chỗ.
    """
    i = next(k for k, r in enumerate(rows) if r["file_name"] == file_name)
    r = rows[i]
    x = np.frombuffer(read_clip_pcm(d, file_name), dtype=np.int16).astype(np.float32) / 32768.0
    e = np.convolve(_frame_energy_db(x), np.ones(5) / 5, mode="same")
    lo, hi = int(max(0.5, at_sec - 0.3) * 50), int(min(len(x) / SR - 0.5, at_sec + 0.3) * 50)
    if hi <= lo:
        raise ValueError(f"điểm cắt {at_sec:.2f}s quá sát đầu/cuối câu ({len(x) / SR:.2f}s)")
    cut = (lo + int(np.argmin(e[lo:hi]))) * FRAME
    stem = Path(file_name).stem
    st0 = float(r["start"] or 0)
    new = []
    for suf, s_smp, t_smp in (("a", 0, cut), ("b", cut, len(x))):
        fn = f"clips/{stem}{suf}.wav"
        write_wav(d / fn, to_pcm16(x[s_smp:t_smp]))
        new.append({**r, "file_name": fn, "start": f"{st0 + s_smp / SR:.2f}", "end": f"{st0 + t_smp / SR:.2f}",
                    "duration": f"{(t_smp - s_smp) / SR:.2f}", "draft": "", "draft_engine": "",
                    "suggest": "", "transcription": "", "status": "new"})
    text = " ".join(text.split())
    if text:
        new[0]["transcription"], new[0]["status"] = text, "ok"
    rows[i:i + 1] = new
    return new[0]["file_name"], new[0]["duration"]


MERGE_MAX_GAP = 1.5  # giây: hở hơn thế thì giữa 2 đoạn có thể là người khác nói -> không gộp


def merge_clips(d: Path, rows: List[Dict[str, str]], file_name: str) -> Dict[str, str]:
    """
    Gộp 1 câu với câu liền SAU nó (cả 2 chưa duyệt) thành 1 file mới <tên>-m.wav: nghe liền mạch để chép cả câu dài.
    Khoảng hở giữa 2 đoạn (nếu có) thay bằng im lặng tối đa 0.3s. File cũ giữ trên đĩa. Sửa `rows` tại chỗ.
    """
    i = next((k for k, r in enumerate(rows) if r["file_name"] == file_name), None)
    if i is None:
        raise ValueError("Đoạn này không còn - bấm F5 tải lại")
    if i + 1 >= len(rows):
        raise ValueError("Không có đoạn sau để gộp")
    a, b = rows[i], rows[i + 1]
    for r in (a, b):
        if r["status"] not in ("new", "draft"):
            raise ValueError(f"{r['file_name']} đã chấm rồi - chỉ gộp được 2 đoạn chưa chấm")
    if a["source"] != b["source"]:
        raise ValueError("2 đoạn khác file ghi âm gốc")
    gap = float(b["start"] or 0) - float(a["end"] or 0)
    if gap > MERGE_MAX_GAP:
        raise ValueError(f"2 đoạn cách nhau {gap:.1f}s (giữa có thể là người khác nói) - không gộp")
    sil = b"\x00\x00" * int(SR * min(max(gap, 0.0), 0.3))
    pcm = read_clip_pcm(d, a["file_name"]) + sil + read_clip_pcm(d, b["file_name"])
    stem, k = Path(a["file_name"]).stem + "-m", 1
    fn = f"clips/{stem}.wav"
    while (d / fn).exists():  # gộp lại lần nữa sau khi tách / F5 -> tên mới, không ghi đè file cũ
        k += 1
        fn = f"clips/{stem}{k}.wav"
    write_wav(d / fn, pcm)
    dur = len(pcm) / 2 / SR
    st = float(a["start"] or 0)
    merged = {**a, "file_name": fn, "start": f"{st:.2f}", "end": f"{st + dur:.2f}", "duration": f"{dur:.2f}",
              "split": "test" if "test" in (a["split"], b["split"]) else a["split"],
              "draft": " ".join(x for x in (a["draft"], b["draft"]) if x), "suggest": "", "transcription": "",
              "status": "draft" if (a["draft"] or b["draft"]) else "new"}
    rows[i:i + 2] = [merged]
    return merged


def cmd_split(a: argparse.Namespace) -> None:
    """
    Chia nhỏ các câu CHƯA DUYỆT (new / draft) dài hơn --max-sec tại chỗ nhỏ tiếng nhất -> dễ nghe & chép hơn.
    Câu đã duyệt (ok / skip) giữ nguyên. Câu con: <tên>_1.wav, _2.wav..., status new, cùng split train/test với câu gốc.
    File wav gốc vẫn giữ trên đĩa; metadata.csv cũ sao lưu thành metadata.csv.bak-<giờ>.
    """
    d = Path(a.dir)
    rows = read_meta(d)
    max_f, min_f = int(a.max_sec * 50), int(a.min_sec * 50)
    children: Dict[str, List[Dict[str, str]]] = {}  # câu gốc -> các câu con
    n_par = n_sub = 0
    for r in rows:
        dur = float(r["duration"] or 0)
        if r["status"] not in ("new", "draft") or dur <= a.max_sec:
            continue
        x = np.frombuffer(read_clip_pcm(d, r["file_name"]), dtype=np.int16).astype(np.float32) / 32768.0
        e = _frame_energy_db(x)
        parts = _split_long(e, 0, len(e), max_f, min_f)
        if len(parts) < 2:
            continue
        n_par += 1
        kids = children.setdefault(r["file_name"], [])
        stem = Path(r["file_name"]).stem
        st0 = float(r["start"] or 0)
        for k, (s, t) in enumerate(parts, 1):
            s_smp = s * FRAME
            t_smp = len(x) if k == len(parts) else t * FRAME  # mẩu cuối lấy hết phần đuôi
            fn = f"clips/{stem}_{k}.wav" if "_" not in stem else f"clips/{stem}{chr(96 + k)}.wav"
            write_wav(d / fn, to_pcm16(x[s_smp:t_smp]))
            kids.append({
                "file_name": fn, "transcription": "", "status": "new", "split": r["split"], "source": r["source"],
                "start": f"{st0 + s_smp / SR:.2f}", "end": f"{st0 + t_smp / SR:.2f}",
                "duration": f"{(t_smp - s_smp) / SR:.2f}", "draft": "", "draft_engine": "",
            })
            n_sub += 1
    if not n_par:
        print(f"Không có câu chưa duyệt nào dài hơn {a.max_sec}s")
        return
    shutil.copy2(meta_path(d), d / f"metadata.csv.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    # Đọc lại bản MỚI NHẤT (trang duyệt có thể vừa lưu) - câu vừa được duyệt thì giữ nguyên, không chia
    out_rows: List[Dict[str, str]] = []
    with meta_lock(d):
        for r in read_meta(d):
            kids = children.get(r["file_name"])
            if kids and r["status"] in ("new", "draft"):
                out_rows.extend(kids)
            else:
                out_rows.append(r)
        write_meta(d, out_rows)
    durs = [float(r["duration"]) for r in out_rows]
    print(f"Chia {n_par} câu dài -> {n_sub} câu ngắn. Tổng {len(out_rows)} câu, "
          f"dài nhất {max(durs):.1f}s, trung vị {float(np.median(durs)):.1f}s")
    print(f"Câu mới chưa có nháp: python tools/stt_bench.py draft {d} --engine scribe")


# ----------------------------------------------------------------------------- bộ STT
def preprocess(pcm: bytes, mode: str) -> bytes:
    if mode == "raw":
        return pcm
    from autobot.audio.dsp import clean_and_normalize_pcm
    return clean_and_normalize_pcm(pcm, bandpass=(mode == "bandpass"), hum_notch=False)


class Engine:
    name = "?"
    workers = 4

    def transcribe(self, pcm: bytes) -> Optional[str]:
        """PCM 16kHz -> chữ. "" = không nghe ra lời; None = lỗi gọi (không tính vào điểm)"""
        raise NotImplementedError


class GoogleEngine(Engine):
    def __init__(self) -> None:
        import speech_recognition as sr
        from autobot.config.store import CFG
        self.sr, self.lang, self.name = sr, CFG["stt_language"], "google"

    def transcribe(self, pcm: bytes) -> Optional[str]:
        r = self.sr.Recognizer()
        with self.sr.AudioFile(io.BytesIO(wav_bytes(pcm))) as src:
            audio = r.record(src)
        for attempt in range(3):
            try:
                return r.recognize_google(audio, language=self.lang)
            except self.sr.UnknownValueError:
                return ""
            except Exception as e:
                err = e
                time.sleep(2 * (attempt + 1))
        print(f"  google lỗi: {err}")
        return None


class ScribeEngine(Engine):
    def __init__(self, model: str) -> None:
        from autobot.config.store import CFG
        from autobot.stt.elevenlabs_stt import api_key
        if not api_key():
            raise RuntimeError("chưa có ELEVENLABS_STT_API_KEY / ELEVENLABS_API_KEY")
        if model:
            CFG["elevenlabs_stt_model"] = model  # chỉ trong tiến trình đo, không ghi settings.json
        self.name = f"scribe:{CFG['elevenlabs_stt_model']}"

    def transcribe(self, pcm: bytes) -> Optional[str]:
        from autobot.stt.elevenlabs_stt import scribe_transcribe
        return scribe_transcribe(pcm)  # None khi lỗi (401 thiếu quyền, mạng...) - lý do đã ghi log


GEMINI_PROMPT = (
    "Chép lại NGUYÊN VĂN lời nói tiếng Việt trong đoạn âm thanh: giữ từ địa phương, từ lóng, từ tiếng Anh, "
    "không sửa câu cho hay hơn, không thêm lời giải thích, nhãn người nói hay dấu ngoặc. "
    "Không có lời nói thì trả về chuỗi rỗng."
)


class GeminiEngine(Engine):
    workers = 3

    def __init__(self, model: str, hint: str) -> None:
        from google import genai
        from google.genai import types
        from autobot.config.store import CFG
        from autobot.core.secrets import get_secret
        key = get_secret("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("chưa có GEMINI_API_KEY")
        self.types, self.client = types, genai.Client(api_key=key)
        self.model = model or CFG["gemini_model"]
        self.prompt = GEMINI_PROMPT + (f"\nNgữ cảnh / từ hay gặp: {hint}" if hint else "")
        self.name = f"gemini:{self.model}"

    def transcribe(self, pcm: bytes) -> Optional[str]:
        part = self.types.Part.from_bytes(data=wav_bytes(pcm), mime_type="audio/wav")
        cfg = self.types.GenerateContentConfig(temperature=0)
        err: Optional[Exception] = None
        for attempt in range(4):
            try:
                r = self.client.models.generate_content(model=self.model, contents=[self.prompt, part], config=cfg)
                return (r.text or "").strip().strip('"“”')
            except Exception as e:  # 429 / 503 quá tải -> chờ rồi thử lại
                err = e
                time.sleep(3 * 2 ** attempt)
        print(f"  gemini lỗi: {str(err)[:200]}")
        return None


class WhisperEngine(Engine):
    workers = 1

    def __init__(self, model: str, hint: str) -> None:
        _ml_libs()
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise RuntimeError("chưa cài faster-whisper: pip install faster-whisper")
        model = model or "large-v3-turbo"
        print(f"  nạp Whisper {model} (CPU int8, lần đầu tải model)...")
        self.model = WhisperModel(model, device="cpu", compute_type="int8")
        self.hint, self.name = hint or None, f"whisper:{Path(model).name if os.path.isdir(model) else model}"

    def transcribe(self, pcm: bytes) -> Optional[str]:
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        segs, _ = self.model.transcribe(audio, language="vi", beam_size=5, initial_prompt=self.hint,
                                        condition_on_previous_text=False, vad_filter=False)
        return " ".join(s.text.strip() for s in segs).strip()


# ----------------------------------------------------------------------------- AI đoán câu theo ngữ cảnh
def load_context_text(path: Path) -> str:
    """Slide HTML -> văn bản theo từng slide ([Slide N] ...); file .txt/.md đọc nguyên văn"""
    raw = path.read_text(encoding="utf-8", errors="ignore")
    if path.suffix.lower() not in (".html", ".htm"):
        return raw.strip()
    import html as htmllib
    raw = re.sub(r"(?is)<(style|script|svg|head)\b.*?</\1>", " ", raw)
    secs = re.findall(r"(?is)<section\b[^>]*>(.*?)</section>", raw) or [raw]
    out = []
    for k, sec in enumerate(secs, 1):
        sec = re.sub(r"(?i)<br\s*/?>|</(p|h\d|li|div|tr|td|th)>", "\n", sec)
        lines = (" ".join(ln.split()) for ln in htmllib.unescape(re.sub(r"<[^>]+>", " ", sec)).splitlines())
        out.append(f"[Slide {k}] " + " / ".join(ln for ln in lines if ln))
    return "\n".join(out)


def find_context_file(d: Path) -> Optional[Path]:
    for name in ("context.html", "context.htm", "context.md", "context.txt"):
        if (d / name).is_file():
            return d / name
    return None


SUGGEST_PROMPT = """Bạn giúp chép lời một người PHÁT ÂM KHÔNG TRÒN CHỮ: phụ âm đầu và vần thường bị méo, nhưng nhịp câu, số tiếng
và phần lớn thanh điệu vẫn đúng. Người nghe quen giọng vẫn hiểu nhờ ngữ cảnh. Máy nhận dạng thường nghe ra câu "gần âm"
nhưng sai nghĩa (VD người nói "Một là phần human là phần của con người", máy nghe "một hạ ẩn nhuộm u bằng hạ ẩn nhuộm răng người").

Đây là buổi người đó TRÌNH BÀY theo bộ slide dưới đây (thường nói lần lượt theo thứ tự slide, diễn giải bằng lời nói tự nhiên).
=== NỘI DUNG SLIDE ===
{slides}
=== HẾT SLIDE ===

Các câu NGAY TRƯỚC (đã được người quen giọng xác nhận ĐÚNG, theo thời gian):
{prev}
{next}
{local}CÂU CẦN ĐOÁN: ở giây {start} của bản ghi, dài {dur}s, ước khoảng {syl} tiếng (sai số ±2).
Bản nghe máy (sai nhiều, chỉ gần âm): "{draft}"
{sylg}{audio_note}
Hãy đoán câu người đó THẬT SỰ nói: văn nói tự nhiên (giữ "thì", "á", "nha", "nói chung"...), số viết bằng chữ, từ tiếng Anh
giữ nguyên (AI, human, prompt, agent...). Số tiếng nên khớp ước lượng. Bám âm thanh và mạch trình bày; không bịa thêm ý.
Đoạn có thể bắt đầu / kết thúc giữa câu. Trả về JSON: {{"text": "<câu đoán>", "confidence": <0..1>}}"""


class Suggester:
    """Gemini đoán câu từ: slide + câu đã duyệt xung quanh + bản nghe máy + số tiếng ước + (tùy chọn) âm thanh"""

    def __init__(self, d: Path, model: str = "", audio: bool = True, context: Optional[Path] = None) -> None:
        from google import genai
        from google.genai import types
        from autobot.config.store import CFG
        from autobot.core.secrets import get_secret
        key = get_secret("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("chưa có GEMINI_API_KEY")
        self.types, self.client, self.d, self.audio = types, genai.Client(api_key=key), d, audio
        self.models = list(dict.fromkeys([m for m in (model, "gemini-3.5-flash", CFG["gemini_model"]) if m]))
        ctx = context or find_context_file(d)
        self.slides = load_context_text(ctx) if ctx else "(không có)"
        self.context_name = ctx.name if ctx else ""

    def suggest(self, rows: List[Dict[str, str]], file_name: str, syl: int, local: str = "",
                sylg: str = "") -> Optional[Tuple[str, float, str]]:
        r = next(x for x in rows if x["file_name"] == file_name)
        st = float(r["start"] or 0)
        same = [x for x in rows if x["source"] == r["source"] and x["status"] == "ok" and x["file_name"] != file_name]
        prev = sorted((x for x in same if float(x["start"] or 0) < st), key=lambda x: float(x["start"] or 0))[-10:]
        nxt = sorted((x for x in same if float(x["start"] or 0) > st), key=lambda x: float(x["start"] or 0))[:3]
        fmt = lambda xs: "\n".join(f'- [{float(x["start"]):.0f}s] {x["transcription"]}' for x in xs)  # noqa: E731
        prompt = SUGGEST_PROMPT.format(
            slides=self.slides, prev=fmt(prev) or "(chưa có)",
            next=("Các câu NGAY SAU (đã xác nhận):\n" + fmt(nxt) + "\n") if nxt else "",
            start=f"{st:.0f}", dur=r["duration"], syl=syl or "?", draft=r["draft"] or "(không có)",
            audio_note="Âm thanh của câu được đính kèm - nghe kỹ nhịp, số tiếng, thanh điệu." if self.audio else "",
            local=(f"NGỮ CẢNH ĐÚNG LÚC NÀY (rất sát lời nói - người nói thường vừa nói vừa gõ / chỉ vào đây):\n{local}\n\n"
                   if local else ""),
            sylg=(f"Ghép mẫu từng tiếng theo giọng người này (độ tin THẤP, mỗi vị trí: tiếng gần nhất (2 tiếng kế)): "
                  f"{sylg}\n" if sylg else ""))
        contents: List = [prompt]
        if self.audio:
            contents.append(self.types.Part.from_bytes(data=wav_bytes(read_clip_pcm(self.d, file_name)),
                                                       mime_type="audio/wav"))
        cfg = self.types.GenerateContentConfig(temperature=0.2, response_mime_type="application/json")
        err: Optional[Exception] = None
        for model in self.models:
            for attempt in range(2):
                try:
                    res = self.client.models.generate_content(model=model, contents=contents, config=cfg)
                    txt = (res.text or "").strip()
                    try:
                        j = json.loads(txt)
                        if isinstance(j, list):
                            j = j[0] if j else {}
                        return " ".join(str(j.get("text", "")).split()), float(j.get("confidence") or 0), model
                    except (ValueError, AttributeError):
                        return " ".join(txt.strip('"“”').split()), 0.0, model
                except Exception as e:  # 429 hết lượt / 503 quá tải -> thử lại rồi đổi model
                    err = e
                    time.sleep(2 * (attempt + 1))
        print(f"  gemini lỗi: {str(err)[:200]}")
        return None


def cmd_suggest_eval(a: argparse.Namespace) -> None:
    """Đo 'AI đoán câu' trên các câu ĐÃ DUYỆT: che chữ đúng của câu đang đoán, chỉ dùng câu đã duyệt khác làm ngữ cảnh"""
    d = Path(a.dir)
    _init_autobot()
    sg = Suggester(d, a.model, audio=not a.no_audio)
    rows = read_meta(d)
    ok = [r for r in rows if r["status"] == "ok"]
    if a.limit:
        ok = ok[-a.limit:]
    print(f"Đoán {len(ok)} câu đã duyệt (model {sg.models[0]}, âm thanh {'có' if sg.audio else 'không'}, "
          f"ngữ cảnh {sg.context_name or 'không'})")
    W = N = Wd = 0
    out = []
    for r in ok:
        syl = estimate_syllables(np.frombuffer(read_clip_pcm(d, r["file_name"]), np.int16).astype(np.float32) / 32768.0)
        res = sg.suggest(rows, r["file_name"], syl)
        if res is None:
            continue
        ref = normalize_words(r["transcription"])
        e, ed = edit_distance(ref, normalize_words(res[0])), edit_distance(ref, normalize_words(r["draft"]))
        W, Wd, N = W + e, Wd + ed, N + len(ref)
        out.append({"file": r["file_name"], "ref": r["transcription"], "ai": res[0], "conf": res[1], "draft": r["draft"]})
        print(f"{Path(r['file_name']).stem:9} lỗi {e}/{len(ref)} | đúng: {r['transcription']}\n{'':9} AI: {res[0]}  ({res[1]:.2f})")
    if N:
        print(f"\nWER  AI đoán theo ngữ cảnh: {W / N:.0%}   |   nháp Scribe: {Wd / N:.0%}   ({len(out)} câu, {N} tiếng)")
    (d / "results").mkdir(exist_ok=True)
    tag = "audio" if sg.audio else "text"
    (d / "results" / f"suggest_eval_{tag}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


# ----------------------------------------------------------------------------- gợi ý theo thời gian (hints.csv)
HINT_FIELDS = ["start", "end", "kind", "text"]


def parse_ts(v: str) -> float:
    """'1:15:20' / '03:29.63' / '209.6' -> giây"""
    sec = 0.0
    for part in str(v).strip().split(":"):
        sec = sec * 60 + float(part or 0)
    return sec


def read_hints(d: Path) -> List[Dict]:
    p = d / "hints.csv"
    if not p.exists():
        return []
    with open(p, encoding="utf-8", newline="") as f:
        return [{"start": float(r["start"]), "end": float(r["end"]), "kind": r["kind"], "text": r["text"]}
                for r in csv.DictReader(f)]


def hints_text(hints: List[Dict], t0: float, t1: float) -> str:
    on = [h for h in hints if h["start"] <= t1 and h["end"] >= t0]
    label = {"notepad": "Người nói tự gõ trên màn hình lúc này", "slide": "Màn hình / slide lúc này"}
    return "\n".join(f"- {label.get(h['kind'], h['kind'])}: {h['text']}" for h in on)


def cmd_import_hints(a: argparse.Namespace) -> None:
    """
    Nhập gợi ý theo khoảng thời gian (VD chữ người nói gõ trên màn hình, slide đang chiếu) từ CSV xuất ra rồi bổ sung:
    lấy các dòng CHƯA có trạng thái Đúng/Bỏ, cột thời gian bắt đầu/kết thúc + cột gợi ý. Gộp vào <dir>/hints.csv.
    """
    d = Path(a.dir)
    with open(a.csv, encoding="utf-8-sig", newline="") as f:
        src = list(csv.DictReader(f))
    col = lambda r, *names: next((r[n] for n in names if n in r and r[n] is not None), "")  # noqa: E731
    hints = {(h["start"], h["end"], h["text"]): h for h in read_hints(d)}
    added = 0
    for r in src:
        if col(r, "Trạng thái", "status").strip():
            continue  # câu đã chấm - không phải gợi ý mới
        text = " ".join(col(r, "AI đoán", "hint", "text").split())
        st, en = col(r, "Bắt đầu (trong bản ghi)", "start"), col(r, "Kết thúc", "end")
        if not text or not st or not en:
            continue
        origin = col(r, "Nguồn AI đoán", "kind")
        kind = "slide" if "slide" in origin.lower() or "không có notepad" in origin.lower() else "notepad"
        h = {"start": parse_ts(st), "end": parse_ts(en), "kind": kind, "text": text}
        if (h["start"], h["end"], text) not in hints:
            hints[(h["start"], h["end"], text)] = h
            added += 1
    rows = sorted(hints.values(), key=lambda h: h["start"])
    with open(d / "hints.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HINT_FIELDS)
        w.writeheader()
        w.writerows({**h, "start": f"{h['start']:.2f}", "end": f"{h['end']:.2f}"} for h in rows)
    meta = read_meta(d)
    cover = sum(1 for r in meta if hints_text(rows, float(r["start"] or 0), float(r["end"] or 0)))
    print(f"Thêm {added} gợi ý (tổng {len(rows)}): {sum(h['kind'] == 'notepad' for h in rows)} chữ gõ trên màn hình, "
          f"{sum(h['kind'] == 'slide' for h in rows)} slide. {cover}/{len(meta)} câu nằm trong khoảng có gợi ý.")


# ----------------------------------------------------------------------------- ghép âm từng từ (giọng riêng)
W2V_MODEL = "nguyenvulebinh/wav2vec2-base-vietnamese-250h"  # wav2vec2 tiếng Việt (~250 giờ), CTC theo ký tự
W2V_LAYER = 6  # lớp giữa: đo trên 85 câu Đúng, ghép từ tốt hơn lớp cuối (45% so với 39%)


class W2V:
    """wav2vec2 tiếng Việt: xác suất ký tự CTC + đặc trưng lớp giữa, khung 20ms; lưu đệm <dir>/results/w2v/<tên>.npz"""

    def __init__(self, d: Path) -> None:
        _ml_libs()
        import torch
        from transformers import Wav2Vec2CTCTokenizer, Wav2Vec2FeatureExtractor, Wav2Vec2ForCTC
        torch.set_num_threads(os.cpu_count() or 4)
        self.torch = torch
        tok = Wav2Vec2CTCTokenizer.from_pretrained(W2V_MODEL)
        self.fe = Wav2Vec2FeatureExtractor.from_pretrained(W2V_MODEL)
        self.net = Wav2Vec2ForCTC.from_pretrained(W2V_MODEL).eval()
        self.vocab = tok.get_vocab()
        self.inv = {i: c for c, i in self.vocab.items()}
        self.blank = tok.pad_token_id
        self.delim = self.vocab[tok.word_delimiter_token]
        self.d = d
        self.cache = d / "results" / "w2v"
        self.cache.mkdir(parents=True, exist_ok=True)

    def feats(self, fn: str) -> Tuple[np.ndarray, np.ndarray]:
        p = self.cache / (Path(fn).stem + ".npz")
        if p.exists():
            z = np.load(p)
            if f"h{W2V_LAYER}" in z:
                return z["lp"].astype(np.float32), z[f"h{W2V_LAYER}"].astype(np.float32)
        x = np.frombuffer(read_clip_pcm(self.d, fn), np.int16).astype(np.float32) / 32768.0
        inp = self.fe(x, sampling_rate=SR, return_tensors="pt")
        with self.torch.inference_mode():
            out = self.net(inp.input_values, output_hidden_states=True)
        lp = self.torch.log_softmax(out.logits[0], -1).numpy()
        h = out.hidden_states[W2V_LAYER][0].numpy()
        np.savez(p, lp=lp.astype(np.float16), **{f"h{W2V_LAYER}": h.astype(np.float16)})
        return lp, h

    def spans(self, lp: np.ndarray, words: List[str]) -> Optional[List[Tuple[int, int]]]:
        """Câu ĐÃ BIẾT -> ranh giới từng từ (khung 20ms) bằng căn CTC (Viterbi); None nếu không căn được"""
        toks: List[int] = []
        owner: List[int] = []
        for i, w in enumerate(words):
            cs = [self.vocab[c] for c in unicodedata.normalize("NFC", w) if c in self.vocab]
            if not cs:
                return None
            if i:
                toks.append(self.delim)
                owner.append(-1)
            toks += cs
            owner += [i] * len(cs)
        al = ctc_align(lp, toks, self.blank)
        if al is None:
            return None
        fr: Dict[int, List[int]] = {}
        for t, k in enumerate(al):
            if k >= 0 and owner[k] >= 0:
                fr.setdefault(owner[k], []).append(t)
        if len(fr) != len(words):
            return None
        sp = [(min(fr[i]), max(fr[i]) + 1) for i in range(len(words))]
        return _widen(sp, lp.shape[0])

    def guess_spans(self, lp: np.ndarray) -> List[Tuple[int, int]]:
        """Câu CHƯA BIẾT -> ranh giới từ theo chữ wav2vec2 tự nghe (ký tự | giữa 2 từ)"""
        sp: List[Tuple[int, int]] = []
        s0, last = None, None
        for t, i in enumerate(lp.argmax(1).tolist()):
            if i == self.blank:
                last = None
                continue
            if i == self.delim:
                if s0 is not None:
                    sp.append((s0, t))
                s0, last = None, None
                continue
            if i != last and s0 is None:
                s0 = t
            last = i
        if s0 is not None:
            sp.append((s0, lp.shape[0]))
        return _widen(sp, lp.shape[0]) if sp else []


def ctc_align(lp: np.ndarray, toks: List[int], blank: int) -> Optional[np.ndarray]:
    """Viterbi CTC: chỉ số token (trong toks) của từng khung, -1 = blank"""
    ext = [blank]
    for t in toks:
        ext += [t, blank]
    T, S = lp.shape[0], len(ext)
    if T < len(toks):
        return None
    e = np.asarray(ext)
    em = lp[:, e]
    neg = np.float32(-1e9)
    dp = np.full((T, S), neg, np.float32)
    bp = np.zeros((T, S), np.int8)
    dp[0, 0], dp[0, 1] = em[0, 0], em[0, 1]
    skip = np.zeros(S, bool)
    skip[2:] = (e[2:] != blank) & (e[2:] != e[:-2])
    for t in range(1, T):
        a = dp[t - 1]
        st = np.stack([a, np.r_[neg, a[:-1]], np.where(skip, np.r_[neg, neg, a[:-2]], neg)])
        k = st.argmax(0)
        dp[t] = st[k, np.arange(S)] + em[t]
        bp[t] = k
    s = S - 1 if dp[-1, S - 1] >= dp[-1, S - 2] else S - 2
    path = np.empty(T, int)
    for t in range(T - 1, -1, -1):
        path[t] = s
        s -= int(bp[t, s])
    return np.where(path % 2 == 1, (path - 1) // 2, -1)


def _widen(sp: List[Tuple[int, int]], T: int) -> List[Tuple[int, int]]:
    """CTC bắt ký tự rất hẹp -> nới ranh giới ra giữa khoảng trống 2 từ"""
    out = []
    for i, (s, t) in enumerate(sp):
        s2 = (sp[i - 1][1] + s) // 2 if i else max(0, s - 3)
        t2 = (t + sp[i + 1][0]) // 2 if i + 1 < len(sp) else min(T, t + 3)
        out.append((s2, max(t2, s2 + 1)))
    return out


def _span_vec(H: np.ndarray, s: int, t: int) -> np.ndarray:
    """Từ [s,t) khung 20ms -> 3 lát trung bình đặc trưng (chuẩn hóa độ dài)"""
    s = min(s, len(H) - 1)
    seg = H[s:max(min(t, len(H)), s + 1)]
    parts = np.array_split(seg, 3) if len(seg) >= 3 else [seg, seg, seg]
    v = np.concatenate([p.mean(axis=0) for p in parts])
    return v / (np.linalg.norm(v) + 1e-9)


def _vote(sim: np.ndarray, L: np.ndarray, k: int = 9) -> List[Tuple[str, float]]:
    """k mẫu giống nhất bỏ phiếu (mẫu càng giống càng nặng phiếu) -> [(từ, tỉ lệ phiếu)] giảm dần"""
    sc: Dict[str, float] = {}
    for j in np.argsort(-sim)[:k]:
        sc[str(L[j])] = sc.get(str(L[j]), 0.0) + max(float(sim[j]), 0.0) ** 4
    tot = sum(sc.values()) + 1e-9
    return [(w, v / tot) for w, v in sorted(sc.items(), key=lambda kv: -kv[1])]


def _words_q(text: str) -> List[str]:
    return [w for tok in (text or "").split() for w in (["?"] if tok == "?" else normalize_words(tok))]


def cmd_sylguess(a: argparse.Namespace) -> None:
    """
    Đoán TỪNG TỪ theo mẫu giọng của chính người nói. Kho mẫu = câu đã chấm Đúng, ranh giới từng từ căn bằng wav2vec2
    tiếng Việt theo đúng câu đã gõ (câu có "?" chưa dùng). Câu cần đoán = --limit câu chưa chấm kế tiếp: wav2vec2 tự
    cắt từ, mỗi từ lấy 9 mẫu giống nhất bỏ phiếu -> 3 gợi ý. Đo 85 câu Đúng (12/2026): ranh giới chuẩn đúng ~45%;
    tự cắt cả câu WER ~76% -> chỉ là gợi ý. Kết quả: <dir>/results/syl_guess.json (trang duyệt tự hiện).
    """
    d = Path(a.dir)
    rows = read_meta(d)
    t0 = time.time()
    m = W2V(d)
    print(f"nạp {W2V_MODEL}: {time.time() - t0:.0f}s")
    labs: List[str] = []
    vecs: List[np.ndarray] = []
    owner: List[int] = []
    ok = [r for r in rows if r["status"] == "ok"]
    used = 0
    for k, r in enumerate(ok, 1):
        words = _words_q(r["transcription"])
        if not words or "?" in words:
            continue
        lp, H = m.feats(r["file_name"])
        sp = m.spans(lp, words)
        if not sp:
            continue
        used += 1
        for w, (s, t) in zip(words, sp):
            labs.append(w)
            vecs.append(_span_vec(H, s, t))
            owner.append(k)
        print(f"\r  kho mẫu: {k}/{len(ok)} câu", end="", flush=True)
    if not vecs:
        raise SystemExit("Chưa có câu Đúng nào dùng được làm mẫu")
    V, L, O = np.asarray(vecs), np.asarray(labs), np.asarray(owner)
    print(f"\nKho mẫu: {used}/{len(ok)} câu Đúng, {len(L)} từ, {len(set(labs))} từ khác nhau ({time.time() - t0:.0f}s)")
    S = V @ V.T
    S[O[:, None] == O[None, :]] = -9  # đo bỏ chính câu đó
    pr = [_vote(S[i], L) for i in range(len(L))]
    t1 = np.mean([p[0][0] == l for p, l in zip(pr, L)])
    t3 = np.mean([l in [w for w, _ in p[:3]] for p, l in zip(pr, L)])
    print(f"Độ chính xác khi biết ranh giới từ (đo bỏ chính câu đó): đúng {t1:.0%}, nằm trong 3 gợi ý {t3:.0%}")

    todo = [r for r in rows if r["status"] not in ("ok", "skip")][: a.limit]
    out_p = d / "results" / "syl_guess.json"
    result: Dict[str, Dict] = {}  # kho mẫu đã đổi -> làm lại từ đầu
    for k, r in enumerate(todo, 1):
        lp, H = m.feats(r["file_name"])
        slots = []
        for s, t in m.guess_spans(lp):
            vt = _vote(V @ _span_vec(H, s, t), L)
            slots.append([[w, round(v, 2)] for w, v in vt[:3]])
        if slots:
            result[r["file_name"]] = {"n": len(slots), "slots": slots, "templates": len(L), "engine": "w2v"}
        print(f"\r  đoán: {k}/{len(todo)} câu ({time.time() - t0:.0f}s)", end="", flush=True)
        if k % 20 == 0:
            out_p.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    out_p.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    print(f"\nXong {len(todo)} câu -> {out_p} (bấm F5 trên trang duyệt)")


# Quy ước chép chữ: từ tiếng Anh viết đúng chính tả tiếng Anh của từ người nói MUỐN nói (không phiên âm, không ngoặc),
# số viết bằng chữ như đọc, từ không hiểu = "?" đứng riêng. Bảng dưới sửa tự động các biến thể hay gặp khi lưu.
CANON = [
    (r"ô\s*kê|o\s*kê|okê|okay|ok", "OK"),
    (r"fine[\s-]*tun+ing|fire\s*tung\s*ning", "fine-tuning"),
    (r"pre[\s-]*train+ing", "pre-training"),
    (r"deloy|đi\s*loi", "deploy"),
    (r"con\s*tếch\s*win\s*đâu|context\s*windows", "context window"),
]


_VI_DIG = ["không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín"]


def num_vi(n: int) -> str:
    """Số nguyên 0..9999 -> chữ như đọc (giọng Nam: "ngàn", "lẻ")"""
    if n < 10:
        return _VI_DIG[n]
    if n < 100:
        t, u = divmod(n, 10)
        head = "mười" if t == 1 else _VI_DIG[t] + " mươi"
        tail = "" if u == 0 else " lăm" if u == 5 else " mốt" if (u == 1 and t > 1) else " " + _VI_DIG[u]
        return head + tail
    if n < 1000:
        h, r = divmod(n, 100)
        return _VI_DIG[h] + " trăm" + ("" if r == 0 else " lẻ " + _VI_DIG[r] if r < 10 else " " + num_vi(r))
    th, r = divmod(n, 1000)
    return num_vi(th) + " ngàn" + ("" if r == 0 else " không trăm " + num_vi(r) if r < 100 else " " + num_vi(r))


def canon_text(t: str) -> str:
    t = " ".join(str(t or "").split())
    t = re.sub(r"(?<![\w.,-])\d{1,4}(?![\w.,]*\w)", lambda m: num_vi(int(m.group(0))), t)  # "1 cái" -> "một cái"
    t = re.sub(r"(?<!\S)\?(?=\S)|(?<=\S)\?(?=\S)", "? ", t)  # "?ví" -> "? ví" ("?" luôn đứng riêng)
    for pat, rep_ in CANON:
        t = re.sub(r"(?<!\w)(?:" + pat + r")(?!\w)", rep_, t, flags=re.IGNORECASE)
    return " ".join(t.split())


def sylguess_top1(g: Optional[Dict]) -> str:
    return " ".join(sl[0][0] for sl in g["slots"]) if g else ""


def sylguess_text(g: Optional[Dict]) -> str:
    if not g:
        return ""
    return " ".join(sl[0][0] + ("(" + "/".join(w for w, _ in sl[1:]) + ")" if len(sl) > 1 else "") for sl in g["slots"])


def make_engine(spec: str, hint: str = "") -> Engine:
    kind, _, arg = spec.strip().partition(":")
    if kind == "google":
        return GoogleEngine()
    if kind == "scribe":
        return ScribeEngine(arg)
    if kind == "gemini":
        return GeminiEngine(arg, hint)
    if kind == "whisper":
        return WhisperEngine(arg, hint)
    raise SystemExit(f"Không biết bộ STT '{spec}' (google | scribe[:model] | gemini[:model] | whisper:<model>)")


def _ml_libs() -> None:
    """Thư viện nặng (torch, transformers, faster-whisper) cài riêng ngoài Python hệ thống:
    %LOCALAPPDATA%/AutoBot/pylib (hoặc biến AUTOBOT_PYLIB). Chỉ nạp khi lệnh cần tới."""
    p = os.environ.get("AUTOBOT_PYLIB") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "AutoBot" / "pylib")
    if Path(p).is_dir() and p not in sys.path:
        sys.path.insert(0, p)


def _init_autobot() -> None:
    """Nạp settings.json + .env như server (khóa API, ngôn ngữ, model) - tắt bớt log ồn khi import"""
    from autobot.config.store import load_settings
    load_settings()


def run_parallel(items: Sequence, fn: Callable, workers: int, label: str) -> List:
    out: List = [None] * len(items)
    done = [0]
    lock = threading.Lock()

    def job(i: int) -> None:
        out[i] = fn(items[i])
        with lock:
            done[0] += 1
            print(f"\r  {label}: {done[0]}/{len(items)}", end="", flush=True)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        list(ex.map(job, range(len(items))))
    print()
    return out


# ----------------------------------------------------------------------------- draft
def merge_drafts(d: Path, done: Dict[str, Tuple[str, str]]) -> None:
    """Ghi nháp vào metadata.csv MỚI NHẤT (đọc lại trước khi ghi) -> không đè câu người dùng vừa duyệt trên trang review"""
    if not done:
        return
    with meta_lock(d):
        rows = read_meta(d)
        for r in rows:
            if r["file_name"] in done:
                r["draft"], r["draft_engine"] = done[r["file_name"]]
                if r["status"] in ("new", "draft"):
                    r["transcription"], r["status"] = r["draft"], "draft"
        write_meta(d, rows)


def cmd_draft(a: argparse.Namespace) -> None:
    d = Path(a.dir)
    _init_autobot()
    eng = make_engine(a.engine, a.hint)
    rows = read_meta(d)
    todo = [r for r in rows if r["status"] == "new" or (a.redo and r["status"] == "draft")]
    if not todo:
        print("Không còn câu nào cần chép nháp (status=new). Dùng --redo để chép lại các câu status=draft.")
        return
    print(f"Chép nháp {len(todo)} câu bằng {eng.name} (tiền xử lý {a.preprocess})")
    lock = threading.Lock()
    pending: Dict[str, Tuple[str, str]] = {}

    def one(r: Dict[str, str]) -> None:
        text = eng.transcribe(preprocess(read_clip_pcm(d, r["file_name"]), a.preprocess))
        if text is None:
            return
        with lock:
            pending[r["file_name"]] = (text, eng.name)
            if len(pending) >= 20:
                merge_drafts(d, pending)
                pending.clear()

    run_parallel(todo, one, a.workers or eng.workers, "nháp")
    with lock:
        merge_drafts(d, pending)
    print(f"Xong. Tiếp theo: python tools/stt_bench.py review {d}")


# ----------------------------------------------------------------------------- review (trang web cục bộ)
REVIEW_HTML = r"""<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>Duyệt câu - STT bench</title>
<style>
body{font-family:system-ui,Segoe UI,sans-serif;margin:0;background:#f4f5f7;color:#222}
header{position:sticky;top:0;background:#fff;border-bottom:1px solid #ddd;padding:10px 16px;display:flex;gap:16px;align-items:center;flex-wrap:wrap;z-index:2}
header b{font-size:15px} .help{color:#666;font-size:12px}
main{max-width:980px;margin:12px auto;padding:0 12px}
.row{background:#fff;border:1px solid #ddd;border-left:5px solid #bbb;border-radius:6px;padding:10px 12px;margin-bottom:10px}
.row.ok{border-left-color:#2e9d4f}.row.skip{border-left-color:#c0392b;opacity:.65}.row.cur{box-shadow:0 0 0 2px #3b82f6}
.meta{font-size:12px;color:#666;display:flex;gap:12px;align-items:center;margin-bottom:6px}
.draft{font-size:12px;color:#888;margin:4px 0}
.hint{font-size:12px;color:#6d28d9;background:#f5f3ff;border-radius:4px;padding:2px 6px;margin:3px 0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer}
.hint.open{white-space:pre-wrap}
.sug{font-size:14px;color:#1d4ed8;margin:4px 0}.sug b{font-weight:600}.sug button{padding:2px 8px;margin-left:6px;font-size:12px}
.prev{font-size:12px;color:#2e7d32;margin:2px 0}.sylg{font-size:13px;color:#0e7490;margin:3px 0}.gx{font-size:13px;color:#7c2d12;background:#fff7ed;border-radius:4px;padding:2px 6px;margin:3px 0}.q{font-size:12px;color:#b45309;margin-left:8px}
.cnt{font-size:12px;color:#666;margin-left:8px}.cnt.warn{color:#c2410c;font-weight:600}
textarea{width:100%;box-sizing:border-box;font:16px system-ui,Segoe UI,sans-serif;padding:6px;border:1px solid #ccc;border-radius:4px;resize:vertical;min-height:44px}
button{padding:5px 12px;border-radius:4px;border:1px solid #aaa;background:#fafafa;cursor:pointer;margin-right:6px}
button.okb{background:#2e9d4f;color:#fff;border-color:#2e9d4f} button.skb{background:#fff;color:#c0392b;border-color:#c0392b}
audio{height:32px;vertical-align:middle}
</style></head><body>
<header><b>Duyệt câu</b><span id="stat"></span>
<label>Lọc <select id="flt"><option value="todo">Chưa duyệt</option><option value="todotest">Chưa duyệt - nhóm test (làm trước)</option><option value="gx">Thử: có đoán mở rộng</option><option value="all">Tất cả</option><option value="ok">Đúng</option><option value="skip">Bỏ</option></select></label>
<label title="Chữ điền sẵn vào ô khi chưa duyệt">Điền sẵn <select id="prefill"><option value="sylg">Ghép âm (giọng anh Phong)</option><option value="draft">Nháp máy nghe</option><option value="none">Để trống</option></select></label>
<label>Tốc độ nghe <select id="rate"><option>1</option><option>0.85</option><option>0.7</option><option>0.6</option><option>0.5</option></select></label>
<span class="help"><b>F4</b> nghe (lại) · <b>Ctrl+Enter</b> lưu "Đúng" &amp; sang câu sau · <b>Ctrl+Shift+Enter</b> "Bỏ" · <b>F2</b> nghe liền đoạn trước + này + sau · <b>✂</b> dừng audio đúng chỗ hết hiểu rồi bấm để cắt · <b>⊕</b> gộp với đoạn sau thành câu dài.
Hiểu cả câu mà vướng 1-2 từ: gõ <b>?</b> (cách ra) thay mỗi từ không hiểu, vd "hôm nay ? nói về AI", rồi vẫn bấm Đúng.
<b>Tiếng Anh</b>: viết thẳng từ anh ấy muốn nói, đúng chính tả tiếng Anh, không phiên âm/ngoặc (token, context window, model, fine-tuning, deploy, prompt, pattern, human, demo, data, AI, LLM, OK). <b>Số</b>: viết bằng chữ như đọc (bốn mục, chín mươi phần trăm).
Chép đúng từng tiếng đã NÓI (kể cả ờ, à, từ địa phương); câu nói chồng / không phải người cần luyện / không nghe rõ → Bỏ.</span>
</header><main id="list"></main>
<script>
let rows=[],INFO={suggest:false},sugPauseUntil=0;
function hms(v){const t=Math.floor(parseFloat(v||0)),h=Math.floor(t/3600),m=Math.floor(t%3600/60),s=t%60;return `${h}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`}const pend=new Set();const $=s=>document.querySelector(s);
function esc(s){return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
async function load(){INFO=await (await fetch('api/info')).json();rows=await (await fetch('api/rows')).json();render()}
function hintsFor(r){const a=parseFloat(r.start||0),b=parseFloat(r.end||0);
 return (INFO.hints||[]).filter(h=>h.start<=b&&h.end>=a).map(h=>`<div class="hint" title="Bấm để xem hết">${h.kind==='notepad'?'📝 Anh gõ trên màn hình':'🖥 Slide / màn hình'}: ${esc(h.text)}</div>`).join('')}
function initVal(r){if(r.status==='ok'||r.status==='skip')return r.transcription;const p=$('#prefill').value;
 if(r.gx&&p!=='none')return r.gx;
 if(p==='sylg'&&r.sylg1)return r.sylg1;
 return p==='ai'&&INFO.suggest?(r.suggest||''):p==='draft'||p==='sylg'?(r.transcription||r.draft||''):''}
function sugHtml(r,msg){if(!INFO.suggest)return '';if(msg)return msg;
 return r.suggest?`AI đoán: <b>${esc(r.suggest)}</b><button class="useb" title="Alt+Enter">Dùng</button><button class="reb" title="Đoán lại với các câu vừa duyệt">Đoán lại</button>`
  :`<button class="reb">🤖 AI đoán</button>`}
async function ensureSug(el,force){if(!INFO.suggest||!el)return;if(!force&&Date.now()<sugPauseUntil)return;const r=rows[el.dataset.i];
 if((r.suggest&&!force)||pend.has(r.file_name))return;if(!force&&(r.status==='ok'||r.status==='skip'))return;
 pend.add(r.file_name);const box=el.querySelector('.sug');box.innerHTML='<i>AI đang đoán…</i>';let msg='';
 try{const res=await fetch('api/suggest',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file_name:r.file_name,force:!!force})});
  if(!res.ok){sugPauseUntil=Date.now()+5*60e3}
  else{const j=await res.json();r.suggest=j.text;const ta=el.querySelector('textarea');
   if(!ta.value.trim()&&$('#prefill').value==='ai'){ta.value=j.text;ta.dispatchEvent(new Event('input'))}}}
 catch(e){sugPauseUntil=Date.now()+5*60e3}
 finally{pend.delete(r.file_name);box.innerHTML=sugHtml(r,msg)}}
function useSug(el){const r=rows[el.dataset.i];if(!INFO.suggest||!r.suggest)return;const ta=el.querySelector('textarea');ta.value=r.suggest;ta.dispatchEvent(new Event('input'));ta.focus()}
function stat(){const n=rows.length,ok=rows.filter(r=>r.status==='ok').length,sk=rows.filter(r=>r.status==='skip').length;
 const sec=rows.filter(r=>r.status==='ok').reduce((a,r)=>a+parseFloat(r.duration||0),0);
 const okt=rows.filter(r=>r.status==='ok'&&r.split==='test').length;
 const okq=rows.filter(r=>r.status==='ok'&&hasQ(r.transcription)).length;
 $('#stat').textContent=`Đúng ${ok} (test ${okt}${okq?`, có từ ? ${okq}`:''}) · Bỏ ${sk} · Còn ${n-ok-sk} / ${n} câu · ${(sec/60).toFixed(1)} phút đã duyệt`}
function render(){const f=$('#flt').value;const L=$('#list');L.innerHTML='';
 rows.forEach((r,i)=>{if((f==='todo'||f==='todotest')&&(r.status==='ok'||r.status==='skip'))return;if(f==='todotest'&&r.split!=='test')return;if(f==='gx'&&(!r.gx||r.status==='ok'||r.status==='skip'))return;if(f==='ok'&&r.status!=='ok')return;if(f==='skip'&&r.status!=='skip')return;
  const el=document.createElement('div');el.className='row '+r.status;el.dataset.i=i;
  el.innerHTML=`<div class="meta"><b>#${i+1}</b><span>${r.file_name}</span><span>${r.duration}s</span><span title="${esc(r.source)} - giây ${r.start} đến ${r.end}">⏱ ${hms(r.start)} – ${hms(r.end)}</span><span>${r.split}</span><span title="ước theo đỉnh nguyên âm: rõ .. cả tiếng nhẹ (thì, á, cái). Đúng ~86% (lệch tối đa 1)">~${r.syl_lo}–${r.syl_hi} tiếng</span>
  <audio controls preload="none" src="${r.file_name}"></audio></div>
  ${i>0&&rows[i-1].status==='ok'?`<div class="prev">↑ Câu trước: ${esc(rows[i-1].transcription)}</div>`:''}
  ${r.draft?`<div class="draft">Nháp (${esc(r.draft_engine)}): ${esc(r.draft)}</div>`:''}
  ${r.sylg&&r.status!=='ok'&&r.status!=='skip'?`<div class="sylg" title="Ghép từng tiếng với các câu bạn đã chấm Đúng (cùng giọng anh Phong). Mỗi vị trí: tiếng giống nhất (2 tiếng kế). Độ tin THẤP - chỉ để gợi ý">🔤 Ghép âm: ${esc(r.sylg)}</div>`:''}
  ${r.gx&&r.status!=='ok'&&r.status!=='skip'?`<div class="gx">🧩 Đoán mở rộng: <b>${esc(r.gx)}</b>${r.gxn?` <i>(${esc(r.gxn)})</i>`:''}</div>`:''}
  ${hintsFor(r)}
  ${INFO.suggest?`<div class="sug">${sugHtml(r)}</div>`:''}
  <textarea rows="2">${esc(initVal(r))}</textarea>
  <div style="margin-top:6px"><button class="okb">Đúng ✓</button><button class="skb">Bỏ</button><button class="ctxb" title="F2: nghe liền đoạn trước + đoạn này + đoạn sau">▶ Nghe liền</button><button class="cutb" title="Dừng audio đúng chỗ hết hiểu rồi bấm: phần đầu lưu Đúng với chữ đang gõ, phần sau thành câu mới">✂ Cắt tại đây</button><button class="mrgb" title="Nối đoạn này với đoạn ngay sau (cả 2 chưa chấm) thành 1 câu dài liền mạch">⊕ Gộp đoạn sau</button><span class="cnt"></span><span class="msg"></span></div>`;
  const ta=el.querySelector('textarea'),au=el.querySelector('audio');
  const upd=()=>{const m=words(ta.value),c=el.querySelector('.cnt'),lo=r.syl_lo||0,hi=r.syl_hi||0;
   const q=(ta.value.match(QRE)||[]).length;c.textContent=m?`đã gõ ${m} / ước ~${lo}–${hi} tiếng${q?` (${q} từ ?)`:''}`:'';
   c.className='cnt'+(m&&hi&&(m<lo-1||m>hi+1)?' warn':'')};
  ta.addEventListener('input',upd);upd();
  ta.addEventListener('focus',()=>{if(!el.dataset.t0){el.dataset.t0=Date.now();el.dataset.pre=ta.value}document.querySelectorAll('.row.cur').forEach(x=>x.classList.remove('cur'));el.classList.add('cur');ensureSug(el,false);ensureSug(el.nextElementSibling,false)});
  el.querySelectorAll('.hint').forEach(h=>h.onclick=()=>h.classList.toggle('open'));
  if(INFO.suggest)el.querySelector('.sug').addEventListener('click',e=>{if(e.target.classList.contains('useb'))useSug(el);else if(e.target.classList.contains('reb'))ensureSug(el,true)});
  ta.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.ctrlKey){e.preventDefault();save(el,e.shiftKey?'skip':'ok')}
   else if(e.key==='Enter'&&e.altKey){e.preventDefault();useSug(el)}
   else if(e.key==='F4'){e.preventDefault();play(au)}
   else if(e.key==='F2'){e.preventDefault();playCtx(i)}});
  el.querySelector('.okb').onclick=()=>save(el,'ok');el.querySelector('.cutb').onclick=()=>cutAt(el,au);el.querySelector('.ctxb').onclick=()=>playCtx(i);el.querySelector('.mrgb').onclick=()=>mergeNext(el);el.querySelector('.skb').onclick=()=>save(el,'skip');
  L.appendChild(el)});stat()}
const QRE=/(?<=^|\s)\?(?=\s|$)/g;function hasQ(t){return /(?:^|\s)\?(?:\s|$)/.test(t||'')}
function words(t){return (t.match(/[\p{L}\p{N}]+|(?<=^|\s)\?(?=\s|$)/gu)||[]).length}
let ctxAu=null;function playCtx(i){document.querySelectorAll('audio').forEach(a=>a.pause());if(ctxAu){ctxAu.pause();ctxAu=null;return}
 const seq=[i-1,i,i+1].filter(k=>k>=0&&k<rows.length).map(k=>rows[k].file_name);let k=0;const a=new Audio();ctxAu=a;
 const nx=()=>{if(ctxAu!==a)return;if(k>=seq.length){ctxAu=null;return}a.src=seq[k++];a.playbackRate=parseFloat($('#rate').value);a.play().catch(()=>{})};a.onended=nx;nx()}
async function mergeNext(el){const r=rows[el.dataset.i];
 const res=await fetch('api/merge',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file_name:r.file_name})});
 if(!res.ok){const t=await res.text();el.querySelector('.msg').textContent=' Không gộp được: '+t;return}
 const j=await res.json();const y=window.scrollY;await load();window.scrollTo(0,y);
 const m=[...document.querySelectorAll('.row')].find(x=>rows[x.dataset.i].file_name===j.file_name);
 if(m){m.querySelector('textarea').focus();play(m.querySelector('audio'))}}
function play(au){document.querySelectorAll('audio').forEach(a=>{if(a!==au)a.pause()});au.playbackRate=parseFloat($('#rate').value);au.currentTime=0;au.play().catch(()=>{})}
async function cutAt(el,au){const r=rows[el.dataset.i];let at=au.currentTime;
 if(!(at>0.5&&at<parseFloat(r.duration)-0.5)){const v=prompt('Cắt ở giây thứ mấy? (dừng audio đúng chỗ rồi bấm lại cũng được)',(parseFloat(r.duration)/2).toFixed(1));if(!v)return;at=parseFloat(v.replace(',','.'))}
 const res=await fetch('api/cut',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file_name:r.file_name,at,transcription:el.querySelector('textarea').value})});
 if(!res.ok){el.querySelector('.msg').textContent=' Lỗi cắt: '+await res.text();return}
 const j=await res.json();const y=window.scrollY;await load();window.scrollTo(0,y);
 const nx=[...document.querySelectorAll('.row')].find(x=>rows[x.dataset.i].file_name===j.file_name.replace(/a\.wav$/,'b.wav'));if(nx)nx.querySelector('textarea').focus()}
async function save(el,status){const r=rows[el.dataset.i];const text=el.querySelector('textarea').value.trim();
 if(status==='ok'&&!text){el.querySelector('.msg').textContent=' Câu trống: không có lời thì bấm Bỏ';return}
 if(status==='ok'&&/[()]/.test(text)){el.querySelector('.msg').textContent=' Bỏ ngoặc: chỉ viết từ anh ấy muốn nói, vd "token" chứ không "tốc cần(token)"';return}
 const res=await fetch('api/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file_name:r.file_name,transcription:text,status,ms:el.dataset.t0?Date.now()-el.dataset.t0:0,
   mode:r.gx&&$('#prefill').value!=='none'?'gx':$('#prefill').value,prefill:el.dataset.pre||''})});
 if(!res.ok){const t=await res.text();el.querySelector('.msg').textContent=' Lỗi lưu: '+t;alert('CHƯA LƯU được đoạn '+r.file_name+':\n'+t+'\n\nBấm F5 để tải lại trang.');return}
 r.transcription=text;r.status=status;el.className='row '+status;stat();
 let nx=el.nextElementSibling;if(nx)nx.querySelector('textarea').focus()}
$('#prefill').value=localStorage.getItem('prefill4')||'sylg';
$('#prefill').onchange=()=>{localStorage.setItem('prefill4',$('#prefill').value);render()};
$('#rate').value=localStorage.getItem('rate')||'1';
$('#rate').onchange=()=>{localStorage.setItem('rate',$('#rate').value);document.querySelectorAll('audio').forEach(a=>a.playbackRate=parseFloat($('#rate').value));if(ctxAu)ctxAu.playbackRate=parseFloat($('#rate').value)};
document.addEventListener('play',e=>{if(e.target.tagName==='AUDIO')e.target.playbackRate=parseFloat($('#rate').value)},true);
$('#flt').onchange=render;load();
</script></body></html>"""


def cmd_review(a: argparse.Namespace) -> None:
    d = Path(a.dir).resolve()
    if not meta_path(d).exists():
        raise SystemExit(f"Chưa có {meta_path(d)} - chạy 'cut' trước")
    lock = threading.Lock()
    syl_cache: Dict[str, Tuple[int, int, int]] = {}

    def syl3(fn: str) -> Tuple[int, int, int]:
        """(ước 1 số, thấp, cao)"""
        if fn not in syl_cache:
            try:
                x = np.frombuffer(read_clip_pcm(d, fn), dtype=np.int16).astype(np.float32) / 32768.0
                syl_cache[fn] = (estimate_syllables(x), *syllable_range(x))
            except Exception:
                syl_cache[fn] = (0, 0, 0)
        return syl_cache[fn]

    def syl_of(fn: str) -> int:
        return syl3(fn)[0]

    def with_syl(rows: List[Dict[str, str]]) -> List[Dict]:
        gp = d / "results" / "syl_guess.json"  # kết quả lệnh sylguess (đọc lại mỗi lần -> chạy xong chỉ cần F5)
        try:
            g = json.loads(gp.read_text(encoding="utf-8")) if gp.exists() else {}
        except ValueError:
            g = {}
        xp = d / "results" / "guess_ext.json"  # "đoán mở rộng" để chấm thử (bộ lọc riêng)
        try:
            gx = json.loads(xp.read_text(encoding="utf-8")) if xp.exists() else {}
        except ValueError:
            gx = {}
        return [{**r, "syl": syl3(r["file_name"])[0], "syl_lo": syl3(r["file_name"])[1], "syl_hi": syl3(r["file_name"])[2], "sylg": sylguess_text(g.get(r["file_name"])),
                 "sylg1": sylguess_top1(g.get(r["file_name"])),
                 "gx": (gx.get(r["file_name"]) or {}).get("text", ""), "gxn": (gx.get(r["file_name"]) or {}).get("note", "")}
                for r in rows]

    sg: Optional[Suggester] = None
    if a.suggest:
        try:
            _init_autobot()
            sg = Suggester(d, a.suggest_model, audio=not a.suggest_no_audio)
            print(f"AI đoán câu: bật ({sg.models[0]}, ngữ cảnh: {sg.context_name or 'không có file context.*'}, "
                  f"{'gửi cả âm thanh' if sg.audio else 'chỉ gửi chữ'})")
        except Exception as e:
            print(f"AI đoán câu: tắt ({e})")
    sug_pause = [0.0]  # Gemini lỗi (hết lượt / quá tải) -> tạm không gọi 5 phút, trả lời ngay
    hints = read_hints(d)
    if hints:
        print(f"Gợi ý theo thời gian: {len(hints)} khoảng (hints.csv)")
    info = json.dumps({"suggest": sg is not None, "model": sg.models[0] if sg else "",
                       "context": sg.context_name if sg else "", "hints": hints}, ensure_ascii=False).encode("utf-8")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # noqa: D401 - im lặng
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?")[0].lstrip("/")
            if path in ("", "index.html"):
                self._send(200, REVIEW_HTML.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "api/info":
                self._send(200, info, "application/json; charset=utf-8")
            elif path == "api/rows":
                with lock, meta_lock(d):
                    body = json.dumps(with_syl(read_meta(d)), ensure_ascii=False).encode("utf-8")
                self._send(200, body, "application/json; charset=utf-8")
            elif CLIP_RE.match(path) and (d / path).is_file():
                self._send(200, (d / path).read_bytes(), "audio/wav")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:
            if self.path not in ("/api/save", "/api/cut", "/api/suggest", "/api/merge"):
                return self._send(404, b"not found", "text/plain")
            try:
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                if self.path == "/api/suggest":
                    if sg is None:
                        raise ValueError("AI đoán đang tắt (thiếu GEMINI_API_KEY hoặc chưa chạy với --suggest)")
                    fn = str(data["file_name"])
                    with lock, meta_lock(d):
                        rows = read_meta(d)
                        row = next(r for r in rows if r["file_name"] == fn)
                    if row["suggest"] and not data.get("force"):
                        return self._send(200, json.dumps({"text": row["suggest"]}, ensure_ascii=False).encode("utf-8"),
                                          "application/json; charset=utf-8")
                    if not data.get("force") and time.time() < sug_pause[0]:
                        raise ValueError("AI đoán tạm dừng (Gemini vừa lỗi)")
                    st0, en0 = float(row["start"] or 0), float(row["end"] or 0)
                    res = sg.suggest(rows, fn, syl_of(fn), local=hints_text(hints, st0, en0))  # Gemini, ngoài khóa
                    if res is None:
                        sug_pause[0] = time.time() + 300
                        raise ValueError("Gemini không trả lời (quá tải / hết lượt)")
                    with lock, meta_lock(d):
                        rows = read_meta(d)
                        next(r for r in rows if r["file_name"] == fn)["suggest"] = res[0]
                        write_meta(d, rows)
                    body = json.dumps({"text": res[0], "confidence": res[1], "model": res[2]}, ensure_ascii=False)
                    return self._send(200, body.encode("utf-8"), "application/json; charset=utf-8")
                if self.path == "/api/cut":
                    with lock, meta_lock(d):
                        rows = read_meta(d)
                        fn, dur = cut_clip(d, rows, str(data["file_name"]), float(data["at"]),
                                           str(data.get("transcription", "")))
                        write_meta(d, rows)
                    return self._send(200, json.dumps({"file_name": fn, "duration": dur}).encode(), "application/json")
                if self.path == "/api/merge":
                    with lock, meta_lock(d):
                        rows = read_meta(d)
                        m = merge_clips(d, rows, str(data["file_name"]))
                        write_meta(d, rows)
                    return self._send(200, json.dumps({"file_name": m["file_name"], "duration": m["duration"]}).encode(),
                                      "application/json")
                if data.get("status") not in ("ok", "skip"):
                    raise ValueError("status phải là ok/skip")
                with lock, meta_lock(d):
                    rows = read_meta(d)
                    row = next((r for r in rows if r["file_name"] == data["file_name"]), None)
                    if row is None:
                        row = unsplit_clip(d, rows, str(data["file_name"]))
                    if row is None:
                        raise ValueError("Đoạn này không còn (đã bị chia nhỏ / cắt và có mẩu đã chấm) - bấm F5 tải lại")
                    row["transcription"] = canon_text(str(data.get("transcription", "")))
                    row["status"] = data["status"]
                    write_meta(d, rows)
                    if data.get("ms"):  # nhật ký thời gian chấm -> so tốc độ có / không có đoán điền sẵn
                        lp = d / "results" / "review_log.csv"
                        new = not lp.exists()
                        with open(lp, "a", encoding="utf-8", newline="") as f:
                            w = csv.writer(f)
                            if new:
                                w.writerow(["time", "file_name", "status", "duration", "ms", "mode", "prefill", "final"])
                            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), row["file_name"], row["status"],
                                        row["duration"], int(data["ms"]), str(data.get("mode", "")),
                                        str(data.get("prefill", "")), row["transcription"]])
                self._send(200, b"ok", "text/plain")
            except Exception as e:
                self._send(400, str(e).encode("utf-8"), "text/plain; charset=utf-8")

    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)  # chỉ máy này truy cập được
    url = f"http://127.0.0.1:{a.port}/"
    print(f"Trang duyệt: {url}  (Ctrl+C để dừng; mọi thay đổi lưu thẳng vào {meta_path(d)})")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


# ----------------------------------------------------------------------------- eval
def normalize_words(s: str) -> List[str]:
    """NFC + chữ thường + bỏ dấu câu. Không đổi số <-> chữ ("80" khác "tám mươi") -> người duyệt nên chép như STT hay ghi"""
    s = unicodedata.normalize("NFC", s or "").lower()
    s = re.sub(r"[^\w\s]|_", " ", s)
    return s.split()


def edit_distance(a: Sequence, b: Sequence) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, y in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y))
        prev = cur
    return prev[-1]


def cmd_eval(a: argparse.Namespace) -> None:
    d = Path(a.dir)
    rows = [r for r in read_meta(d) if r["status"] == "ok" and r["transcription"].strip()]
    if a.split != "all":
        rows = [r for r in rows if r["split"] == a.split]
    if not rows:
        raise SystemExit("Chưa có câu nào status=ok (đã duyệt) trong phần được chọn - chạy 'review' trước")
    if len(rows) < 30:
        print(f"⚠ Chỉ có {len(rows)} câu -> sai số đo lớn, nên duyệt >= 100 câu")
    _init_autobot()

    res_dir = d / "results"
    res_dir.mkdir(exist_ok=True)
    cache_file = res_dir / "cache.json"
    cache: Dict[str, str] = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    hint_tag = ("|hint=" + hashlib.sha1(a.hint.encode("utf-8")).hexdigest()[:8]) if a.hint else ""
    pcms = {r["file_name"]: read_clip_pcm(d, r["file_name"]) for r in rows}
    summary = []

    for spec in [s for s in a.engines.split(",") if s.strip()]:
        try:
            eng = make_engine(spec, a.hint)
        except Exception as e:
            print(f"✗ Bỏ qua {spec}: {e}")
            continue
        for mode in [m.strip() for m in a.preprocess.split(",") if m.strip()]:
            if mode not in PREPROCESS_MODES:
                raise SystemExit(f"--preprocess chỉ nhận {PREPROCESS_MODES}")
            label = f"{eng.name} / {mode}"

            def one(r: Dict[str, str]) -> Tuple[Optional[str], float]:
                key = f"{eng.name}|{mode}{hint_tag}|{r['file_name']}"
                if not a.no_cache and key in cache:
                    return cache[key], 0.0
                t0 = time.monotonic()
                hyp = eng.transcribe(preprocess(pcms[r["file_name"]], mode))
                dt = time.monotonic() - t0
                if hyp is not None:
                    cache[key] = hyp
                return hyp, dt

            outs = run_parallel(rows, one, a.workers or eng.workers, label)
            cache_file.write_text(json.dumps(cache, ensure_ascii=False, indent=0), encoding="utf-8")

            w_err = w_tot = c_err = c_tot = empty = fail = 0
            times = [t for _, t in outs if t > 0]
            safe = re.sub(r"[^\w.\-]+", "_", f"{eng.name}__{mode}{hint_tag.replace('|', '_')}")
            with open(res_dir / f"{safe}.csv", "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["file_name", "wer", "reference", "hypothesis"])
                for r, (hyp, _) in zip(rows, outs):
                    if hyp is None:
                        fail += 1
                        w.writerow([r["file_name"], "", r["transcription"], "<LỖI GỌI>"])
                        continue
                    ref_w, hyp_w = normalize_words(r["transcription"]), normalize_words(hyp)
                    we = edit_distance(ref_w, hyp_w)
                    w_err, w_tot = w_err + we, w_tot + len(ref_w)
                    ref_c, hyp_c = "".join(ref_w), "".join(hyp_w)
                    c_err, c_tot = c_err + edit_distance(ref_c, hyp_c), c_tot + len(ref_c)
                    empty += not hyp_w
                    w.writerow([r["file_name"], f"{we / max(1, len(ref_w)):.3f}", r["transcription"], hyp])
            n_ok = len(rows) - fail
            summary.append({
                "engine": eng.name, "pre": mode, "n": n_ok, "fail": fail, "empty": empty,
                "wer": w_err / w_tot if w_tot else float("nan"), "cer": c_err / c_tot if c_tot else float("nan"),
                "sec": (sum(times) / len(times)) if times else float("nan"),
            })
            if n_ok == 0:
                print(f"  ✗ {label}: mọi câu đều lỗi gọi - xem log phía trên (thiếu khóa / thiếu quyền / quota)")

    if not summary:
        return
    summary.sort(key=lambda s: (math.isnan(s["wer"]), s["wer"]))
    lines = [f"Đo trên {len(rows)} câu đã duyệt (split={a.split}) · {d}", "",
             "| Bộ STT | Tiền xử lý | Câu chấm | WER | CER | Rỗng | Lỗi gọi | Giây/câu |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    def fmt(v: float, pct: bool = True) -> str:
        return "—" if math.isnan(v) else (f"{v * 100:.1f}%" if pct else f"{v:.2f}")

    for s in summary:
        lines.append(f"| {s['engine']} | {s['pre']} | {s['n']} | {fmt(s['wer'])} | {fmt(s['cer'])} | "
                     f"{s['empty']} | {s['fail']} | {fmt(s['sec'], False)} |")
    lines += ["", "WER = % từ sai (thay/thiếu/thừa) so với bản đã duyệt; thấp hơn là tốt hơn. "
                  "Rỗng = bộ STT không nghe ra chữ nào. Giây/câu chỉ tính câu gọi thật (không lấy từ cache).",
              f"Chi tiết từng câu: {res_dir}"]
    report = "\n".join(lines)
    (res_dir / "summary.md").write_text(report + "\n", encoding="utf-8")
    print("\n" + report)


# ----------------------------------------------------------------------------- CLI
def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("cut", help="cắt bản ghi thành từng câu")
    c.add_argument("input", help="file âm thanh, hoặc thư mục WAV (mỗi file 1 lượt nói)")
    c.add_argument("--out", required=True, help="thư mục bộ dữ liệu (nên nằm trong recordings/)")
    c.add_argument("--limit", type=int, default=0, help="chỉ lấy N câu rải đều cả bản ghi (0 = tất cả)")
    c.add_argument("--min-sec", type=float, default=1.0)
    c.add_argument("--max-sec", type=float, default=6.0, help="câu dài hơn bị chia ở chỗ nhỏ tiếng nhất")
    c.add_argument("--merge-gap", type=float, default=0.5, help="gộp các cụm từ cách nhau dưới N giây")
    c.add_argument("--main-speaker", action="store_true",
                   help="chỉ giữ câu của người nói chính (bản ghi họp nhiều người) - lọc bằng dấu giọng ECAPA")
    c.set_defaults(fn=cmd_cut)

    c = sub.add_parser("split", help="chia nhỏ các câu chưa duyệt dài hơn --max-sec")
    c.add_argument("dir")
    c.add_argument("--max-sec", type=float, default=6.0)
    c.add_argument("--min-sec", type=float, default=1.5, help="mẩu ngắn nhất sau khi chia")
    c.set_defaults(fn=cmd_split)

    c = sub.add_parser("draft", help="chép nháp bằng 1 bộ STT")
    c.add_argument("dir")
    c.add_argument("--engine", default="gemini")
    c.add_argument("--preprocess", default="raw", choices=PREPROCESS_MODES)
    c.add_argument("--hint", default="", help="ngữ cảnh / từ hay gặp gửi kèm (gemini, whisper)")
    c.add_argument("--redo", action="store_true", help="chép lại cả các câu đã có nháp (status=draft)")
    c.add_argument("--workers", type=int, default=0)
    c.set_defaults(fn=cmd_draft)

    c = sub.add_parser("review", help="trang web nghe & sửa chữ từng câu")
    c.add_argument("dir")
    c.add_argument("--port", type=int, default=8765)
    c.add_argument("--no-browser", action="store_true")
    c.add_argument("--suggest", action="store_true", help="bật 'AI đoán câu' (Gemini) trên trang duyệt - mặc định tắt")
    c.add_argument("--suggest-model", default="", help="model Gemini cho 'AI đoán câu' (mặc định gemini-3.5-flash)")
    c.add_argument("--suggest-no-audio", action="store_true", help="chỉ gửi chữ (bản nghe máy + ngữ cảnh), không gửi âm thanh")
    c.set_defaults(fn=cmd_review)

    c = sub.add_parser("import-hints", help="nhập gợi ý theo khoảng thời gian (chữ gõ trên màn hình, slide) từ CSV")
    c.add_argument("dir")
    c.add_argument("csv")
    c.set_defaults(fn=cmd_import_hints)

    c = sub.add_parser("sylguess", help="ghép âm từng từ theo giọng riêng (wav2vec2) cho N câu chưa chấm kế tiếp")
    c.add_argument("dir")
    c.add_argument("--limit", type=int, default=200)
    c.set_defaults(fn=cmd_sylguess)

    c = sub.add_parser("suggest-eval", help="đo 'AI đoán câu theo ngữ cảnh' trên các câu đã duyệt")
    c.add_argument("dir")
    c.add_argument("--model", default="")
    c.add_argument("--no-audio", action="store_true", help="chỉ gửi chữ, không gửi âm thanh")
    c.add_argument("--limit", type=int, default=0, help="chỉ N câu đã duyệt cuối cùng")
    c.set_defaults(fn=cmd_suggest_eval)

    c = sub.add_parser("eval", help="đo WER/CER các bộ STT")
    c.add_argument("dir")
    c.add_argument("--engines", default="google,gemini")
    c.add_argument("--preprocess", default="wide", help="danh sách, VD raw,wide,bandpass")
    c.add_argument("--split", default="all", choices=("all", "train", "test"))
    c.add_argument("--hint", default="", help="ngữ cảnh / từ hay gặp (gemini, whisper) - đo hiệu quả gợi ý ngữ cảnh")
    c.add_argument("--no-cache", action="store_true", help="gọi lại STT kể cả câu đã có kết quả")
    c.add_argument("--workers", type=int, default=0)
    c.set_defaults(fn=cmd_eval)

    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
