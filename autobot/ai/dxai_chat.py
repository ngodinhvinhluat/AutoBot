"""1 lượt hội thoại với agent trên DxAI, stream câu trả lời và cắt thành mệnh đề để TTS đọc ngay.

- POST /api/v1/aiPlayground/chat/stream (SSE): `ai.node` -> nhiều `ai.token {delta}` -> `done {content}`.
  AI viết tới đâu, mệnh đề đọc được tới đó -> loa cất tiếng trước khi AI viết xong cả câu trả lời.
- Server chưa có /chat/stream (404/405) -> quay về POST /api/v1/aiPlayground/chat (chờ trả nguyên câu).

Cấu hình trên Dashboard (nhóm Trí tuệ nhân tạo > DxAI): khóa API, địa chỉ máy chủ, tenant, mã agent.
Giá trị mặc định lấy từ .env: DXAI_API_KEY, DXAI_BASE_URL, DXAI_TENANT, DXAI_AGENT_CODE.
Khóa API chỉ cần scope `ai.run`; khóa đã gắn với workspace nên không cần header X-Workspace-Id.
"""
import asyncio
import json
import threading
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import requests

from autobot.ai.reply_tags import ReplyTagFilter
from autobot.config.store import CFG
from autobot.conversation.clauses import ClauseChunker, split_into_speakable_clauses
from autobot.core.env import load_env
from autobot.core.secrets import get_secret

REQUEST_TIMEOUT_SECONDS = 30
STREAM_TIMEOUT = (5, 20)  # (kết nối, chờ giữa 2 mẩu) giây
SLOW_FIRST_TEXT_SECONDS = 4.0  # chữ đầu chậm hơn mức này -> ghi X-Correlation-Id để đội DxAI tra (thường 1.7-2.6s)


def get_dxai_api_key() -> str:
    """Khóa nhập trên Dashboard, không có thì đọc nóng DXAI_API_KEY từ .env (rỗng = không dùng DxAI)."""
    load_env()
    return get_secret("DXAI_API_KEY")


def _settings() -> Dict[str, str]:
    return {
        "base_url": str(CFG["dxai_base_url"]).strip().rstrip("/"),
        "tenant": str(CFG["dxai_tenant"]).strip(),
        "agent": str(CFG["dxai_agent_code"]).strip(),
    }


class _StreamUnsupported(Exception):
    """Máy chủ DxAI chưa có endpoint stream"""


