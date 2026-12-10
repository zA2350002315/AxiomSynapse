"""轻量检索底座：分词 + 关键词覆盖率计分（零依赖；语义向量检索留接口不接）。

设计不变量（上下文注入管道的基石，见 app/injection.py）：

- ``relevance()`` 返回查询词项在候选内容中的覆盖率（0~1）。
- 调用方对 rel<=0 的候选必须选择"不注入"，**禁止**按 score 兜底硬塞——
  相关性缺失的记忆注入即噪音（实测："7*6 等于几"被注入 grep 捷径、旧任务
  约束通过常驻广播绑架新请求，均为无相关性注入的直接后果）。
- 语义向量检索（ChromaDB 等）维持"先不管"：本模块作为唯一检索接口，
  未来接向量库时只替换 ``relevance`` 实现，调用方零改动。
"""
import re

from typing import Set

_ASCII_WORD_RE = re.compile(r"[a-zA-Z0-9_]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def tokenize(text: str) -> Set[str]:
    """切词：ASCII 词（≥2 字符）+ CJK 相邻 2-gram。

    CJK 用 2-gram 而非单字（单字太泛）或整词（无分词器）：如"打开小红书"
    → {打开, 开小, 小红, 红书}；与内容 2-gram 求交即可稳健命中关键词。
    """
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
    """查询词项覆盖率：|query∩content| / |query| ∈ [0, 1]。

    查询或内容无有效词项时返回 0（调用方应视为"不相关"）。
    """
    q = tokenize(query)
    if not q:
        return 0.0
    c = tokenize(content)
    if not c:
        return 0.0
    return len(q & c) / len(q)


