"""
Client camera cho AutoBot: chạy trên PC / Raspberry Pi cắm webcam USB (VD module OV9732 720p UVC) đặt cạnh robot.

- Đọc camera, tìm khuôn mặt NGAY TRÊN MÁY NÀY bằng YuNet (nhẹ, ~230KB), chỉ gửi ảnh mặt LỚN NHẤT đã cắt (~224x224 JPEG,
  vài KB) lên server qua WebSocket /ws/camera, 1-2 ảnh/giây. Không thấy ai -> chỉ gửi "NOFACE", không gửi video.
- Server trích đặc trưng (SFace), so với khuôn mặt đã đăng ký trên Dashboard rồi trả tên -> AI xưng hô theo người đó.

Cài:   pip install opencv-python websockets numpy
Chạy:  python face_client.py --server ws://<IP server>:8000 --dev esp32-AA:BB:CC:DD:EE:FF --show
       --dev: mã thiết bị (ESP32) hiện ở Dashboard > Thiết bị đang kết nối. Bỏ trống = camera dùng chung cho mọi thiết bị.
       --token hoặc biến môi trường AUTOBOT_DEVICE_TOKEN: mã kết nối thiết bị (nếu server đã đặt).
       --source: số thứ tự camera (0, 1...) hoặc đường dẫn video / ảnh để thử không cần camera.
       Qua ngrok / HTTPS: --server wss://<domain>
Phím trong cửa sổ --show: q / Esc để thoát.
"""
import argparse
import hashlib
import json
import os
import platform
import socket
import sys
import time
import urllib.request
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import urlencode

import cv2
import numpy as np
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

YUNET_URL = ("https://huggingface.co/opencv/face_detection_yunet/resolve/"
             "3cc26e7f1014a5ee5d74a42acee58bafc9d0a310/face_detection_yunet_2023mar.onnx")
YUNET_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
MODEL_DIR = Path(__file__).resolve().parent / ".face_models"

DETECT_WIDTH = 640        # tìm mặt trên ảnh thu nhỏ cho nhanh, cắt mặt từ ảnh gốc cho nét
DETECT_SCORE = 0.8
MIN_FACE_PX = 48          # mặt nhỏ hơn (người đứng quá xa) thì bỏ qua
CROP_SCALE = 1.6          # khung cắt rộng gấp 1.6 lần khung mặt (server cần thấy đủ mắt mũi miệng để căn thẳng)
CROP_SIZE = 224
NOFACE_EVERY = 1.0        # giây


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def ensure_yunet() -> str:
    path = MODEL_DIR / "face_detection_yunet_2023mar.onnx"
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == YUNET_SHA256:
        return str(path)
    MODEL_DIR.mkdir(exist_ok=True)
    log("Tải model tìm khuôn mặt YuNet (~230KB)...")
    data = urllib.request.urlopen(YUNET_URL, timeout=60).read()
    if hashlib.sha256(data).hexdigest() != YUNET_SHA256:
        sys.exit("Model tải về sai SHA-256, dừng lại.")
    path.write_bytes(data)
    return str(path)


