"""1 lượt hội thoại với Gemini: stream câu trả lời, cắt thành mệnh đề đọc được ngay, lưu lại ngữ cảnh."""
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from autobot.ai.gemini_client import get_gemini_client
from autobot.ai.reply_tags import ReplyTagFilter
from autobot.config.store import CFG
from autobot.conversation.clauses import ClauseChunker


class GeminiChatTurn:
    """
    Ngữ cảnh hội thoại nằm trong session_state["gemini_contents"] (gắn theo thiết bị).
    stream_clauses() có thể bị hủy giữa chừng (timeout) -> phần đã nói vẫn giữ trong reply_texts để lưu ngữ cảnh.
    """

    def __init__(self, api_key: str, session_state: Dict[str, Any], user_text: str, hint: str = "",
                 speaker: str = "") -> None:
        """hint: ghi chú hệ thống chỉ gửi kèm lượt này; ngữ cảnh lưu lại chỉ giữ câu nói gốc
        speaker: nhãn người nói (conversation/speaker_track.label) gắn trước câu nói, cả trong ngữ cảnh lưu lại"""
        from google.genai import types

        self._types = types
        self.api_key = api_key
        self.history: List[Any] = session_state.setdefault("gemini_contents", [])
        user_text = f"[{speaker}] {user_text}" if speaker else user_text
        self.user_content = types.Content(role="user", parts=[types.Part(text=user_text)])
        prompt = f"{hint}\n{user_text}" if hint else user_text
        self.prompt_content = types.Content(role="user", parts=[types.Part(text=prompt)])
        self.tag_filter = ReplyTagFilter()
        self.reply_texts: List[str] = []
        self.first_text: Optional[float] = None
        self.chunks = 0
        self.t0 = time.perf_counter()

    async def stream_clauses(self, emit: Callable[[str], Awaitable[None]]) -> None:
        types = self._types
        client = get_gemini_client(self.api_key)
        config = types.GenerateContentConfig(
            system_instruction=CFG["system_instruction"],
            thinking_config=types.ThinkingConfig(thinking_level=CFG["gemini_thinking"]),
        )
        stream = await client.aio.models.generate_content_stream(
            model=CFG["gemini_model"], contents=[*self.history, self.prompt_content], config=config,
        )
        chunker = ClauseChunker()
        async for chunk in stream:
            piece = ""
            for cand in chunk.candidates or []:
                for part in (cand.content.parts if cand.content else None) or []:
                    if part.text and not part.thought:
                        piece += part.text
            piece = self.tag_filter.feed(piece)  # thẻ [[...]] không đọc ra loa
            if not piece:
                continue
            self.chunks += 1
            if self.first_text is None:
                self.first_text = time.perf_counter() - self.t0
            for clause in chunker.feed(piece):
                self.reply_texts.append(clause)
                await emit(clause)
        chunker.feed(self.tag_filter.flush())
        rest = chunker.flush()
        if rest:
            self.reply_texts.append(rest)
            await emit(rest)

    def describe(self) -> str:
        ft = self.first_text
        return (
            f"{CFG['gemini_model']} (suy nghĩ: {CFG['gemini_thinking']}): chữ đầu sau "
            f"{(f'{ft:.2f}s' if ft is not None else '-')}, xong sau {time.perf_counter() - self.t0:.2f}s, "
            f"{self.chunks} mẩu | Ngữ cảnh: {len(self.history) // 2} lượt trước"
        )

    def save_to_history(self) -> None:
        """Lưu lượt này vào ngữ cảnh (kể cả khi bị cắt giữa chừng, giữ phần AI đã nói) và cắt bớt lượt cũ"""
        if not self.reply_texts:
            return
        types = self._types
        self.history.append(self.user_content)
        self.history.append(types.Content(role="model", parts=[types.Part(text=" ".join(self.reply_texts))]))
        max_items = int(CFG["history_turns"]) * 2
        if len(self.history) > max_items:
            del self.history[: len(self.history) - max_items]
