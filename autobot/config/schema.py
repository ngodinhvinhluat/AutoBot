"""Danh sách cài đặt chỉnh trực tiếp trên Dashboard (nhóm, kiểu, giới hạn, nhãn tiếng Việt)."""
from typing import Any, Dict, List

from autobot.config import defaults as d
from autobot.config.prompts import SYSTEM_INSTRUCTION
from autobot.tts.elevenlabs_engine import MODEL_OPTIONS as _EL_MODELS
from autobot.tts.elevenlabs_engine import fetch_voice_options as _el_voice_options
from autobot.tts.voices import vieneu_voice_options

G_DEV = "📟 Kết nối thiết bị"
G_TTS = "🔊 Loa & giọng đọc"
G_AI = "🤖 Trí tuệ nhân tạo"
G_VAD = "🎙️ Nghe & ngắt câu (VAD / STT)"
G_CAM = "📷 Camera & khuôn mặt"
G_DBG = "🩺 Chẩn đoán"

# Tiêu đề phụ trong nhóm (section) + điều kiện hiện (show_if: {key: [giá trị...]}) — Dashboard ẩn control không áp dụng
S_COMMON = "Chung"
S_EL = "Giọng ElevenLabs"
S_PLAY = "Phát ra loa"
S_VOICE = "Xưng hô theo giọng"
S_ADDRESS = "Khi nào trả lời"

_TTS_RATES = ("-20%", "-10%", "+0%", "+10%", "+20%", "+30%")

