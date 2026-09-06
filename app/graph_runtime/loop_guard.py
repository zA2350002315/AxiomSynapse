"""graph_runtime/loop_guard.py — 循环防护与语义相似度检测。

包含：
- 检索收敛（换词检索死循环检测）
- 参数指纹（完全相同参数的重复调用检测）
- 语义循环检测（同工具+近义词改写的重复调用，词袋+Jaccard）
"""
from __future__ import annotations

import json
import re
from typing import Any

# ---- 检索收敛（治本：换词检索死循环）----
# 检索类工具在跨轮"换近义词反复查询"时极易被当成新探索，
# 让 LLM 陷入"已检索 N 次仍觉得不够"的循环（2026-09-03 实测：search_models
# 换词 7 次）。识别用「名称特征 + 显式名单」双保险，
# 累计达阈值后（a）从 tools 摘除阻止再调，（b）注入"已检索 N 次，直接执行/结题"。
RETRIEVAL_MAX = 3          # 检索类累计上限（业界检索类普遍封顶 3 次）
RETRIEVAL_COUNT = "_retrieval_uses"   # scratchpad 跨轮累计键
RETRIEVAL_HINTED = "_retrieval_hinted"  # 本轮是否已注入收敛提示（只注入一次）
RETRIEVAL_TOOLS = {  # 显式名单（优先于名称前缀特征，防误伤）
    "search_models", "search_templates",
}


def is_retrieval_tool(name: str) -> bool:
    """判断工具是否为"检索/查询类"（连续多次会换词空转的元凶）。

    名称特征覆盖 search/fetch/query/lookup/find/list 开头；显式名单兜底。
    """
    if name in RETRIEVAL_TOOLS:
        return True
    return (name.startswith(("search_", "fetch_", "query_", "lookup_", "find_"))
            or (name.startswith("list_") and not name.startswith("list_allowed")))


def args_key(args: Any) -> str:
    """工具参数归一化指纹：用于检测『完全相同参数的重复调用』（死循环特征）。

    同工具 + 同参数反复调用却期待不同结果 = 原地打转；与『不同参数多次调用同工具』
    （如批量写不同文件）明确区分，避免误伤正常多步推进。
    """
    try:
        key = json.dumps(args, sort_keys=True, ensure_ascii=False)
    except Exception:  # noqa: BLE001 - 不可序列化则退化为 repr
        key = repr(args)
    return key[:240]


# 语义循环检测：识别『同工具 + 换用近义词/等价改写的重复调用』——既有的 args_key
# 只拦『完全相同参数』(==)，而弱模型常换词空转（同一检索意图换 7 种说法、反复改
# 同一文件的不同措辞），此乃 OpenHands StuckDetector / LoopGuard 治的『语义重复』。
# 用轻量字符级词袋 + Jaccard 相似度（零依赖、零嵌入成本），对最近 N 次同工具调用
# 的参数归一化后比对，命中达阈值即视为语义循环（软提示 + 达阈值硬锁）。
SEM_SIM_WINDOW = 6        # 回溯最近同工具调用条数
SEM_SIM_FLOOR = 0.62      # Jaccard 下限：≥ 此值视为语义相近（漏检 < 误伤优先）
SEM_LOCK_N = 5            # 语义相近累计达 N 次即硬锁工具


def token_sig(text: str) -> frozenset:
    """参数文本的词袋指纹：剥离 JSON 噪音/数字/单字，保留中英文语义词。"""
    return frozenset(re.findall(r"[A-Za-z]{2,}|[\u4e00-\u9fff]{2,}", text.lower()))


def jaccard(a: frozenset, b: frozenset) -> float:
    """集合 Jaccard 相似度（0-1）；空集任一侧视为不相似(0)。"""
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0
