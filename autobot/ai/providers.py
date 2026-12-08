"""
Danh sách nhà cung cấp AI trả lời hội thoại. Chọn trên Dashboard (cài đặt `ai_provider`).

Thêm nhà cung cấp mới (OpenAI, Claude...): viết 1 lớp ChatTurn cùng giao diện với DxAIChatTurn / GeminiChatTurn
(stream_clauses(emit), describe(), save_to_history()), rồi thêm 1 mục vào PROVIDERS + option trong schema.
"""
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

from autobot.config.store import CFG


@dataclass(frozen=True)
class Provider:
    code: str
    label: str
    secret_name: str                         # tên khóa API (Dashboard / .env)
    get_key: Callable[[], str]               # "" = chưa có khóa dùng được
    make_turn: Callable[..., Any]          # (khóa, session_state, câu nói, hint="", speaker="")
    describe: Callable[[], str]              # mô tả ngắn cấu hình đang dùng (hiện trên Dashboard)
    missing_dependency: Callable[[], str] = lambda: ""  # thiếu thư viện / cấu hình -> mô tả, đủ -> ""


def _dxai_key() -> str:
    from autobot.ai.dxai_chat import get_dxai_api_key
    return get_dxai_api_key()


def _dxai_missing() -> str:
    return "" if str(CFG["dxai_base_url"]).strip() else "chưa cấu hình địa chỉ máy chủ DxAI"


def _dxai_turn(key: str, state: Dict[str, Any], text: str, hint: str = "", speaker: str = "") -> Any:
    from autobot.ai.dxai_chat import DxAIChatTurn
    return DxAIChatTurn(key, state, text, hint, speaker)


def _gemini_key() -> str:
    from autobot.ai.gemini_client import get_active_api_key
    return get_active_api_key()


def _gemini_missing() -> str:
    from autobot.ai.gemini_client import HAS_GENAI
    return "" if HAS_GENAI else "chưa cài thư viện google-genai"


def _gemini_turn(key: str, state: Dict[str, Any], text: str, hint: str = "", speaker: str = "") -> Any:
    from autobot.ai.gemini_chat import GeminiChatTurn
    return GeminiChatTurn(key, state, text, hint, speaker)


PROVIDERS: Dict[str, Provider] = {
    "dxai": Provider(
        "dxai", "DxAI", "DXAI_API_KEY", _dxai_key, _dxai_turn,
        lambda: f"agent {CFG['dxai_agent_code']} @ {urlparse(CFG['dxai_base_url']).netloc or CFG['dxai_base_url']} · tenant {CFG['dxai_tenant']}",
        _dxai_missing,
    ),
    "gemini": Provider(
        "gemini", "Google Gemini", "GEMINI_API_KEY", _gemini_key, _gemini_turn,
        lambda: f"{CFG['gemini_model']} · suy nghĩ {CFG['gemini_thinking']}", _gemini_missing,
    ),
}
LOCAL_LABEL = "Nội bộ"


def resolve() -> Tuple[Optional[Provider], str, str]:
    """
    (nhà cung cấp, khóa, vấn đề). Nhà cung cấp = None -> trả lời bằng bộ Nội bộ;
    `vấn đề` khác rỗng khi đã chọn 1 nhà cung cấp nhưng chưa dùng được (thiếu khóa / thiếu thư viện).
    """
    p = PROVIDERS.get(CFG["ai_provider"])
    if p is None:
        return None, "", ""
    missing = p.missing_dependency()
    if missing:
        return None, "", f"Đã chọn {p.label} nhưng {missing}"
    key = p.get_key()
    if not key:
        return None, "", f"Đã chọn {p.label} nhưng chưa có khóa {p.secret_name} (nhập trên Dashboard hoặc .env)"
    return p, key, ""


def status() -> Tuple[str, bool]:
    """(dòng trạng thái cho Dashboard / log khởi động, đang dùng đúng nhà cung cấp đã chọn?)"""
    p, _, problem = resolve()
    if problem:
        return f"⚠️ {problem} → đang trả lời bằng bộ {LOCAL_LABEL}", False
    if p is None:
        return f"{LOCAL_LABEL} — trả lời đơn giản theo luật, không cần Internet", True
    return f"{p.label} — {p.describe()}", True
