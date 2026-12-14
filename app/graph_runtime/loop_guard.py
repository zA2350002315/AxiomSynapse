"""graph_runtime/loop_guard.py — 循环防护与语义相似度检测。"""
from __future__ import annotations

import json
import re
from typing import Any

RETRIEVAL_MAX = 0          # 0 表示不按检索总次数限制工具可用性
RETRIEVAL_COUNT = "_retrieval_uses"   # scratchpad 跨轮累计键
RETRIEVAL_HINTED = "_retrieval_hinted"  # 本轮是否已注入收敛提示（只注入一次）
RETRIEVAL_TOOLS = {  # 显式名单（优先于名称前缀特征，防误伤）
    "search_models", "search_templates",
}

def is_retrieval_tool(name: str) -> bool:
    """判断工具是否为"检索/查询类"（连续多次会换词空转的元凶）。"""
    if name in RETRIEVAL_TOOLS:
        return True
    return (name.startswith(("search_", "fetch_", "query_", "lookup_", "find_"))
            or (name.startswith("list_") and not name.startswith("list_allowed")))

def args_key(args: Any) -> str:
    """工具参数归一化指纹：用于检测『完全相同参数的重复调用』（死循环特征）。"""
    try:
        key = json.dumps(args, sort_keys=True, ensure_ascii=False)
    except Exception:  # noqa: BLE001 - 不可序列化则退化为 repr
        key = repr(args)
    return key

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
