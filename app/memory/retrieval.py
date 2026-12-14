"""轻量检索底座：分词 + 关键词覆盖率计分（零依赖；语义向量检索留接口不接）。"""
import re

from typing import Set

_ASCII_WORD_RE = re.compile(r"[a-zA-Z0-9_]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

def tokenize(text: str) -> Set[str]:
    """切词：ASCII 词（≥2 字符）+ CJK 相邻 2-gram。"""
    if not text:
        return set()
    tokens: Set[str] = set()
    for w in _ASCII_WORD_RE.findall(text):
        tokens.add(w.lower())
    cjk = _CJK_RE.findall(text)
    for i in range(len(cjk) - 1):
        tokens.add(cjk[i] + cjk[i + 1])
    return tokens

def relevance(query: str, content: str) -> float:
    """查询词项覆盖率：|query∩content| / |query| ∈ [0, 1]。"""
    q = tokenize(query)
    if not q:
        return 0.0
    c = tokenize(content)
    if not c:
        return 0.0
    return len(q & c) / len(q)

