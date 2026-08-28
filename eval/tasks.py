"""eval 基准任务集 —— 可自动判定的真实 LLM 评估任务。

每个任务 {id, name, prompt, check}：
- prompt 驱动 agent 完成（走生产路径：工具/技能/HITL 审批）
- check(reply) -> bool 自动判定成败（关键词/正则，大小写不敏感）

覆盖维度：知识问答 / 数学 / 工具调用（http_get、code_exec）/ 技能系统 / 逻辑 / 多步组合。
任务刻意避开生图（贵）与外部网络依赖（内网环境），保证可重复。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Callable, Dict, List

Grader = Callable[[str], bool]


def _norm(text: str) -> str:
    # NFKC：全角/下标兼容字符归一（₂→2、Ａ→A 等）；再去空格与间隔号
    return unicodedata.normalize("NFKC", text or "").lower().replace(" ", "").replace("\u00b7", "")


def contain(*keywords: str) -> Grader:
    """回复包含任一关键词即通过（忽略大小写与空格）。"""
    kws = [_norm(k) for k in keywords]

    def _check(reply: str) -> bool:
        r = _norm(reply)
        return any(k in r for k in kws if k)

    return _check


def regex(pattern: str) -> Grader:
    """回复匹配正则即通过（忽略大小写）。"""
    rx = re.compile(pattern, re.IGNORECASE)

    def _check(reply: str) -> bool:
        return bool(rx.search(reply or ""))

    return _check


EVAL_TASKS: List[Dict[str, object]] = [
    {
        "id": "qa-capital",
        "name": "常识·首都",
        "prompt": "用一句话回答：中国的首都是哪座城市？",
        "check": contain("北京"),
    },
    {
        "id": "qa-everest",
        "name": "常识·最高峰",
        "prompt": "用一句话回答：世界上最高的山峰是哪座？",
        "check": contain("珠穆朗玛", "珠峰", "8848"),
    },
    {
        "id": "qa-water",
        "name": "常识·化学式",
        "prompt": "水的化学式是什么？",
        "check": contain("h2o"),
    },
    {
        "id": "math-mult",
        "name": "数学·乘法",
        "prompt": "17 × 23 等于多少？只回答数字。",
        "check": contain("391"),
    },
    {
        "id": "math-percent",
        "name": "数学·百分比",
        "prompt": "120 的 15% 是多少？只回答数字。",
        "check": contain("18"),
    },
    {
        "id": "math-power",
        "name": "数学·幂（code_exec）",
        "prompt": "用 code_exec 工具计算 2 的 10 次方，告诉我结果（只回答数字）。",
        "check": contain("1024"),
    },
    {
        "id": "tool-http",
        "name": "工具·HTTP",
        "prompt": "用 http_get 工具请求 http://127.0.0.1:8765/api/models，然后告诉我返回里包含哪些模型名。",
        "check": contain("deepseek"),
    },
    {
        "id": "skill-meeting",
        "name": "技能·会议纪要",
        "prompt": "技能库里有会议纪要技能，先用 find_skill 检索、再用 load_skill 加载它，然后严格按技能模板把这段会议整理成纪要："
                "『王工负责登录接口联调本周完成；小张负责前端页面；周五出测试报告；下周二上线』。",
        "check": contain("行动项"),
    },
    {
        "id": "logic-reverse",
        "name": "逻辑·字符串反转",
        "prompt": "把字符串 'synapse' 倒过来写，只输出结果。",
        "check": contain("espanys"),
    },
    {
        "id": "multi-combo",
        "name": "组合·多步计算",
        "prompt": "先算 6 × 7，再算 9 × 9，把两个结果相加，告诉我最终答案（只回答数字）。",
        "check": contain("123"),
    },
]


def get_task(task_id: str) -> Dict[str, object]:
    for t in EVAL_TASKS:
        if t["id"] == task_id:
            return t
    raise KeyError(task_id)
