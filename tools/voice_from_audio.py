#!/usr/bin/env python
"""
Đăng ký giọng 1 người từ FILE GHI ÂM (cuộc họp, cuộc gọi...) vào voices.json - cùng model ECAPA, cùng định dạng server.

Server chỉ đăng ký được từ lượt nói qua thiết bị (dấu giọng giữ trong RAM). Công cụ này cho trường hợp đã có sẵn bản
ghi dài: cắt câu -> tính dấu giọng từng câu -> gom nhóm theo người nói -> chọn nhóm cần đăng ký -> lấy N mẫu đại diện
rải đều theo thời gian -> gộp vào voices.json (người đã có thì thêm mẫu, giữ tối đa MAX_SAMPLES mẫu mới nhất).

Chọn nhóm: mặc định nhóm ĐÔNG NHẤT (thường là người được ghi âm); file có nhiều người nói ngang nhau thì đưa
--ref <wav ngắn chắc chắn là người đó> để lấy nhóm giống mẫu đó nhất. Luôn nghe lại các câu xuất ra bằng --export.

Lưu ý kênh thu: dấu giọng từ file cuộc gọi (băng hẹp ~4kHz, codec, khử ồn) so với mic ESP32 cho điểm thấp hơn
cùng kênh. Sau khi nạp, nên cho người đó nói vài câu qua robot rồi thêm mẫu (Dashboard hoặc nói "nhớ giọng tôi").

  python tools/voice_from_audio.py "recordings/Data/ban_ghi.mp3" --name "Tên" --call "anh Tên" \
      --voices voices.json --export recordings/bench/mau_giong --dry-run
"""
import argparse
import json
import os
import secrets
import shutil
import sys
import time
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import numpy as np  # noqa: E402
from scipy.cluster.hierarchy import fcluster, linkage  # noqa: E402

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
sys.path.insert(0, str(ROOT))

import stt_bench as bench  # noqa: E402  (đọc âm thanh + cắt câu dùng chung)

CLUSTER_DISTANCE = 0.5  # gom 2 câu cùng người khi cosine trung bình >= 0.5 (ECAPA: cùng người cùng kênh ~0.7-0.9)


def embed_all(x: np.ndarray, segs):
    from autobot.audio import speaker
    sess = speaker.get_session()
    if sess is None:
        raise SystemExit("Không nạp được model ECAPA (xem log phía trên)")
    out = []
    for s, t in segs:
        seg = speaker._loudest_window(x[s:t], speaker.WINDOW_SECONDS).astype(np.float32)
        e = sess.run(None, {"wav": seg[None, :], "lens": np.ones(1, np.float32)})[0].reshape(-1)
        out.append(e / (np.linalg.norm(e) + 1e-9))
    return np.asarray(out, np.float32)