class Source:
    """Camera (số thứ tự), file video, hoặc 1 ảnh tĩnh (lặp lại) để thử"""

    def __init__(self, src: str, width: int, height: int):
        self.still: Optional[np.ndarray] = None
        if src.isdigit():
            idx = int(src)
            backend = cv2.CAP_DSHOW if platform.system() == "Windows" else cv2.CAP_ANY  # DSHOW mở webcam nhanh hơn trên Windows
            self.cap = cv2.VideoCapture(idx, backend)
            # OV9732 UVC: xin MJPEG 1280x720 (YUY2 ở 720p thường chỉ được ~10 fps qua USB 2.0)
            self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            if not self.cap.isOpened():
                sys.exit(f"Không mở được camera số {idx}. Thử --source 1, 2... hoặc kiểm tra cáp USB.")
            w, h = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            log(f"Đã mở camera số {idx}: {w}x{h}")
        else:
            img = cv2.imread(src) if Path(src).suffix.lower() in (".jpg", ".jpeg", ".png", ".bmp", ".webp") else None
            if img is not None:
                self.still, self.cap = img, None
                log(f"Dùng ảnh tĩnh {src} ({img.shape[1]}x{img.shape[0]}) để thử")
            else:
                self.cap = cv2.VideoCapture(src)
                if not self.cap.isOpened():
                    sys.exit(f"Không mở được {src}")
                log(f"Dùng video {src} để thử")

    def read(self) -> Optional[np.ndarray]:
        if self.still is not None:
            return self.still.copy()
        ok, frame = self.cap.read()
        if not ok and self.cap.get(cv2.CAP_PROP_FRAME_COUNT) > 0:  # video hết -> tua lại
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self.cap.read()
        return frame if ok else None


def largest_face(detector, frame: np.ndarray) -> Optional[Tuple[int, int, int, int, float]]:
    """Khuôn mặt lớn nhất (x, y, w, h, độ tin cậy) theo tọa độ ảnh GỐC"""
    h, w = frame.shape[:2]
    k = min(1.0, DETECT_WIDTH / w)
    small = cv2.resize(frame, (int(w * k), int(h * k))) if k < 1 else frame
    detector.setInputSize((small.shape[1], small.shape[0]))
    _, faces = detector.detect(small)
    if faces is None or len(faces) == 0:
        return None
    f = max(faces, key=lambda r: r[2] * r[3])
    x, y, fw, fh = (float(v) / k for v in f[:4])
    if min(fw, fh) < MIN_FACE_PX:
        return None
    return int(x), int(y), int(fw), int(fh), float(f[14])