SETTINGS_SCHEMA: List[Dict[str, Any]] = [
    {"group": G_DEV, "key": "device_token", "type": "secret", "secret": "DEVICE_TOKEN", "generate": True,
     "label": "Mã kết nối thiết bị (token)",
     "help": "Có mã: thiết bị phải gửi ?token=<mã> khi kết nối /ws/audio, sai thì bị từ chối. Để trống: mọi thiết bị đều "
             "kết nối được — không nên khi mở server ra Internet (người lạ dùng bot sẽ tốn quota AI / TTS). "
             "ESP32: #define DEVICE_TOKEN trong secrets.h · client PC: biến môi trường AUTOBOT_DEVICE_TOKEN."},

    # --- Chung ---
    {"group": G_TTS, "section": S_COMMON, "key": "tts_output", "type": "bool", "default": d.TTS_OUTPUT_DEFAULT,
     "label": "Phát giọng đọc ra loa",
     "help": "Tắt = chỉ trả lời bằng chữ (Dashboard + OLED), phản hồi nhanh hơn ~4s."},
    {"group": G_TTS, "section": S_COMMON, "key": "tts_engine", "type": "select",
     "default": d.TTS_ENGINE if d.TTS_ENGINE in ("vieneu", "edge_tts", "elevenlabs") else "vieneu",
     "label": "Bộ tổng hợp giọng",
     "options": [["vieneu", "VieNeu — chạy trên máy"], ["edge_tts", "Edge-TTS — Microsoft, miễn phí"],
                 ["elevenlabs", "ElevenLabs — cloud, trả phí"]],
     "help": "Chỉ hiện cài đặt của bộ đang chọn. VieNeu / ElevenLabs lỗi thì tự đọc bằng Edge-TTS."},

    # --- VieNeu ---
    {"group": G_TTS, "section": "Giọng VieNeu", "show_if": {"tts_engine": ["vieneu"]},
     "key": "vieneu_voice", "type": "select", "default": d.TTS_VOICE,
     "label": "Giọng đọc", "options": vieneu_voice_options(d.TTS_VOICE)},
    {"group": G_TTS, "section": "Giọng VieNeu", "show_if": {"tts_engine": ["vieneu"]},
     "key": "vieneu_precision", "type": "select", "default": "fp32",
     "label": "Độ chính xác model (CPU)",
     "options": [["fp32", "fp32 — mặc định của thư viện"], ["int8", "int8 — nhanh ~1.7x (đo trên i7-7700)"]],
     "help": "Đổi là nạp lại model ở nền (~15s), lượt đang nói vẫn dùng model cũ. Thư viện cảnh báo int8 có thể méo "
             "trên CPU không có VNNI (i7-7700 không có) — đo thử chưa thấy méo, hãy nghe so sánh."},

    # --- Edge-TTS ---
    {"group": G_TTS, "section": "Giọng Edge-TTS", "show_if": {"tts_engine": ["edge_tts"]},
     "key": "edge_voice", "type": "select", "default": "vi-VN-HoaiMyNeural",
     "label": "Giọng đọc",
     "options": [["vi-VN-HoaiMyNeural", "Hoài My — Nữ"], ["vi-VN-NamMinhNeural", "Nam Minh — Nam"]]},
    {"group": G_TTS, "section": "Giọng Edge-TTS", "show_if": {"tts_engine": ["edge_tts"]},
     "key": "tts_rate", "type": "select", "default": d.TTS_RATE if d.TTS_RATE in _TTS_RATES else "+0%",
     "label": "Tốc độ đọc",
     "options": [["-20%", "Chậm (-20%)"], ["-10%", "Hơi chậm (-10%)"], ["+0%", "Bình thường"], ["+10%", "Hơi nhanh (+10%)"], ["+20%", "Nhanh (+20%)"], ["+30%", "Rất nhanh (+30%)"]]},

    # --- ElevenLabs ---
    {"group": G_TTS, "section": S_EL, "show_if": {"tts_engine": ["elevenlabs"]},
     "key": "elevenlabs_api_key", "type": "secret", "secret": "ELEVENLABS_API_KEY", "label": "Khóa API",
     "help": "elevenlabs.io > Developers > API Keys. Cần quyền Text to Speech; thêm Voices: Read để tải danh sách giọng."},
    {"group": G_TTS, "section": S_EL, "show_if": {"tts_engine": ["elevenlabs"]},
     "key": "elevenlabs_voice", "type": "select", "default": d.ELEVENLABS_VOICE_ID,
     "label": "Giọng đọc", "options": _el_voice_options(d.ELEVENLABS_VOICE_ID), "reload_action": "reload_elevenlabs_voices",
     "help": "👤 giọng trong tài khoản · 📚 Voice Library tiếng Việt (100 giọng thịnh hành) · 📝 ELEVENLABS_VOICES trong .env. "
             "👤/📚 cần khóa có quyền Voices: Read; giọng 📚 cần gói trả phí. Bấm ↻ để tải lại, không cần khởi động lại server."},
    {"group": G_TTS, "section": S_EL, "show_if": {"tts_engine": ["elevenlabs"]},
     "key": "elevenlabs_model", "type": "select",
     "default": d.ELEVENLABS_MODEL if d.ELEVENLABS_MODEL in [m[0] for m in _EL_MODELS] else "eleven_v4_turbo",
     "label": "Model", "options": _EL_MODELS,
     "help": "Mẩu đầu (phát dần, đo từ VN): v4 Turbo ~0.6s, Flash ~0.7s, v4 ~1.3s. Model có 😄 đọc emoji trong câu trả lời "
             "thành tiếng cười / thở dài thật ([laughs], [sighs]) và AI được phép chèn emoji; model khác thì bỏ emoji khi đọc. "
             "Muốn cười rõ hơn: hạ Độ ổn định xuống ~0.3."},
    {"group": G_TTS, "section": S_EL, "show_if": {"tts_engine": ["elevenlabs"]},
     "key": "elevenlabs_websocket", "type": "bool", "default": True,
     "label": "Kết nối WebSocket (nhanh hơn)",
     "help": "Mở sẵn 1 kết nối mỗi lượt trong lúc AI đang nghĩ. Mẩu đầu: v4 ~1.3s -> ~0.8s, v4 Turbo ~0.9s -> ~0.15s. "
             "Chỉ áp dụng cho model v3 / v4 / v4 Turbo, khi Tốc độ đọc = 1.0 và Style = 0 (WebSocket không có 2 cài đặt này, "
             "cũng không có Speaker boost); còn lại hoặc khi lỗi thì tự dùng REST như cũ."},
    {"group": G_TTS, "section": S_EL, "show_if": {"tts_engine": ["elevenlabs"]},
     "key": "elevenlabs_speed", "type": "range", "default": 1.0, "min": 0.7, "max": 1.2, "step": 0.05, "unit": "×",
     "label": "Tốc độ đọc"},
    {"group": G_TTS, "section": S_EL, "show_if": {"tts_engine": ["elevenlabs"]},
     "key": "elevenlabs_stability", "type": "range", "default": 0.5, "min": 0, "max": 1, "step": 0.05,
     "label": "Stability — độ ổn định",
     "help": "Thấp: biểu cảm, dao động hơn. Cao: đều, ổn định. Model v3 chỉ nhận 0 / 0.5 / 1."},
    {"group": G_TTS, "section": S_EL, "show_if": {"tts_engine": ["elevenlabs"]},
     "key": "elevenlabs_similarity", "type": "range", "default": 0.75, "min": 0, "max": 1, "step": 0.05,
     "label": "Similarity — bám giọng gốc", "help": "Quá cao có thể kéo theo tạp âm của mẫu giọng."},
    {"group": G_TTS, "section": S_EL, "show_if": {"tts_engine": ["elevenlabs"]},
     "key": "elevenlabs_style", "type": "range", "default": 0.0, "min": 0, "max": 1, "step": 0.05,
     "label": "Style — phóng đại phong cách", "help": "> 0 làm chậm tổng hợp. Để 0 cho hội thoại."},
    {"group": G_TTS, "section": S_EL, "show_if": {"tts_engine": ["elevenlabs"]},
     "key": "elevenlabs_speaker_boost", "type": "bool", "default": True,
     "label": "Speaker boost", "help": "Tăng độ giống giọng gốc, thêm chút độ trễ."},

    # --- Phát ra loa (chung) ---
    {"group": G_TTS, "section": S_PLAY, "show_if": {"tts_engine": ["vieneu", "elevenlabs"]},
     "key": "tts_stream", "type": "bool", "default": True,
     "label": "Phát dần khi đang tổng hợp",
     "help": "Bật: loa cất tiếng ngay khi có mẩu âm thanh đầu thay vì chờ xong cả câu. Tắt: tổng hợp trọn từng câu rồi mới phát."},
    {"group": G_TTS, "section": S_PLAY, "key": "tts_max_prebuffer", "type": "range", "default": 2.0, "min": 0, "max": 5, "step": 0.5, "unit": "s",
     "label": "Chờ tối đa trước khi phát (chống ngắt quãng)",
     "help": "Khi câu trả lời dài mà tổng hợp gần sát thời gian thực, server tự ước lượng và chờ thêm "
             "(không quá mức này) để phát liền mạch. 0 = phát ngay, có thể ngắt quãng giữa các câu."},
    {"group": G_TTS, "section": S_PLAY, "key": "tts_boost_db", "type": "range", "default": d.TTS_BOOST_DB, "min": 0, "max": 15, "step": 1, "unit": "dB",
     "label": "Tăng âm lượng",
     "help": "Chuẩn hóa lên ~95% rồi tăng thêm (nén mềm). 6-9dB: to rõ; >12dB: dễ rè. "
             "Khi phát dần: chuẩn hóa theo đỉnh điển hình của giọng (tự học qua các câu)."},

    # --- Nhạc & hát ---
    {"group": G_TTS, "section": "Nhạc & hát", "key": "music_enabled", "type": "bool", "default": True,
     "label": "Mở bài hát theo yêu cầu",
     "help": "Người dùng muốn nghe bài nào (\"mở bài Jingle Bells\", \"hát đi\"...) thì AI chỉ đưa tên bài, server phát "
             "từ 🎵 Thư viện nhạc (ô bên dưới Camera). Không có thì tự tìm bản thu hợp pháp (nếu bật bên dưới)."},
    {"group": G_TTS, "section": "Nhạc & hát", "show_if": {"music_enabled": [True]},
     "key": "music_online", "type": "bool", "default": True,
     "label": "Tự tìm & tải bài chưa có",
     "help": "Tìm trên Wikimedia Commons, chỉ lấy file public domain / CC0 / CC BY / CC BY-SA, ưu tiên bản ca đoàn "
             "Singing Sergeants (luôn có lời), lưu vào thư viện kèm tác giả + giấy phép. Hợp với bài truyền thống (Giáng sinh, Happy Birthday, "
             "nhạc cổ điển); nhạc Việt / nhạc pop hiện đại gần như không có -> tải MP3 của bạn lên thư viện."},
    {"group": G_TTS, "section": "Nhạc & hát", "show_if": {"music_enabled": [True]},
     "key": "music_max_seconds", "type": "range", "default": 30, "min": 15, "max": 600, "step": 15, "unit": "s",
     "label": "Phát một đoạn dài",
     "help": "Phát đoạn bắt đầu ngay trước câu hát đầu tiên (bỏ nhạc dạo), dài chừng này rồi nhỏ dần 2s cuối. "
             "Trong lúc phát nhạc, mic tạm khóa như khi bot đang nói."},
    {"group": G_TTS, "section": "Nhạc & hát", "key": "singing_enabled", "type": "bool", "default": True,
     "label": "Cho bot sáng tác bài riêng",
     "help": "Bài có tên người, chủ đề riêng (\"sáng tác bài mừng sinh nhật mẹ Lan\"): AI viết lời -> Eleven Music tạo "
             "bài (~5-10s). Chỉ làm khi người dùng đồng ý / chủ động nhờ. Mặc định hát không nhạc nền, người dùng xin thì "
             "thêm nhạc nền. Cần khóa ElevenLabs có quyền "
             "Music và gói trả phí. Bài đã tạo được lưu lại, yêu cầu lại đúng bài thì phát ngay."},
    {"group": G_TTS, "section": "Nhạc & hát", "show_if": {"singing_enabled": [True]},
     "key": "song_seconds", "type": "range", "default": 30, "min": 15, "max": 90, "step": 5, "unit": "s",
     "label": "Độ dài bài hát",
     "help": "Bài dài thì tạo lâu hơn và tốn nhiều credit hơn (Eleven Music tính theo thời lượng)."},
    {"group": G_TTS, "section": "Nhạc & hát", "show_if": {"singing_enabled": [True]},
     "key": "music_model", "type": "select", "default": "music_v2_5",
     "label": "Model tạo nhạc",
     "options": [["music_v2_5", "Music v2.5 — mới nhất"], ["music_v2", "Music v2"]]},

    # --- Chung ---
    {"group": G_AI, "section": S_COMMON, "key": "ai_provider", "type": "select", "default": d.AI_PROVIDER,
     "label": "Nhà cung cấp AI",
     "options": [["dxai", "DxAI — AI agent của New Ocean IS"], ["gemini", "Google Gemini"], ["local", "Nội bộ — không cần Internet"]],
     "help": "Chỉ hiện cài đặt của nhà cung cấp đang chọn. Chưa có khóa API hoặc gọi lỗi thì tự trả lời bằng bộ Nội bộ."},
    {"group": G_AI, "section": S_COMMON, "key": "history_turns", "type": "range", "default": 20, "min": 2, "max": 60, "step": 1, "unit": "lượt",
     "label": "Số lượt hội thoại AI ghi nhớ",
     "help": "Ngữ cảnh gắn theo thiết bị: ESP32 mất kết nối rồi vào lại vẫn nhớ. Không nói gì 30 phút thì bắt đầu cuộc trò chuyện mới."},

    # --- Khi nào trả lời ---
    {"group": G_AI, "section": S_ADDRESS, "key": "reply_mode", "type": "select", "default": "name",
     "label": "Khi nào bot trả lời",
     "options": [["name", "Chỉ khi được gọi tên / đang trò chuyện"], ["always", "Mọi câu nghe được (như cũ)"]],
     "help": "Gọi đúng tên bot (ở bất kỳ chỗ nào trong câu) thì trả lời. Bot vừa nói xong thì trong ít giây sau người "
             "dùng đáp tiếp không cần gọi lại tên — AI tự hiểu câu đó có nói với bot không, người trong phòng đang nói "
             "với nhau thì im lặng. Còn lại bỏ qua, không gọi AI. Chế độ bấm nút để nói (VAD manual) luôn trả lời."},
    {"group": G_AI, "section": S_ADDRESS, "show_if": {"reply_mode": ["name"]},
     "key": "bot_names", "type": "text", "default": "Doxi, Đô Si, Doxy",
     "label": "Tên gọi bot (ngăn bởi dấu phẩy)",
     "help": "So khớp không phân biệt dấu / hoa thường / khoảng trắng; tên từ 6 chữ cái cho lệch 1 chữ. Nhận dạng giọng "
             "nói hay viết sai tên kiểu nào (xem cột \"Bạn nói\" ở Lịch sử hội thoại) thì thêm cách viết đó vào đây."},
    {"group": G_AI, "section": S_ADDRESS, "show_if": {"reply_mode": ["name"]},
     "key": "bot_aliases", "type": "text",
     "default": "robot AI của DxFactory, robot của DxFactory, AI của DxFactory, robot DxFactory, AI của Indus, "
                "AI của Industrial, AI team Industrial, robot team Industrial, AI của DX, AI DX, DX ơi, Đi Ích ơi, "
                "robot ơi, rô bốt ơi",
     "label": "Cách gọi gián tiếp (ngăn bởi dấu phẩy)",
     "help": "Lấy theo lời bot tự giới thiệu khi được hỏi \"bạn là ai\" (\"em là Doxi, robot AI của DxFactory và team "
             "Industrial\"). "
             "Nhắc tới một cụm trong này cũng tính là gọi bot. Cụm ngắn hay gặp trong chuyện thường (\"DX\", \"DxAI\" "
             "khi bàn dự án) nên kèm \"ơi\"; bị trả lời nhầm thì sửa / xóa bớt."},
    {"group": G_AI, "section": S_ADDRESS, "show_if": {"reply_mode": ["name"]},
     "key": "follow_up_seconds", "type": "range", "default": 20, "min": 0, "max": 120, "step": 5, "unit": "s",
     "label": "Nói tiếp không cần gọi tên trong",
     "help": "Tính từ lúc bot nói xong. 0 = câu nào cũng phải gọi tên."},

    # --- Xưng hô theo giọng ---
    {"group": G_AI, "section": S_VOICE, "key": "gender_detect", "type": "bool", "default": False,
     "label": "Xưng anh / chị theo giọng người nói",
     "help": "Mỗi lượt, server đoán nam/nữ từ 3s to nhất của câu nói (model ECAPA chạy trên máy, không gọi API, ~0.1s) "
             "rồi gửi ghi chú cho AI. Chưa chắc thì xưng \"bạn\". Lần đầu tải model ~63MB. "
             "Mặc định TẮT: qua mic ESP32 hay đoán sai (giọng nam bị chấm nữ 0.94)."},
    {"group": G_AI, "section": S_VOICE, "show_if": {"gender_detect": [True]},
     "key": "gender_female_threshold", "type": "range", "default": 0.9, "min": 0.5, "max": 0.99, "step": 0.01,
     "label": "Ngưỡng coi là nữ (P nữ ≥)",
     "help": "Model hay chấm giọng nam tiếng Việt lên 0.5-0.8 nên ngưỡng nữ để cao. Log GENDER ghi P nữ từng lượt để hiệu chỉnh."},
    {"group": G_AI, "section": S_VOICE, "show_if": {"gender_detect": [True]},
     "key": "gender_male_threshold", "type": "range", "default": 0.5, "min": 0.05, "max": 0.9, "step": 0.01,
     "label": "Ngưỡng coi là nam (P nữ <)",
     "help": "Giữa hai ngưỡng thì xưng \"bạn\". Nâng lên 0.8 để bắt thêm giọng nam (đúng ~98% trên dữ liệu thử), "
             "nhưng giọng nữ qua mic ESP32 có thể bị gọi nhầm là \"anh\"."},
    {"group": G_AI, "section": S_VOICE, "key": "speaker_recognition", "type": "bool", "default": True,
     "label": "Nhận ra người quen qua giọng nói",
     "help": "Đăng ký ở ⚙️ Cài đặt (góc trên). Giọng khớp người đã đăng ký -> AI gọi theo cách gọi của người đó; "
             "không khớp -> xưng anh/chị theo giọng như trên (nếu bật). Chỉ lưu dấu giọng, không lưu âm thanh. Lần đầu tải model ~84MB. "
             "Không dùng để xác thực: phát lại bản ghi âm là qua mặt được."},
    {"group": G_AI, "section": S_VOICE, "show_if": {"speaker_recognition": [True]},
     "key": "speaker_match_threshold", "type": "range", "default": 0.55, "min": 0.4, "max": 0.9, "step": 0.01,
     "label": "Ngưỡng nhận là người quen (điểm giống ≥)",
     "help": "Thấp: dễ nhận ra hơn nhưng người lạ dễ bị gọi nhầm tên. Cao: chắc hơn nhưng hay \"không nhận ra\". "
             "Đo trên mic ESP32 thật: đúng người 0.57-0.80, người khác / tiếng nền tối đa ~0.54. "
             "Log VOICE ghi điểm từng lượt để hiệu chỉnh."},
    {"group": G_AI, "section": S_VOICE, "show_if": {"speaker_recognition": [True]},
     "key": "speaker_margin", "type": "range", "default": 0.1, "min": 0.0, "max": 0.3, "step": 0.01,
     "label": "Cách biệt tối thiểu với người giống thứ hai",
     "help": "Hai người giọng gần nhau thì không đoán bừa. Đo thử: 0.10 giảm người lạ bị nhận nhầm từ ~50% xuống ~10%."},
    {"group": G_AI, "section": S_VOICE, "show_if": {"speaker_recognition": [True]},
     "key": "speaker_short_seconds", "type": "range", "default": 2.5, "min": 0.0, "max": 5.0, "step": 0.1,
     "label": "Câu ngắn hơn (giây) thì siết cách biệt",
     "help": "Câu ngắn (\"Alo\", \"Có nhận ra tôi không?\") cho dấu giọng kém chắc: qua mic ESP32 câu ~2s của cùng một người "
             "chỉ giống nhau 0.24-0.58. 0 = không phân biệt câu ngắn."},
    {"group": G_AI, "section": S_VOICE, "show_if": {"speaker_recognition": [True]},
     "key": "speaker_short_margin", "type": "range", "default": 0.15, "min": 0.0, "max": 0.4, "step": 0.01,
     "label": "Cách biệt tối thiểu với câu ngắn",
     "help": "Câu ngắn phải hơn người giống thứ hai ít nhất chừng này mới gọi tên (lấy số lớn hơn giữa hai mức cách biệt). "
             "VD Luật bị nhận nhầm thành Phong 0.59 / cách biệt 0.13 -> với 0.15 thành \"người lạ\" thay vì gọi sai tên."},
    {"group": G_AI, "section": S_VOICE, "show_if": {"speaker_recognition": [True]},
     "key": "speaker_voice_enroll", "type": "bool", "default": True,
     "label": "Cho tự đăng ký bằng lời nói",
     "help": "AI (DxAI / Gemini) tự hiểu khi người nói muốn được nhớ giọng (nói kiểu gì cũng được) hoặc người lạ tự giới "
             "thiệu tên -> ghi nhớ tạm câu đó (phải đủ rõ tiếng người) và nhờ họ tự giới thiệu vài câu; có thêm câu rõ "
             "cùng giọng mới giữ hẳn hồ sơ, không thì bỏ (đảm bảo chất lượng). Muốn quên -> hỏi lại rồi xóa. "
             "Tên đã có mà giọng không khớp thì từ chối (chống người khác ghi đè). Bộ Nội bộ không hỗ trợ. "
             "Tắt nếu robot đặt ở nơi đông người lạ."},

    # --- DxAI ---
    {"group": G_AI, "section": "DxAI", "show_if": {"ai_provider": ["dxai"]},
     "key": "dxai_api_key", "type": "secret", "secret": "DXAI_API_KEY", "label": "Khóa API",
     "help": "Dạng dxai_{tenant}_{prefix}_{secret}, scope ai.run — tạo ở DxAI > Quản trị > Khóa API."},
    {"group": G_AI, "section": "DxAI", "show_if": {"ai_provider": ["dxai"]},
     "key": "dxai_base_url", "type": "text", "default": d.DXAI_BASE_URL, "label": "Địa chỉ máy chủ",
     "help": "VD: https://dxai.example.com — máy chủ DxAI có agent cần dùng."},
    {"group": G_AI, "section": "DxAI", "show_if": {"ai_provider": ["dxai"]},
     "key": "dxai_tenant", "type": "text", "default": d.DXAI_TENANT, "label": "Tenant"},
    {"group": G_AI, "section": "DxAI", "show_if": {"ai_provider": ["dxai"]},
     "key": "dxai_agent_code", "type": "text", "default": d.DXAI_AGENT_CODE, "label": "Mã agent",
     "help": "Tính cách, lời nhắc hệ thống, công cụ và model cấu hình trên chính agent ở DxAI."},

    # --- Google Gemini ---
    {"group": G_AI, "section": "Google Gemini", "show_if": {"ai_provider": ["gemini"]},
     "key": "gemini_api_key", "type": "secret", "secret": "GEMINI_API_KEY", "label": "Khóa API",
     "help": "Google AI Studio > Get API key."},
    {"group": G_AI, "section": "Google Gemini", "show_if": {"ai_provider": ["gemini"]},
     "key": "gemini_model", "type": "text", "default": d.GEMINI_MODEL, "label": "Model"},
    {"group": G_AI, "section": "Google Gemini", "show_if": {"ai_provider": ["gemini"]},
     "key": "gemini_thinking", "type": "select", "default": "low",
     "label": "Mức suy nghĩ",
     "options": [["minimal", "Tối thiểu (nhanh nhất, nông nhất)"], ["low", "Thấp (khuyến nghị)"],
                 ["medium", "Vừa (chậm hơn)"], ["high", "Cao (chậm nhất)"]],
     "help": "Đo thực tế với flash-lite: minimal và low đều có chữ đầu sau ~0.5-1s."},
    {"group": G_AI, "section": "Google Gemini", "show_if": {"ai_provider": ["gemini"]},
     "key": "system_instruction", "type": "textarea", "default": SYSTEM_INSTRUCTION,
     "label": "Lời nhắc hệ thống (tính cách & cách trả lời)",
     "help": "Áp dụng từ lượt nói tiếp theo. Nên giữ yêu cầu trả lời ngắn để giọng đọc nhanh."},

    {"group": G_VAD, "key": "stt_engine", "type": "select", "default": d.STT_ENGINE if d.STT_ENGINE in ("google", "elevenlabs") else "google",
     "label": "Bộ nhận dạng giọng nói (giọng → chữ)",
     "options": [["google", "Google — miễn phí, không cần khóa"], ["elevenlabs", "ElevenLabs Scribe — cloud, trả phí"]],
     "help": "ElevenLabs dùng khóa STT riêng bên dưới; để trống thì dùng chung khóa ElevenLabs ở nhóm Loa & giọng đọc "
             "(khóa cần quyền Speech to Text). Scribe lỗi / thiếu khóa thì tự dùng Google cho lượt đó."},
    {"group": G_VAD, "show_if": {"stt_engine": ["elevenlabs"]},
     "key": "elevenlabs_stt_api_key", "type": "secret", "secret": "ELEVENLABS_STT_API_KEY", "label": "Khóa API ElevenLabs cho STT",
     "help": "Không bắt buộc. Khóa có quyền Speech to Text (elevenlabs.io > Developers > API Keys). Trống = dùng chung khóa TTS."},
    {"group": G_VAD, "show_if": {"stt_engine": ["elevenlabs"]},
     "key": "elevenlabs_stt_model", "type": "select", "default": "scribe_v2", "label": "Model Scribe",
     "options": [["scribe_v2", "Scribe v2 — mặc định"], ["scribe_v3", "Scribe v3 — mới hơn"]]},
    {"group": G_VAD, "show_if": {"stt_engine": ["elevenlabs"]},
     "key": "elevenlabs_stt_realtime", "type": "bool", "default": True,
     "label": "Nhận giọng realtime (nhanh hơn ~0.6s)",
     "help": "Gửi âm thanh lên Scribe v3 Live ngay trong lúc đang nói; chốt câu xong chữ về sau ~0.25s thay vì ~0.85s. "
             "Đo trên bản ghi thật: chữ khớp bản gửi cả đoạn. Lỗi / quá 1.5s thì tự gửi cả đoạn như cũ (Model Scribe ở trên)."},
    {"group": G_VAD, "key": "stt_language", "type": "select", "default": "vi-VN",
     "label": "Ngôn ngữ nhận dạng giọng nói",
     "options": [["vi-VN", "Tiếng Việt"], ["en-US", "English (US)"]]},
    {"group": G_VAD, "key": "vad_adaptive", "type": "bool", "default": d.VAD_ADAPTIVE,
     "label": "Tự thích nghi theo nền ồn phòng",
     "help": "Bật: ngưỡng tự nâng khi phòng ồn để vẫn ngắt được câu. Tắt: dùng ngưỡng cố định bên dưới."},
    {"group": G_VAD, "key": "vad_start_factor", "type": "range", "default": d.VAD_START_FACTOR, "min": 1.5, "max": 5.0, "step": 0.1, "unit": "× nền",
     "label": "Độ to để bắt đầu thu", "help": "Cao hơn = ít bị tiếng ồn kích hoạt nhầm, nhưng phải nói to/gần hơn."},
    {"group": G_VAD, "key": "vad_continue_factor", "type": "range", "default": d.VAD_CONTINUE_FACTOR, "min": 1.1, "max": 3.0, "step": 0.1, "unit": "× nền",
     "label": "Độ to coi là vẫn đang nói", "help": "Cao hơn = ngắt câu sớm hơn khi phòng ồn."},
    {"group": G_VAD, "key": "vad_silence_seconds", "type": "range", "default": d.VAD_SILENCE_SECONDS, "min": 0.3, "max": 2.0, "step": 0.05, "unit": "s",
     "label": "Im lặng bao lâu thì chốt câu", "help": "Thấp = phản hồi nhanh nhưng dễ cắt ngang khi ngập ngừng."},
    {"group": G_VAD, "key": "vad_max_speech_seconds", "type": "range", "default": d.VAD_MAX_SPEECH_SECONDS, "min": 4, "max": 30, "step": 1, "unit": "s",
     "label": "Độ dài tối đa 1 câu"},
    {"group": G_VAD, "key": "vad_min_speech_seconds", "type": "range", "default": d.VAD_MIN_SPEECH_SECONDS, "min": 0.2, "max": 1.5, "step": 0.05, "unit": "s",
     "label": "Độ dài tối thiểu để gửi nhận dạng", "help": "Bỏ qua tiếng động quá ngắn (gõ bàn, ho...)."},
    {"group": G_VAD, "key": "vad_start_rms", "type": "range", "default": d.VAD_START_RMS, "min": 100, "max": 2000, "step": 10,
     "label": "Ngưỡng bắt đầu thu (mức sàn, RMS)"},
    {"group": G_VAD, "key": "vad_continue_rms", "type": "range", "default": d.VAD_CONTINUE_RMS, "min": 50, "max": 1500, "step": 10,
     "label": "Ngưỡng duy trì câu (mức sàn, RMS)"},
    {"group": G_VAD, "key": "vad_start_peak", "type": "range", "default": d.VAD_START_PEAK, "min": 300, "max": 10000, "step": 100,
     "label": "Biên độ đỉnh tối thiểu để bắt đầu thu"},
    {"group": G_VAD, "key": "hum_notch", "type": "bool", "default": d.HUM_NOTCH_ENABLED,
     "label": "Khử ù điện lưới 50Hz trước khi nhận dạng",
     "help": "Thử trên bản ghi thật: bật làm nhận dạng KÉM hơn. Chỉ bật để so sánh."},
    {"group": G_VAD, "key": "stt_bandpass", "type": "bool", "default": d.STT_BANDPASS_ENABLED,
     "label": "Lọc thông dải 300-3400Hz trước khi nhận dạng",
     "help": "Tắt (khuyến nghị): gửi âm đủ dải, chỉ chặn tần dưới 80Hz — giữ phụ âm s/x, ch/tr. "
             "Bật = cách cũ (cắt như điện thoại), chỉ để so sánh. Ngắt câu (VAD) luôn dùng bộ lọc này, không đổi."},

    {"group": G_CAM, "key": "face_recognition", "type": "bool", "default": True,
     "label": "Nhận diện khuôn mặt từ camera",
     "help": "Camera (face_client.py trên PC / Pi cạnh robot) gửi ảnh mặt đã cắt lên /ws/camera. Nhận ra người đã đăng ký "
             "-> AI gọi theo tên (ưu tiên hơn đoán anh/chị theo giọng). Model YuNet + SFace chạy trên máy, lần đầu tải ~37MB."},
    {"group": G_CAM, "show_if": {"face_recognition": [True]},
     "key": "face_match_threshold", "type": "range", "default": 0.36, "min": 0.25, "max": 0.7, "step": 0.01,
     "label": "Ngưỡng coi là cùng người (cosine ≥)",
     "help": "OpenCV khuyến nghị 0.363. Gọi nhầm người khác -> tăng lên; người quen hay bị coi là người lạ -> giảm hoặc "
             "đăng ký thêm mẫu. Điểm từng khung hình hiện ở mục Camera bên dưới."},
    {"group": G_CAM, "show_if": {"face_recognition": [True]},
     "key": "face_fresh_seconds", "type": "range", "default": 5, "min": 2, "max": 30, "step": 1, "unit": "s",
     "label": "Dùng kết quả camera trong",
     "help": "Lúc bắt đầu trả lời, server bỏ phiếu trên các khung hình trong khoảng này để biết ai đang đứng trước robot."},

    {"group": G_DBG, "key": "debug_save_wav", "type": "bool", "default": d.DEBUG_SAVE_TURN_WAV,
     "label": "Lưu WAV gốc mỗi lượt nói (thư mục recordings/)"},
    {"group": G_DBG, "key": "recordings_keep_days", "type": "range", "default": 7, "min": 1, "max": 90, "step": 1, "unit": "ngày",
     "show_if": {"debug_save_wav": [True]},
     "label": "Giữ bản ghi trong", "help": "Bản ghi cũ hơn bị xóa tự động mỗi khi lưu bản mới."},
    {"group": G_DBG, "key": "recordings_max_mb", "type": "range", "default": 500, "min": 50, "max": 5000, "step": 50, "unit": "MB",
     "show_if": {"debug_save_wav": [True]},
     "label": "Dung lượng tối đa cho bản ghi", "help": "Vượt mức thì xóa bản ghi cũ nhất trước. ~32 KB mỗi giây nói."},
    {"group": G_DBG, "key": "debug_log_rx_rate", "type": "bool", "default": d.DEBUG_LOG_RX_RATE,
     "label": "Ghi log tốc độ nhận âm thanh mỗi 10s"},
]

SETTINGS_INDEX: Dict[str, Dict[str, Any]] = {s["key"]: s for s in SETTINGS_SCHEMA}