def unit(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v) + 1e-9)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("audio")
    p.add_argument("--name", required=True, help="tên (trùng tên đã có -> thêm mẫu cho người đó)")
    p.add_argument("--call", default="", help='cách AI gọi, VD "anh Nam" (bỏ trống: giữ cách cũ / dùng tên)')
    p.add_argument("--voices", required=True, help="voices.json cần gộp vào (chưa có thì tạo mới)")
    p.add_argument("--samples", type=int, default=10, help="số mẫu nạp (để dư chỗ cho mẫu thu qua thiết bị)")
    p.add_argument("--ref", default="", help="WAV ngắn chắc chắn là người cần đăng ký -> chọn nhóm giống nhất")
    p.add_argument("--export", default="", help="xuất các câu được chọn ra thư mục này để nghe kiểm tra")
    p.add_argument("--dry-run", action="store_true", help="chỉ phân tích, không ghi voices.json")
    a = p.parse_args()

    from autobot.audio.voice_db import MAX_SAMPLES, MAX_NAME_LENGTH, MIN_CONSISTENCY, MODEL_TAG

    x = bench.load_audio(Path(a.audio))
    segs = bench.segment(x, 1.5, 12.0, 0.5)
    print(f"{Path(a.audio).name}: {len(x) / bench.SR / 60:.1f} phút, {len(segs)} câu >= 1.5s")
    if len(segs) < 5:
        raise SystemExit("Quá ít câu để đăng ký")
    E = embed_all(x, segs)

    lab = fcluster(linkage(E, "average", metric="cosine"), CLUSTER_DISTANCE, "distance")
    ids, counts = np.unique(lab, return_counts=True)
    order = np.argsort(-counts)
    print("Nhóm người nói (số câu):", ", ".join(f"#{int(ids[i])}={int(counts[i])}" for i in order[:6]))
    if a.ref:
        rx = bench.load_audio(Path(a.ref))
        rv = embed_all(rx, [(0, len(rx))])[0]
        cents = {int(c): unit(E[lab == c].mean(0)) for c in ids if (lab == c).sum() >= 5}
        target = max(cents, key=lambda c: float(cents[c] @ rv))
        print(f"Chọn nhóm #{target} theo mẫu tham chiếu (điểm {float(cents[target] @ rv):.2f})")
    else:
        target = int(ids[order[0]])
        share = counts[order[0]] / len(E)
        print(f"Chọn nhóm đông nhất #{target}: {share * 100:.0f}% số câu")
        if share < 0.5:
            print("⚠ Nhóm đông nhất chưa tới 50% -> nên dùng --ref để chắc chọn đúng người")

    idx = np.where(lab == target)[0]
    cen = unit(E[idx].mean(0))
    sim = E[idx] @ cen
    print(f"Độ đồng nhất nhóm (cosine với tâm): p10 {np.percentile(sim, 10):.2f} · trung vị {np.median(sim):.2f}")
    # Ứng viên: nửa giống tâm nhất (bỏ câu lẫn tiếng người khác); chia theo thời gian thành N khúc, mỗi khúc lấy câu tốt nhất
    good = idx[sim >= np.median(sim)]
    good = good[np.argsort([segs[i][0] for i in good])]
    n = max(1, min(a.samples, MAX_SAMPLES, len(good)))
    picks = [int(chunk[np.argmax(E[chunk] @ cen)]) for chunk in np.array_split(good, n) if len(chunk)]
    for i in picks:
        others = [E[j] for j in picks if j != i]
        c = float(unit(np.mean(others, 0)) @ E[i]) if others else 1.0
        if c < MIN_CONSISTENCY:
            raise SystemExit(f"Mẫu {i} lạc giọng ({c:.2f}) - dừng, kiểm tra lại file")
    print(f"Chọn {len(picks)} mẫu: " + ", ".join(f"{segs[i][0] / bench.SR / 60:.0f}m{segs[i][0] / bench.SR % 60:02.0f}s"
                                                 for i in picks))

    if a.export:
        out = Path(a.export)
        out.mkdir(parents=True, exist_ok=True)
        for k, i in enumerate(picks, 1):
            s, t = segs[i]
            bench.write_wav(out / f"mau_{k:02d}_{s / bench.SR / 60:.0f}m{s / bench.SR % 60:02.0f}s.wav", bench.to_pcm16(x[s:t]))
        print(f"Đã xuất câu mẫu để nghe: {out}")

    vpath = Path(a.voices)
    data = json.loads(vpath.read_text(encoding="utf-8")) if vpath.exists() else {"version": 1, "model": MODEL_TAG, "people": []}
    if data.get("model") not in (None, MODEL_TAG):
        raise SystemExit(f"{vpath} dùng model khác ({data.get('model')})")
    people = data.setdefault("people", [])
    name = " ".join(a.name.split())
    if not name or len(name) > MAX_NAME_LENGTH:
        raise SystemExit("Tên rỗng hoặc quá dài")
    for q in people:  # cảnh báo giống người đã đăng ký khác
        s = np.asarray(q.get("samples") or [], np.float32)
        if len(s):
            score = float(unit(s.mean(0)) @ cen)
            same = q["name"].casefold() == name.casefold()
            print(f"  so với {'(chính người này) ' if same else ''}{q['name']}: {score:.2f}"
                  + ("  ⚠ khá giống - kiểm tra có phải cùng người" if score >= 0.5 and not same else ""))

    if a.dry_run:
        print("--dry-run: không ghi gì")
        return
    person = next((q for q in people if q["name"].casefold() == name.casefold()), None)
    if person is None:
        person = {"id": secrets.token_hex(6), "name": name, "call": "", "samples": [], "created": int(time.time())}
        people.append(person)
    person["call"] = " ".join((a.call or person.get("call") or name).split())
    new = [[round(float(v), 6) for v in E[i]] for i in picks]
    person["samples"] = (person.get("samples", []) + new)[-MAX_SAMPLES:]
    data["model"] = MODEL_TAG
    if vpath.exists():
        shutil.copyfile(vpath, vpath.with_name(vpath.name + f".bak-{time.strftime('%Y%m%d-%H%M%S')}"))
    tmp = vpath.with_name(vpath.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, vpath)
    print(f"Đã ghi {vpath}: {person['name']} (gọi \"{person['call']}\") - {len(person['samples'])} mẫu")


if __name__ == "__main__":
    main()
