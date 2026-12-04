<div align="center">

# AutoBot

**Trợ lý giọng nói AI đàm thoại hai chiều bằng tiếng Việt, chạy trên ESP32-S3 hoặc máy tính.**
Nói rảnh tay, AI trả lời đến đâu đọc đến đó — chọn được nhà cung cấp AI và bộ tổng hợp giọng ngay trên Dashboard.

![Python](https://img.shields.io/badge/python-%E2%89%A53.10-3776AB)
![FastAPI](https://img.shields.io/badge/FastAPI-WebSocket-009688)
![ESP32-S3](https://img.shields.io/badge/ESP32--S3-I2S%20mic%20%2B%20loa-E7352C)
[![Giấy phép](https://img.shields.io/badge/gi%E1%BA%A5y%20ph%C3%A9p-MIT-green)](LICENSE)

[Bắt đầu nhanh](#bắt-đầu-nhanh) · [Thiết bị](#kết-nối-thiết-bị) · [Cấu hình](#cấu-hình) · [Bảo mật](#bảo-mật-dashboard) · [API](#api) · [Triển khai](#triển-khai) · [Xử lý sự cố](#xử-lý-sự-cố)

</div>

---

## Tổng quan

Thiết bị (ESP32-S3 có mic + loa I2S, hoặc client trên PC) stream âm thanh lên server FastAPI qua WebSocket. Server tự phát hiện lúc bạn nói xong, nhận dạng giọng nói, hỏi AI, rồi tổng hợp giọng đọc và gửi ngược về thiết bị **theo từng mệnh đề** — không chờ AI trả lời xong cả câu.

```mermaid
flowchart LR
    D["🎙️ Thiết bị<br/>ESP32-S3 · PC client"] -- "PCM 16 kHz · /ws/audio" --> VAD["VAD<br/>tự ngắt câu"]
    VAD --> STT["STT<br/>Google Speech"]
    STT --> AI["AI<br/>DxAI · Gemini · Nội bộ"]
    AI -- "từng mệnh đề" --> TTS["TTS<br/>VieNeu · Edge · ElevenLabs"]
    TTS -- "PCM theo nhịp phát" --> D
    DB["🖥️ Dashboard<br/>cài đặt · log · khóa API"] -.-> AI
    DB -.-> TTS
```

## Tính năng

| | |
|---|---|
| 🗣️ **Rảnh tay** | Tự phát hiện bắt đầu / kết thúc câu nói (VAD), ngưỡng tự thích nghi theo tiếng ồn phòng |
| ⚡ **Độ trễ thấp** | Cắt câu trả lời thành mệnh đề, tổng hợp và phát song song; VieNeu / ElevenLabs phát dần trong lúc tổng hợp |
| 🤖 **Nhiều nhà cung cấp AI** | **DxAI** (nền tảng AI agent của New Ocean IS), **Google Gemini**, hoặc bộ trả lời **Nội bộ** không cần Internet — đổi trên Dashboard |
| 🔊 **Ba bộ tổng hợp giọng** | **VieNeu** (chạy trên máy), **Edge-TTS** (Microsoft, miễn phí), **ElevenLabs** (cloud, giọng trong tài khoản / Voice Library) |
| 🧠 **Nhớ ngữ cảnh** | Giữ hội thoại theo từng thiết bị, kể cả khi thiết bị mất kết nối rồi vào lại |
| 🖥️ **Dashboard** | Xem hội thoại & log realtime, chỉnh mọi cài đặt (áp dụng ngay), nhập khóa API, phát thử giọng |
| 🔐 **Bảo vệ** | Đăng nhập bằng mật khẩu; khóa API lưu riêng, không bao giờ hiện lại trên trang |
| ☸️ **Sẵn sàng triển khai** | Dockerfile + manifest k3s, dữ liệu gom vào một volume |

## Bắt đầu nhanh

**Yêu cầu:** Python 3.10+ (đã chạy trên 3.14) · Internet (nhận dạng giọng nói, AI và TTS cloud gọi ra ngoài).

```powershell
git clone https://github.com/phongptn93/AutoBot.git
cd AutoBot

python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python server.py
```

1. Mở <http://localhost:8000/> → **tạo mật khẩu** Dashboard ở lần đầu.
2. Ở nhóm **🤖 Trí tuệ nhân tạo**, chọn nhà cung cấp và dán **khóa API** (hoặc để **Nội bộ** để chạy thử không cần khóa).
3. Ở nhóm **🔊 Loa & giọng đọc**, chọn bộ tổng hợp giọng.
4. Ở nhóm **📟 Kết nối thiết bị**, bấm 🎲 để tạo **mã kết nối thiết bị** rồi Lưu (bắt buộc nếu server mở ra Internet).
5. Kết nối một thiết bị — cách nhanh nhất là [client trên PC](#client-trên-pc).

> [!TIP]
> Lần đầu dùng **VieNeu**, thư viện tải model nên khởi động mất 15–25 giây. Muốn khởi động nhanh, chọn **Edge-TTS**.

Đổi cổng hoặc chạy thêm một instance: `$env:PORT=4500; python server.py` (hoặc `uvicorn server:app --host 0.0.0.0 --port 8000`).

## Kết nối thiết bị

### Client trên PC

Dùng mic và loa của máy tính, không cần phần cứng:

```powershell
python live_pc_client.py
```

Client mở `ws://localhost:8000/ws/audio?format=pcm&vad=auto`, thu mic, gửi lên server và phát lại giọng trả lời. Server đã đặt mã kết nối thiết bị thì chạy kèm `$env:AUTOBOT_DEVICE_TOKEN="<mã>"`.

### ESP32-S3

**Phần cứng:** ESP32-S3 N16R8 (có PSRAM) · mic INMP441 · ampli loa MAX98357A · OLED I2C (tùy chọn).

1. Mở [esp32_full_duplex/esp32_full_duplex.ino](esp32_full_duplex/esp32_full_duplex.ino) bằng Arduino IDE; cài thư viện `WebSocketsClient` (arduinoWebSockets) và `U8g2`.
2. Tạo `esp32_full_duplex/secrets.h` (đã `.gitignore`) chứa thông tin WiFi và địa chỉ server:

   ```cpp
   #define WIFI_SSID     "ten_wifi"
   #define WIFI_PASSWORD "mat_khau"
   #define REMOTE_HOST   "192.168.1.100"            // cho SERVER_REMOTE
   #define K3S_HOST      "autobot.<IP_node>.nip.io" // cho SERVER_K3S
   #define DEVICE_TOKEN  "<mã kết nối thiết bị>"     // trùng với mã đặt trên Dashboard
   ```

   Rồi chọn `SERVER_MODE` ở đầu file `.ino`:

   | `SERVER_MODE` | Kết nối | Giao thức |
   |---|---|---|
   | `SERVER_LAN` | IP LAN khai trong `.ino` | `ws`, cổng 8000 |
   | `SERVER_REMOTE` | Máy khác, IP `REMOTE_HOST` | `ws`, cổng 8000 |
   | `SERVER_NGROK` | Domain ngrok qua Internet | `wss`, cổng 443 |
   | `SERVER_K3S` | Pod trên k3s qua Traefik, host `K3S_HOST` | `ws`, cổng 80 |

3. Chọn board ESP32-S3, bật **Tools → PSRAM → OPI PSRAM**, rồi nạp.

| Thành phần | Chân |
|---|---|
| Mic INMP441 (WS / SCK / SD) | GPIO 4 / 5 / 6 |
| Loa MAX98357A (DIN / BCLK / LRC) | GPIO 7 / 15 / 16 |
| OLED (SDA / SCL) | GPIO 41 / 42 |
| Nút nhấn để nói | GPIO 0 (nút BOOT) |

ESP32 chạy half-duplex: khóa mic khi đang phát tiếng để tránh vọng âm. Server gửi âm thanh theo nhịp phát, dựa vào dung lượng bộ đệm loa thiết bị báo qua tham số `buf`.

### Qua Internet bằng ngrok

Khi thiết bị không cùng mạng LAN với server — xem [NGROK_SUBSITE_GUIDE.md](NGROK_SUBSITE_GUIDE.md):

```powershell
ngrok start --all --config "$env:LOCALAPPDATA\ngrok\ngrok.yml" --config ngrok.yml
```

## Cấu hình

Hầu hết cài đặt chỉnh **trên Dashboard** và có hiệu lực ngay, không cần khởi động lại. Mỗi nhóm chỉ hiện cài đặt của lựa chọn đang dùng.

### Nhà cung cấp AI

| Nhà cung cấp | Cần | Cấu hình trên Dashboard |
|---|---|---|
| **DxAI** | Khóa API scope `ai.run` (DxAI › Quản trị › Khóa API) và **địa chỉ máy chủ DxAI** | Địa chỉ máy chủ, tenant, mã agent. Tính cách và công cụ cấu hình trên chính agent DxAI |
| **Google Gemini** | Khóa từ [Google AI Studio](https://aistudio.google.com/) | Model, mức suy nghĩ, lời nhắc hệ thống |
| **Nội bộ** | — | Trả lời đơn giản theo luật, dùng khi chạy thử hoặc mất kết nối |

Nhà cung cấp đã chọn mà thiếu khóa hoặc gọi lỗi, AutoBot tự trả lời bằng bộ Nội bộ và báo trên dòng **Chế độ AI**.

### Bộ tổng hợp giọng

| Bộ | Đặc điểm | Ghi chú |
|---|---|---|
| **VieNeu** | Chạy trên máy, 48 kHz, nhiều giọng tiếng Việt, phát dần | Tốn CPU; chọn `int8` để nhanh hơn ~1.7× |
| **Edge-TTS** | Microsoft, miễn phí, cần Internet | Giọng Hoài My / Nam Minh; cũng là dự phòng khi bộ khác lỗi |
| **ElevenLabs** | Cloud, trả phí theo ký tự, phát dần | Danh sách giọng lấy từ tài khoản + Voice Library tiếng Việt (nút ↻). Khóa cần quyền *Text to Speech* (+ *Voices: Read* để tải danh sách giọng). Giọng Voice Library cần gói trả phí |

Độ trễ đo trên câu 5 giây với ElevenLabs khi bật phát dần: `eleven_flash_v2_5` cất tiếng sau ~0.9 s, `eleven_v4` sau ~1.5 s.

### Biến môi trường (`.env`)

`.env` là tùy chọn — giá trị mặc định khi chưa chỉnh trên Dashboard, và nơi đặt khóa khi triển khai tự động. Xem đầy đủ trong [.env.example](.env.example).

| Biến | Ý nghĩa |
|---|---|
| `AI_PROVIDER` | `dxai` · `gemini` · `local`. Bỏ trống: có khóa DxAI → DxAI, có khóa Gemini → Gemini, không → Nội bộ |
| `DXAI_API_KEY`, `DXAI_BASE_URL`, `DXAI_TENANT`, `DXAI_AGENT_CODE` | Kết nối DxAI |
| `GEMINI_API_KEY` | Khóa Gemini |
| `TTS_ENGINE` | `vieneu` · `edge_tts` · `elevenlabs` |
| `TTS_OUTPUT` | `on` / `off` — phát giọng đọc ra loa |
| `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID`, `ELEVENLABS_MODEL` | Kết nối ElevenLabs |
| `ELEVENLABS_VOICES` | Danh sách giọng thêm vào ô chọn: `id:Tên,id:Tên` |
| `DEVICE_TOKEN` | Mã kết nối thiết bị cho `/ws/audio` (trống = không kiểm tra) |
| `AUTOBOT_DATA_DIR` | Thư mục dữ liệu (mặc định: thư mục dự án; container: `/data`) |
| `LOG_MAX_MB` | Dung lượng `voice_session.log` trước khi xoay vòng, mặc định `10` (giữ 3 bản cũ) |
| `PORT` | Cổng server, mặc định `8000` |

### Dữ liệu chạy

Tất cả nằm trong `AUTOBOT_DATA_DIR`:

| File | Nội dung | Commit? |
|---|---|---|
| `settings.json` | Cài đặt chỉnh trên Dashboard. Lần chạy đầu tạo từ [settings.example.json](settings.example.json) | ❌ (bản mẫu thì có) |
| `secrets.json` | Khóa API và mã kết nối thiết bị nhập trên Dashboard (ưu tiên hơn `.env`) | ❌ |
| `auth.json` | Hash mật khẩu Dashboard | ❌ |
| `voice_session.log` (+ `.1` … `.3`) | Log hội thoại, tự xoay vòng theo `LOG_MAX_MB` | ❌ |
| `recordings/` | Âm thanh từng lượt khi bật chẩn đoán; tự xóa theo số ngày và dung lượng tối đa đặt trên Dashboard | ❌ |

## Bảo mật Dashboard

- **Mật khẩu:** lần đầu mở trang sẽ yêu cầu tạo mật khẩu (≥ 8 ký tự). Lưu dạng hash PBKDF2-SHA256 có salt; phiên là cookie `HttpOnly` có chữ ký, hạn 30 ngày. Sai 5 lần liên tiếp thì IP đó bị khóa 60 giây.
- **Đổi mật khẩu:** nút 🔐 trên Dashboard; mọi phiên ở thiết bị khác bị đăng xuất.
- **Quên mật khẩu:** xóa `auth.json` trong thư mục dữ liệu rồi tải lại trang.
- **Khóa API:** chỉ ghi, không đọc lại — Dashboard hiện bản che (`sk_49…c40a`) và nguồn (Dashboard / `.env`).
- **Phạm vi bảo vệ:** trang `/` và mọi `/api/*` cần đăng nhập. `/healthz` và `/static/*` mở.
- **Kết nối thiết bị:** `/ws/audio` không dùng mật khẩu mà dùng **mã kết nối thiết bị** (Dashboard › 📟 Kết nối thiết bị, nút 🎲 tạo mã). Thiết bị gửi `?token=<mã>` hoặc header `X-Device-Token`; sai mã bị từ chối (đóng mã 1008). Chưa đặt mã thì mọi thiết bị đều vào được — **luôn đặt mã khi server ra Internet**, nếu không người lạ có thể dùng bot và tiêu quota AI / TTS trả phí.

> [!IMPORTANT]
> Ai mở Dashboard **đầu tiên** sẽ là người tạo mật khẩu. Khi triển khai ra mạng công khai, hãy vào tạo mật khẩu ngay sau khi server chạy.

## API

| Route | Đăng nhập | Mô tả |
|---|---|---|
| `GET /` · `GET /login` | ✅ · — | Dashboard · trang đăng nhập |
| `GET /api/state` | ✅ | Trạng thái realtime: nhà cung cấp AI, hội thoại, sự kiện, thiết bị |
| `GET` / `POST /api/settings` | ✅ | Đọc / cập nhật cài đặt |
| `POST /api/secrets` | ✅ | Ghi khóa API `{TÊN: giá trị}` (rỗng = xóa) |
| `POST /api/action/{name}` | ✅ | `reset_context` · `clear_history` · `reset_settings` · `test_tts` · `reload_elevenlabs_voices` |
| `/api/auth/*` | — | `status` · `setup` · `login` · `logout` · `change` (cần đăng nhập) |
| `GET /healthz` | — | Health check cho k8s |
| `WS /ws/audio` | mã thiết bị | Kênh âm thanh hai chiều với thiết bị |

Tham số query của `/ws/audio`:

| Tham số | Giá trị | Ý nghĩa |
|---|---|---|
| `format` | `pcm` · `mp3` (mặc định) | Định dạng âm thanh server gửi về |
| `vad` | `auto` · `manual` (mặc định) | `auto`: server tự ngắt câu. `manual`: thiết bị gửi `END_OF_SPEECH` |
| `tts` | `on` · `off` | Ép bật / tắt giọng đọc cho kết nối này |
| `buf` | số byte | Dung lượng bộ đệm loa, để server gửi đúng nhịp phát |
| `dev` | chuỗi | Định danh thiết bị (ESP32 dùng MAC) để giữ ngữ cảnh hội thoại |
| `token` | chuỗi | Mã kết nối thiết bị (bắt buộc khi server đã đặt mã) |

## Triển khai

Docker + k3s: xem [DEPLOY_K3S.md](DEPLOY_K3S.md).

```powershell
.\deploy-k3s.ps1 -Tag 0.2.0
```

- Dữ liệu (cài đặt, khóa API, mật khẩu, cache model) nằm ở `/data` trên PVC — giữ nguyên qua các lần restart pod.
- Probe của pod dùng `/healthz`, không cần đăng nhập.
- Secret `autobot-env` được tạo lại từ `.env` mỗi lần deploy — `.env` cần đủ các khóa đang dùng, hoặc nhập khóa trên Dashboard sau khi deploy.

## Kiểm thử

Cần server đang chạy ở `localhost:8000`:

```powershell
python mock_esp32_client.py     # giả lập ESP32: thu mic 4 s, gửi lên, phát lại câu trả lời
python test_pipeline_e2e.py     # test end-to-end toàn pipeline
```

### Đo nhận dạng giọng nói trên giọng thật

[tools/stt_bench.py](tools/stt_bench.py) đo tỉ lệ lỗi từ (WER) của các bộ STT trên giọng của một người cụ thể. Bộ dữ liệu tạo ra (`metadata.csv` + `clips/`) đúng khuôn *audiofolder* của HuggingFace nên dùng lại được để luyện model riêng.

```powershell
# 1. Cắt bản ghi dài thành từng câu (hoặc đưa thư mục recordings/ — mỗi WAV là 1 lượt nói qua thiết bị)
python tools/stt_bench.py cut "recordings/Data/ban_ghi.mp3" --out recordings/bench/ten --limit 200
# 2. Chép nháp bằng Gemini cho đỡ gõ
python tools/stt_bench.py draft recordings/bench/ten --engine gemini
# 3. Mở trang web cục bộ: nghe từng câu, sửa chữ cho đúng (Ctrl+Enter), câu hỏng / người khác nói thì Bỏ
python tools/stt_bench.py review recordings/bench/ten
# 4. Đo: bộ STT x cách tiền xử lý (raw · wide = server hiện tại · bandpass = cách cũ)
python tools/stt_bench.py eval recordings/bench/ten --engines google,scribe,gemini --preprocess wide,bandpass
```

Bộ STT: `google`, `scribe[:model]`, `gemini[:model]`, `whisper:<model|thư mục>` (cần `pip install faster-whisper`). `--hint "từ hay gặp"` đo hiệu quả gợi ý ngữ cảnh. Kết quả nằm ở `results/summary.md` và mỗi câu một dòng trong `results/*.csv`. Đo model đã luyện riêng thì dùng `--split test`. Bản ghi giọng nói là dữ liệu cá nhân: để trong `recordings/` (đã `.gitignore`).

## Cấu trúc mã nguồn

```text
server.py                  Điểm khởi chạy
autobot/
  main.py                  Tạo app FastAPI, gắn router, warm-up, chạy uvicorn
  api/                     Dashboard, cài đặt, khóa API, đăng nhập, WebSocket /ws/audio
  ai/                      Danh sách nhà cung cấp (providers.py), DxAI, Gemini, bộ Nội bộ
  tts/                     VieNeu, Edge-TTS, ElevenLabs, synthesizer, phát theo nhịp
  stt/                     Nhận dạng giọng nói (Google, ElevenLabs Scribe)
  audio/                   VAD, DSP, chẩn đoán âm thanh
  conversation/            Pipeline hội thoại, phiên theo thiết bị, cắt mệnh đề
  config/                  Giá trị mặc định, schema cài đặt Dashboard, settings.json
  core/                    Đường dẫn, log, .env, khóa API (secrets), mật khẩu (auth)
  devices/                 Thiết bị đang kết nối, phát thử
  web/                     Dashboard + trang đăng nhập (HTML / CSS / JS)
esp32_full_duplex/         Firmware ESP32-S3 (mic + loa + OLED)
esp32_audio_test/          Sketch thử âm thanh
k8s/  Dockerfile           Đóng gói và manifest k3s
live_pc_client.py          Client rảnh tay trên PC
mock_esp32_client.py       Giả lập ESP32 bằng mic PC
test_pipeline_e2e.py       Test end-to-end
tools/stt_bench.py         Đo WER các bộ STT trên giọng thật, dựng bộ dữ liệu luyện riêng
```

## Xử lý sự cố

| Triệu chứng | Cách xử lý |
|---|---|
| Dòng **Chế độ AI** màu vàng, báo thiếu khóa | Nhập khóa API trong khối nhà cung cấp trên Dashboard, hoặc thêm vào `.env` |
| ElevenLabs báo **HTTP 402** trong log | Giọng Voice Library cần gói trả phí; dùng giọng premade / tự tạo, hoặc nâng gói. AutoBot tự đọc bằng Edge-TTS và thử lại sau 10 phút |
| Ô chọn giọng ElevenLabs chỉ có giọng trong `.env` | Khóa thiếu quyền *Voices: Read* — bật quyền rồi bấm ↻ |
| Khởi động chậm 15–25 giây | Đang nạp model VieNeu; tắt giọng đọc hoặc chọn Edge-TTS |
| Chọn ElevenLabs Scribe nhưng log báo `STT_WARN ... HTTP 401` | Khóa thiếu quyền *Speech to Text* — mọi lượt đang chạy bằng Google. Bật quyền cho khóa trên elevenlabs.io (Developers › API Keys) |
| Hay cắt câu / không nhận ra chữ | Chỉnh nhóm **🎙️ Nghe & ngắt câu**; bật lưu WAV để nghe lại âm thanh server nhận trong `recordings/` |
| Tiếng ESP32 bị giật | Kiểm tra đã bật OPI PSRAM khi nạp (không có PSRAM bộ đệm chỉ ~1 giây) |
| Mic ESP32 chỉ thu tiếng ù 50 Hz | Kiểm tra dây SD và chân L/R của INMP441, không để thả nổi |
| Quên mật khẩu Dashboard | Xóa `auth.json` trong thư mục dữ liệu, tải lại trang |
| Thiết bị không kết nối được, log có `WS_REJECT` | Mã kết nối thiết bị sai hoặc thiếu — kiểm tra `DEVICE_TOKEN` trong `secrets.h` / `AUTOBOT_DEVICE_TOKEN` |
| Chế độ AI báo "chưa cấu hình địa chỉ máy chủ DxAI" | Nhập địa chỉ máy chủ ở khối DxAI trên Dashboard hoặc `DXAI_BASE_URL` trong `.env` |

## Giấy phép

Phát hành theo giấy phép [MIT](LICENSE) © 2026 Phong Pham.