def crop_face(frame: np.ndarray, box: Tuple[int, int, int, int, float]) -> bytes:
    x, y, w, h, _ = box
    side = int(max(w, h) * CROP_SCALE)
    cx, cy = x + w // 2, y + h // 2
    x0, y0 = max(0, cx - side // 2), max(0, cy - side // 2)
    x1, y1 = min(frame.shape[1], x0 + side), min(frame.shape[0], y0 + side)
    crop = frame[y0:y1, x0:x1]
    if max(crop.shape[:2]) > CROP_SIZE:
        k = CROP_SIZE / max(crop.shape[:2])
        crop = cv2.resize(crop, (int(crop.shape[1] * k), int(crop.shape[0] * k)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return buf.tobytes() if ok else b""


def build_url(args) -> str:
    base = args.server.rstrip("/")
    if base.startswith("http"):
        base = "ws" + base[4:]
    params = {"name": args.name}
    if args.dev:
        params["dev"] = args.dev
    if args.token:
        params["token"] = args.token
    return f"{base}/ws/camera?{urlencode(params)}"


def draw(frame: np.ndarray, box, label: str, known: bool) -> None:
    if box is None:
        return
    x, y, w, h, _ = box
    color = (80, 220, 80) if known else (40, 190, 250)
    cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
    if label:
        cv2.putText(frame, label, (x, max(20, y - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)  # chữ không dấu: OpenCV không vẽ được tiếng Việt


def strip_accents(s: str) -> str:
    import unicodedata
    s = s.replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def run_session(args, url: str, detector, source: Source) -> bool:
    """1 phiên kết nối. Trả về False nếu người dùng bấm thoát"""
    with connect(url, open_timeout=10, max_size=2 ** 20) as ws:
        log(f"Đã kết nối {args.server} (camera \"{args.name}\"" + (f", gắn với {args.dev})" if args.dev else ", dùng chung)"))
        interval = 1.0 / max(0.2, args.fps)
        last_send = last_noface = 0.0
        label, known, last_status = "", False, ""
        while True:
            frame = source.read()
            if frame is None:
                time.sleep(0.05)
                continue
            box = largest_face(detector, frame) if frame is not None else None
            now = time.monotonic()
            if box is None:
                label = ""
                if now - last_noface >= NOFACE_EVERY:
                    ws.send("NOFACE")
                    last_noface = now
            elif now - last_send >= interval:
                last_send = now
                jpeg = crop_face(frame, box)
                if jpeg:
                    ws.send(jpeg)
                    reply = json.loads(ws.recv(timeout=15))  # chờ trả lời rồi mới gửi tiếp -> tự giãn nhịp khi server chậm
                    if "status" in reply:
                        if reply["status"] != last_status:
                            log(f"Server: {reply.get('message', reply['status'])}")
                        last_status = reply["status"]
                        label, known = "", False
                    else:
                        last_status = ""
                        known = bool(reply.get("known"))
                        new_label = (f"{reply['name']} {reply['score']:.2f}" if known
                                     else (f"? {reply.get('score', 0):.2f}" if reply.get("face") else ""))
                        if bool(new_label) and new_label.split(" ")[0] != label.split(" ")[0]:
                            log(f"Thấy: {reply['name'] if known else 'người lạ'} (điểm {reply.get('score', 0):.2f}, server {reply.get('ms', 0)} ms)")
                        label = new_label
            if args.show:
                view = frame.copy()
                draw(view, box, strip_accents(label), known)
                cv2.imshow("AutoBot camera (q: thoat)", view)
                if cv2.waitKey(1) & 0xFF in (ord("q"), 27):
                    return False
            elif source.still is not None:
                time.sleep(interval)  # ảnh tĩnh: không cần quay vòng hết tốc độ


def main() -> None:
    p = argparse.ArgumentParser(description="Client camera nhận diện khuôn mặt cho AutoBot")
    p.add_argument("--server", default=os.environ.get("AUTOBOT_SERVER", "ws://localhost:8000"),
                   help="địa chỉ server, VD ws://192.168.1.10:8000 hoặc wss://<domain> (mặc định: biến AUTOBOT_SERVER)")
    p.add_argument("--dev", default=os.environ.get("AUTOBOT_DEVICE", ""), help="mã thiết bị ESP32 trên Dashboard; trống = dùng chung")
    p.add_argument("--token", default=os.environ.get("AUTOBOT_DEVICE_TOKEN", ""), help="mã kết nối thiết bị")
    p.add_argument("--name", default=socket.gethostname(), help="tên camera hiện trên Dashboard")
    p.add_argument("--source", default="0", help="số thứ tự camera, hoặc đường dẫn video / ảnh để thử")
    p.add_argument("--width", type=int, default=1280)
    p.add_argument("--height", type=int, default=720)
    p.add_argument("--fps", type=float, default=2.0, help="số ảnh mặt gửi lên mỗi giây (mặc định 2)")
    p.add_argument("--show", action="store_true", help="mở cửa sổ xem camera + khung mặt")
    args = p.parse_args()

    detector = cv2.FaceDetectorYN.create(ensure_yunet(), "", (320, 320), DETECT_SCORE, 0.3, 50)
    source = Source(args.source, args.width, args.height)
    url = build_url(args)
    delay = 2.0
    try:
        while True:
            started = time.monotonic()
            try:
                if not run_session(args, url, detector, source):
                    break
            except InvalidStatus as e:
                code = e.response.status_code
                log(f"Server từ chối kết nối (HTTP {code})" + (": sai hoặc thiếu mã kết nối thiết bị (--token)" if code == 403 else ""))
            except (ConnectionClosed, OSError, TimeoutError) as e:
                log(f"Mất kết nối server: {type(e).__name__} {e}".rstrip())
            if time.monotonic() - started > 60:  # phiên trước chạy ổn một lúc -> thử lại nhanh
                delay = 2.0
            log(f"Thử kết nối lại sau {delay:.0f}s...")
            time.sleep(delay)
            delay = min(delay * 2, 30.0)
    except KeyboardInterrupt:
        pass
    finally:
        if source.cap is not None:
            source.cap.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
