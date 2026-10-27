"""app/rag/chunker.py — 文档分块策略。

支持多种分块策略：固定长度、语义分块、递归分块、Markdown 感知分块。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional


@dataclass
class Chunk:
    """文本块。"""
    text: str  # 块文本
    start: int  # 起始位置
    end: int  # 结束位置
    metadata: dict = None  # 元数据（标题、章节等）

    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}


class BaseChunker:
    """分块器基类。"""

    def chunk(self, text: str, **kwargs) -> List[Chunk]:
        """将文本分块。"""
        raise NotImplementedError


class FixedLengthChunker(BaseChunker):
    """固定长度分块。

    按固定字符数分块，支持重叠。
    """

    def __init__(self, chunk_size: int = 512, overlap: int = 50):
        """初始化固定长度分块器。

        Args:
            chunk_size: 每块的字符数
            overlap: 相邻块的重叠字符数
        """
        if chunk_size <= 0:
            raise ValueError("chunk_size 必须大于 0")
        self.chunk_size = chunk_size
        if overlap < 0 or overlap >= chunk_size:
            raise ValueError("overlap 必须满足 0 <= overlap < chunk_size")
        self.overlap = overlap

    def chunk(self, text: str, **kwargs) -> List[Chunk]:
        """固定长度分块。"""
        if not text:
            return []

        chunks = []
        start = 0
        while start < len(text):
            end = min(start + self.chunk_size, len(text))
            chunk_text = text[start:end]
            chunks.append(Chunk(text=chunk_text, start=start, end=end))
            if end >= len(text):
                break
            start = end - self.overlap
        return chunks


class RecursiveChunker(BaseChunker):
    """递归分块。

    优先按段落分割，段落太大则按句子分割，句子太大则按字符分割。
    """

    def __init__(self, chunk_size: int = 512, separators: Optional[List[str]] = None):
        """初始化递归分块器。

        Args:
            chunk_size: 每块的最大字符数
            separators: 分隔符列表（按优先级排序）
        """
        if chunk_size <= 0:
            raise ValueError("chunk_size 必须大于 0")
        self.chunk_size = chunk_size
        self.separators = separators or ["\n\n", "\n", "。", "！", "？", ".", "!", "?", " ", ""]

    def chunk(self, text: str, **kwargs) -> List[Chunk]:
        """递归分块。"""
        if not text:
            return []
        return self._split_text(text, 0)

    def _split_text(self, text: str, start: int, separator_idx: int = 0) -> List[Chunk]:
        """递归分割文本。"""
        if len(text) <= self.chunk_size:
            return [Chunk(text=text, start=start, end=start + len(text))]

        if separator_idx >= len(self.separators):
            # 所有分隔符都用完了，按固定长度分割
            chunker = FixedLengthChunker(chunk_size=self.chunk_size, overlap=0)
            return chunker.chunk(text)

        separator = self.separators[separator_idx]
        if not separator:
            # 空分隔符，按字符分割
            chunker = FixedLengthChunker(chunk_size=self.chunk_size, overlap=0)
            return chunker.chunk(text)

        # 按分隔符分割
        parts = text.split(separator)
        chunks = []
        current_chunk = ""
        current_start = start

        for part in parts:
            if not part:
                continue
            part_with_sep = part + separator
            if len(current_chunk) + len(part_with_sep) > self.chunk_size and current_chunk:
                # 当前块已满，保存并开始新块
                chunks.append(Chunk(
                    text=current_chunk,
                    start=current_start,
                    end=current_start + len(current_chunk),
                ))
                current_chunk = part_with_sep
                current_start = start + text.find(part, current_start - start)
            else:
                current_chunk += part_with_sep

        # 保存最后一块
        if current_chunk:
            chunks.append(Chunk(
                text=current_chunk,
                start=current_start,
                end=current_start + len(current_chunk),
            ))

        # 检查是否有块超过限制，如果有则递归分割
        result = []
        for chunk in chunks:
            if len(chunk.text) > self.chunk_size:
                result.extend(self._split_text(
                    chunk.text, chunk.start, separator_idx + 1
                ))
            else:
                result.append(chunk)

        return result


class MarkdownChunker(BaseChunker):
    """Markdown 感知分块。

    按 Markdown 标题分割，保留标题层级信息。
    """

    HEADER_RE = re.compile(r'^(#{1,6})\s+(.+)$', re.MULTILINE)

    def __init__(self, chunk_size: int = 512):
        """初始化 Markdown 分块器。

        Args:
            chunk_size: 每块的最大字符数
        """
        if chunk_size <= 0:
            raise ValueError("chunk_size 必须大于 0")
        self.chunk_size = chunk_size

    def chunk(self, text: str, **kwargs) -> List[Chunk]:
        """Markdown 感知分块。"""
        if not text:
            return []

        # 找到所有标题
        headers = list(self.HEADER_RE.finditer(text))
        if not headers:
            # 没有标题，使用递归分块
            return RecursiveChunker(chunk_size=self.chunk_size).chunk(text)

        chunks = []
        for i, header in enumerate(headers):
            level = len(header.group(1))
            title = header.group(2).strip()
            start = header.start()
            end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
            section_text = text[start:end]

            if len(section_text) <= self.chunk_size:
                chunks.append(Chunk(
                    text=section_text,
                    start=start,
                    end=end,
                    metadata={"title": title, "level": level},
                ))
            else:
                # 章节太大，递归分块
                sub_chunks = RecursiveChunker(chunk_size=self.chunk_size).chunk(section_text)
                for chunk in sub_chunks:
                    chunk.metadata["title"] = title
                    chunk.metadata["level"] = level
                    chunk.start += start
                    chunk.end += start
                    chunks.append(chunk)

        return chunks


class SemanticChunker(BaseChunker):
    """语义分块（基于嵌入相似度）。

    按句子分割，然后根据相邻句子的嵌入相似度决定是否合并。
    需要嵌入模型支持。
    """

    def __init__(self, chunk_size: int = 512, embedder=None, threshold: float = 0.75):
        """初始化语义分块器。

        Args:
            chunk_size: 每块的最大字符数
            embedder: 嵌入模型（需要有 embed 方法）
            threshold: 相似度阈值（低于此值则分割）
        """
        if chunk_size <= 0:
            raise ValueError("chunk_size 必须大于 0")
        self.chunk_size = chunk_size
        self.embedder = embedder
        self.threshold = threshold

    def chunk(self, text: str, **kwargs) -> List[Chunk]:
        """语义分块。"""
        if not text:
            return []

        # 按句子分割
        sentences = re.split(r'(?<=[。！？.!?])\s*', text)
        sentences = [s for s in sentences if s.strip()]

        if not sentences:
            return [Chunk(text=text, start=0, end=len(text))]

        if self.embedder is None:
            # 没有嵌入模型，退化为递归分块
            return RecursiveChunker(chunk_size=self.chunk_size).chunk(text)

        # 计算句子嵌入
        embeddings = self.embedder.embed(sentences)

        # 根据相似度分块
        chunks = []
        current_chunk = sentences[0]
        current_start = 0
        pos = len(sentences[0])

        for i in range(1, len(sentences)):
            # 计算与当前块的相似度
            similarity = self._cosine_similarity(embeddings[i - 1], embeddings[i])

            if similarity < self.threshold or len(current_chunk) + len(sentences[i]) > self.chunk_size:
                # 相似度低或块已满，分割
                chunks.append(Chunk(
                    text=current_chunk,
                    start=current_start,
                    end=current_start + len(current_chunk),
                ))
                current_chunk = sentences[i]
                current_start = pos
            else:
                current_chunk += sentences[i]
            pos += len(sentences[i])

        # 保存最后一块
        if current_chunk:
            chunks.append(Chunk(
                text=current_chunk,
                start=current_start,
                end=current_start + len(current_chunk),
            ))

        return chunks

    @staticmethod
    def _cosine_similarity(v1, v2) -> float:
        """计算余弦相似度。"""
        import numpy as np
        dot = np.dot(v1, v2)
        norm1 = np.linalg.norm(v1)
        norm2 = np.linalg.norm(v2)
        if norm1 == 0 or norm2 == 0:
            return 0.0
        return dot / (norm1 * norm2)


# ============================================================================
# 分块器工厂
# ============================================================================

def create_chunker(
    strategy: str = "recursive",
    chunk_size: int = 512,
    **kwargs,
) -> BaseChunker:
    """创建分块器（工厂函数）。

    Args:
        strategy: 分块策略（fixed/recursive/markdown/semantic）
        chunk_size: 每块的最大字符数
        **kwargs: 额外参数

    Returns:
        分块器实例
    """
    strategy = strategy.lower()
    if strategy == "fixed":
        return FixedLengthChunker(chunk_size=chunk_size, **kwargs)
    elif strategy == "recursive":
        return RecursiveChunker(chunk_size=chunk_size, **kwargs)
    elif strategy == "markdown":
        return MarkdownChunker(chunk_size=chunk_size)
    elif strategy == "semantic":
        return SemanticChunker(chunk_size=chunk_size, **kwargs)
    else:
        raise ValueError(f"unknown chunker strategy: {strategy}")