class DxAIChatTurn:
    """Ngữ cảnh nằm trong session_state["dxai_messages"] (gắn theo thiết bị), cùng giao diện với GeminiChatTurn.
    stream_clauses() có thể bị hủy giữa chừng (timeout) -> phần đã nói vẫn giữ trong reply_texts để lưu ngữ cảnh."""

    def __init__(self, api_key: str, session_state: Dict[str, Any], user_text: str, hint: str = "",
                 speaker: str = "") -> None:
        """hint: ghi chú hệ thống chỉ gửi kèm lượt này; ngữ cảnh lưu lại chỉ giữ câu nói gốc (prompt gọn, không lẫn người cũ)
        speaker: nhãn người nói (conversation/speaker_track.label) gắn trước câu nói, cả trong ngữ cảnh lưu lại"""
        self.api_key = api_key
        self.cfg = _settings()
        self.history: List[Dict[str, str]] = session_state.setdefault("dxai_messages", [])
        self.session_id = session_state.setdefault("dxai_session_id", str(uuid.uuid4()))
        self.user_text = f"[{speaker}] {user_text}" if speaker else user_text
        self.prompt_text = f"{hint}\n{self.user_text}" if hint else self.user_text
        self.tag_filter = ReplyTagFilter()
        self.reply_texts: List[str] = []
        self.t0 = time.perf_counter()
        self.elapsed = 0.0
        self.first_text: Optional[float] = None
        self.chunks = 0
        self.streamed = True
        self.model_start: Optional[float] = None  # lúc DxAI bắt đầu chạy model (ai.node Running); chậm = nghẽn phía nền tảng
        self.correlation_id = ""                  # X-Correlation-Id: gửi đội DxAI tra log khi lượt chậm
        self._stop = threading.Event()

    def _request(self, path: str, **kw: Any) -> requests.Response:
        return requests.post(
            f"{self.cfg['base_url']}/api/v1/aiPlayground/{path}",
            headers={
                "X-API-KEY": self.api_key,
                "X-Tenant-Id": self.cfg["tenant"],
                "Content-Type": "application/json; charset=utf-8",
                **kw.pop("headers", {}),
            },
            json={
                "sessionId": self.session_id,
                "agentCode": self.cfg["agent"],
                "messages": [*self.history, {"role": "user", "content": self.prompt_text}],
            },
            **kw,
        )

    def _call(self) -> str:
        resp = self._request("chat", timeout=REQUEST_TIMEOUT_SECONDS)
        resp.raise_for_status()
        data = resp.json()
        return (data.get("content") or data.get("message") or "").strip()

    def _read_stream(self, push: Callable[[Tuple[str, Any]], None]) -> None:
        """Chạy trong thread: đọc SSE, đẩy ("delta", chữ) / ("done", toàn văn) / ("error", lỗi) / ("end", None)."""
        try:
            with self._request("chat/stream", headers={"Accept": "text/event-stream"},
                               timeout=STREAM_TIMEOUT, stream=True) as resp:
                if resp.status_code in (404, 405):
                    raise _StreamUnsupported()
                resp.raise_for_status()
                self.correlation_id = resp.headers.get("X-Correlation-Id", "")
                event, data_lines = "", []
                for raw in resp.iter_lines(decode_unicode=False):
                    if self._stop.is_set():
                        return
                    line = raw.decode("utf-8", "replace")
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
                    elif not line and data_lines:
                        self._dispatch(event, "\n".join(data_lines), push)
                        event, data_lines = "", []
                if data_lines:
                    self._dispatch(event, "\n".join(data_lines), push)
        except Exception as e:
            push(("error", e))
        finally:
            push(("end", None))

    @staticmethod
    def _dispatch(event: str, data: str, push: Callable[[Tuple[str, Any]], None]) -> None:
        try:
            obj = json.loads(data)
        except ValueError:
            obj = {}
        if not isinstance(obj, dict):
            obj = {}
        if event == "ai.token":
            if obj.get("delta"):
                push(("delta", obj["delta"]))
        elif event == "ai.node" and obj.get("status") == "Running":
            push(("running", None))
        elif event == "done":
            push(("done", obj.get("content") or obj.get("message") or ""))
        elif "error" in event.lower() or obj.get("status") == "Failed" or obj.get("errorMessages"):
            msg = obj.get("errorMessages") or obj.get("message") or obj.get("error") or data[:200]
            raise RuntimeError(f"DxAI stream lỗi ({event or 'không rõ'}): {msg}")

    async def _emit_text(self, chunker: ClauseChunker, piece: str, emit: Callable[[str], Awaitable[None]]) -> None:
        piece = self.tag_filter.feed(piece)  # thẻ [[...]] không đọc ra loa
        if not piece:
            return
        self.chunks += 1
        if self.first_text is None:
            self.first_text = time.perf_counter() - self.t0
        for clause in chunker.feed(piece):
            self.reply_texts.append(clause)
            await emit(clause)

    async def stream_clauses(self, emit: Callable[[str], Awaitable[None]]) -> None:
        loop = asyncio.get_running_loop()
        queue: "asyncio.Queue[Tuple[str, Any]]" = asyncio.Queue()

        def push(item: Tuple[str, Any]) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:  # event loop đã đóng (tắt server giữa lượt)
                pass

        threading.Thread(target=self._read_stream, args=(push,), daemon=True, name="dxai-stream").start()

        chunker = ClauseChunker()
        got_delta = False
        try:
            while True:
                kind, value = await queue.get()
                if kind == "running":
                    if self.model_start is None:
                        self.model_start = time.perf_counter() - self.t0
                elif kind == "delta":
                    got_delta = True
                    await self._emit_text(chunker, value, emit)
                elif kind == "done":
                    if not got_delta and value:  # agent không stream token (VD chỉ gọi tool) -> đọc toàn văn
                        await self._emit_text(chunker, value, emit)
                elif kind == "error":
                    if isinstance(value, _StreamUnsupported) and not got_delta:
                        await self._fallback_whole(emit)
                        return
                    raise value
                elif kind == "end":
                    break
        finally:
            self._stop.set()  # bị hủy (timeout) -> thread tự dừng đọc ở dòng kế tiếp
            self.elapsed = time.perf_counter() - self.t0

        chunker.feed(self.tag_filter.flush())
        rest = chunker.flush()
        if rest:
            self.reply_texts.append(rest)
            await emit(rest)

    async def _fallback_whole(self, emit: Callable[[str], Awaitable[None]]) -> None:
        """Máy chủ DxAI cũ chưa có /chat/stream: chờ trả nguyên câu rồi mới cắt mệnh đề"""
        self.streamed = False
        raw = await asyncio.to_thread(self._call)
        text = (self.tag_filter.feed(raw) + self.tag_filter.flush()).strip()
        self.elapsed = time.perf_counter() - self.t0
        for clause in split_into_speakable_clauses(text):
            self.reply_texts.append(clause)
            await emit(clause)

    def describe(self) -> str:
        ft, ms = self.first_text, self.model_start
        if self.streamed:
            mode = "stream, "
            if ms is not None:
                mode += f"bắt đầu chạy model sau {ms:.2f}s, "
            if ft is not None:
                mode += f"chữ đầu sau {ft:.2f}s, {self.chunks} mẩu, "
        else:
            mode = "không stream, "
        slow = (ft or self.elapsed) >= SLOW_FIRST_TEXT_SECONDS
        note = f" | ⚠️ chậm" + (f" - X-Correlation-Id {self.correlation_id}" if self.correlation_id else "") if slow else ""
        return (
            f"DxAI agent {self.cfg['agent']} @ {self.cfg['base_url']}: {mode}xong sau {self.elapsed:.2f}s | "
            f"Ngữ cảnh: {len(self.history) // 2} lượt trước{note}"
        )

    def save_to_history(self) -> None:
        if not self.reply_texts:
            return
        self.history.append({"role": "user", "content": self.user_text})
        self.history.append({"role": "assistant", "content": " ".join(self.reply_texts)})
        max_items = int(CFG["history_turns"]) * 2  # mỗi lượt = 1 câu hỏi + 1 câu trả lời
        if len(self.history) > max_items:
            del self.history[: len(self.history) - max_items]
