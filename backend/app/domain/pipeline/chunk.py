"""文本分块（docs/03-模块/搜索管线.md §7）。

块大小 300~600 字（默认 450），重叠 50~100 字（默认 75）；优先在段落/标点边界切分，
并保留源文偏移 `position` 供引用定位。
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel

from app.config import get_config

# 可接受的切分边界（句末/换行）
_BOUNDARY_CHARS = set("。！？!?；;\n")


class Chunk(BaseModel):
    """搜索管线分块（字段对齐 docs/01-产品/术语表.md §4.10）。"""

    chunk_id: str
    source_id: int
    text: str
    position: tuple[int, int]
    token_count: int = 0


class ChunkService:
    def __init__(
        self,
        *,
        chunk_size: int | None = None,
        overlap: int | None = None,
        size_min: int | None = None,
        size_max: int | None = None,
    ) -> None:
        cfg = get_config()
        self.chunk_size = chunk_size or cfg.get_int("search.chunk.size", 450)
        self.overlap = overlap or cfg.get_int("search.chunk.overlap", 75)
        self.size_min = size_min or cfg.get_int("search.chunk.size_min", 300)
        self.size_max = size_max or cfg.get_int("search.chunk.size_max", 600)
        # 规范化到文档允许区间
        self.chunk_size = min(max(self.chunk_size, self.size_min), self.size_max)
        self.overlap = min(max(self.overlap, 0), max(self.chunk_size - 1, 0))

    def chunk(
        self,
        text: str,
        *,
        source_id: int = 0,
        chunk_size: int | None = None,
        overlap: int | None = None,
    ) -> list[Chunk]:
        """按边界切分文本，返回带偏移的分块列表。"""
        if not text:
            return []
        size = chunk_size or self.chunk_size
        step_overlap = self.overlap if overlap is None else max(0, min(overlap, size - 1))
        length = len(text)

        chunks: list[Chunk] = []
        start = 0
        while start < length:
            end = min(start + size, length)
            if end < length:
                end = self._find_boundary(text, start, end)
            piece = text[start:end].strip()
            if piece:
                chunks.append(
                    Chunk(
                        chunk_id=uuid.uuid4().hex,
                        source_id=source_id,
                        text=piece,
                        position=(start, end),
                        token_count=len(piece),
                    )
                )
            if end >= length:
                break
            start = max(end - step_overlap, start + 1)
        return chunks

    def _find_boundary(self, text: str, start: int, end: int) -> int:
        """在 [start+size_min, end] 内向前寻找最近的句末/换行。"""
        floor = min(start + self.size_min, end)
        for pos in range(end, floor, -1):
            if text[pos - 1] in _BOUNDARY_CHARS:
                return pos
        return end
