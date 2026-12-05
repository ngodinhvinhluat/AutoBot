"""Chia nhỏ câu trả lời thành mệnh đề (clause chunking) để đọc cuốn chiếu: AI stream tới đâu, đọc tới đó."""
import re
from typing import List, Optional

# Dấu hai chấm tính như dấu phẩy, chỉ khi có khoảng trắng phía sau ("nghe nha: ..."), không cắt giờ "14:30"
CLAUSE_SPLIT_PATTERN = re.compile(r"([.!?;\n]+|[,:]\s+)")
# Mệnh đề đầu không có dấu ngắt nào thì cắt sau chừng này chữ (~55 ký tự). Chỉ là lưới an toàn: tiếng Việt mỗi âm tiết
# là 1 chữ, cắt sớm (8 chữ) dễ tách đôi cụm từ ("giữa | chừng") và giọng đọc hạ giọng sai chỗ
FIRST_MAX_WORDS = 14


def split_into_speakable_clauses(text: str, min_chars: int = 16) -> List[str]:
    """Tách văn bản thành các mệnh đề ngắn theo dấu câu để đọc cuốn chiếu từng phần"""
    parts = CLAUSE_SPLIT_PATTERN.split(text)
    clauses: List[str] = []
    current = ""
    for part in parts:
        current += part
        if CLAUSE_SPLIT_PATTERN.fullmatch(part) and len(current.strip()) >= min_chars:
            clauses.append(current.strip())
            current = ""
    if current.strip():
        if clauses and len(current.strip()) < 8:
            clauses[-1] = f"{clauses[-1]} {current.strip()}"
        else:
            clauses.append(current.strip())
    return [c for c in clauses if c]


def extract_ready_clause(buffer: str, first: bool = False, max_chars: int = 0) -> tuple[Optional[str], str]:
    """
    Kiểm tra bộ đệm văn bản đang stream từ Gemini:
    - Gặp dấu kết câu (. ! ? ; \\n) và độ dài >= 10 ký tự -> tách ngay để đọc luôn.
    - Gặp dấu phẩy / hai chấm (", " ": ") và độ dài >= 22 ký tự -> tách ngay mệnh đề đầu để đọc trước.
    - first=True (mệnh đề ĐẦU của câu trả lời): ngưỡng thấp hơn (6 / 12 ký tự) để mệnh đề đầu ngắn,
      tổng hợp nhanh -> loa cất tiếng sớm; các mệnh đề sau tổng hợp song song trong lúc loa đang phát.
      Đủ FIRST_MAX_WORDS chữ mà chưa có dấu ngắt nào -> cắt ở khoảng trắng.
    - max_chars > 0: câu dài hơn mức này thì ưu tiên cắt ở dấu phẩy (gần max_chars nhất) để mệnh đề kế tiếp
      tổng hợp xong trước khi loa phát hết phần đã có (tránh khoảng lặng giữa câu). Không có dấu phẩy thì giữ cả câu.
    """
    min_strong, min_comma = (6, 12) if first else (10, 22)
    # Dấu ngắt câu mạnh đầu tiên đạt ngưỡng độ dài
    # Ngoặc đóng ngay sau dấu câu (Em đau chỗ nào?") đi theo mệnh đề trước, không lọt sang đầu mệnh đề sau
    # Dấu câu nằm đúng cuối bộ đệm thì chờ mẩu sau (có thể còn ngoặc đóng / dấu chấm đang tới); hết luồng thì flush() lấy nốt
    strong_end = next((m.end() for m in re.finditer(r"(?:[.!?;\n]+[\"'”’»)\]]*)+\s*", buffer)
                       if m.end() >= min_strong and m.end() < len(buffer)), None)
    if strong_end is not None and (not max_chars or strong_end <= max_chars):
        return buffer[:strong_end].strip(), buffer[strong_end:]

    # Câu chưa kết thúc (hoặc quá dài) -> cắt ở dấu phẩy
    commas = [m.end() for m in re.finditer(r"[,:]\s+", buffer)
              if m.end() >= min_comma and (strong_end is None or m.end() < strong_end)]
    if max_chars:
        within = [c for c in commas if c <= max_chars]
        cut = within[-1] if within else (commas[0] if commas else None)
    else:
        cut = commas[0] if commas else None
    if cut is not None:
        return buffer[:cut].strip(), buffer[cut:]
    if strong_end is not None:
        return buffer[:strong_end].strip(), buffer[strong_end:]
    # Mệnh đề đầu dài mà chưa có dấu ngắt nào -> cắt sau FIRST_MAX_WORDS chữ (chữ đã trọn, có khoảng trắng sau)
    # để loa không phải chờ tới dấu câu đầu tiên
    if first:
        words = list(re.finditer(r"\S+\s+", buffer))
        if len(words) >= FIRST_MAX_WORDS:
            cut = words[FIRST_MAX_WORDS - 1].end()
            return buffer[:cut].strip(), buffer[cut:]
    return None, buffer


class ClauseChunker:
    """Gom chữ AI stream tới từng mẩu, nhả ra mệnh đề đọc được ngay (dùng chung cho Gemini / DxAI)."""

    def __init__(self) -> None:
        self.buffer = ""
        self.count = 0
        self.spoken_chars = 0

    def feed(self, piece: str) -> List[str]:
        self.buffer += piece
        out: List[str] = []
        while True:
            # Mệnh đề sau dài tối đa ~bằng tổng phần đã nói (tối thiểu 40 ký tự): TTS tổng hợp nhanh hơn
            # thời gian thực một chút, nên mệnh đề kế tiếp kịp xong trước khi loa phát hết.
            started = self.count > 0
            clause, self.buffer = extract_ready_clause(
                self.buffer, first=not started, max_chars=max(40, self.spoken_chars) if started else 0,
            )
            if not clause:
                return out
            self.count += 1
            self.spoken_chars += len(clause)
            out.append(clause)

    def flush(self) -> Optional[str]:
        rest, self.buffer = self.buffer.strip(), ""
        return rest or None
