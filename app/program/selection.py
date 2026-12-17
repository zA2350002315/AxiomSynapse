"""Select relevant, non-duplicate program capabilities for the model prompt."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from app.memory.retrieval import relevance, tokenize

_MIN_RELEVANCE = 0.1
_MAX_CANDIDATES = 8
_MAX_PROMPT_BYTES = 8192
_FIELD_ALIASES = {
    "city": ("城市", "地点", "地方"),
    "location": ("地点", "位置", "地方"),
    "path": ("文件", "路径", "目标文件"),
    "input_path": ("输入文件", "源文件", "文件", "路径", "读取"),
    "output_path": ("输出文件", "目标文件", "保存", "写入", "报告", "路径"),
    "source": ("源文件", "输入文件", "来源", "文件"),
    "destination": ("目标文件", "输出文件", "保存", "路径"),
    "target": ("目标", "目标文件", "输出"),
    "file": ("文件", "路径"),
    "file_path": ("文件", "路径"),
    "dir": ("目录", "文件夹", "项目"),
    "directory": ("目录", "文件夹", "项目"),
    "folder": ("目录", "文件夹"),
    "workdir": ("工作目录", "目录", "项目"),
    "pattern": ("匹配", "模式", "搜索", "查找", "过滤"),
    "command": ("命令", "执行", "脚本"),
    "script": ("脚本", "代码"),
    "query": ("查询", "搜索", "检索", "关键词"),
    "q": ("查询", "搜索"),
    "keyword": ("关键词", "搜索"),
    "topic": ("主题", "话题", "标题"),
    "subject": ("主题", "标题"),
    "title": ("标题", "名称"),
    "url": ("链接", "网址", "网页"),
    "repo": ("仓库", "项目"),
    "project": ("项目", "工程"),
    "format": ("格式", "输出"),
    "date": ("日期", "时间"),
    "period": ("周期", "本周", "日报", "周报"),
    "lang": ("语言",),
    "language": ("语言",),
}

_SYNONYM_GROUPS = (
    ("报告", "报表", "汇报", "周报", "日报", "总结", "摘要"),
    ("分析", "梳理", "拆解", "诊断", "审查", "统计", "计算", "计数"),
    ("整理", "汇总", "归纳", "提取", "归档", "筛选", "过滤"),
    ("生成", "制作", "创建", "编写", "输出", "写入", "保存", "导出"),
    ("读取", "查看", "打开", "解析", "加载"),
    ("检查", "体检", "校验", "测试", "验证", "对比", "比较"),
    ("转换", "格式化", "重排", "清洗", "处理"),
    ("页面", "网页", "看板", "可视化", "应用"),
)

_REUSE_INTENT_RE = re.compile(
    r"复用|重跑|再来一次|再跑一遍|按上次|用上次|用之前|之前的程序|上次的(?:程序|流程|步骤|方法)|已有程序|现成程序|可用程序",
    re.IGNORECASE,
)

def _expand_synonyms(text: str) -> str:
    extras: List[str] = []
    for group in _SYNONYM_GROUPS:
        if any(term in text for term in group):
            extras.extend(group)
    return " ".join(extras)

def _schema_terms(schema: Any) -> List[str]:
    if not isinstance(schema, dict):
        return []
    terms = [str(schema.get("description", ""))]
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for name, field in properties.items():
            terms.append(str(name))
            terms.extend(_FIELD_ALIASES.get(str(name).lower(), ()))
            terms.extend(_schema_terms(field))
    return terms

def _candidate_text(program: Dict[str, Any]) -> str:
    base = " ".join([
        str(program.get("capability", "")),
        str(program.get("task_description", "")),
        " ".join(program.get("preconditions") or []),
        " ".join(program.get("outputs") or []),
        " ".join(program.get("match_keywords") or []),
        " ".join(_schema_terms(program.get("input_schema"))),
    ])
    synonyms = _expand_synonyms(base)
    return f"{base} {synonyms}".strip() if synonyms else base

def program_prompt_entry(program: Dict[str, Any]) -> Dict[str, Any]:
    """Return the exact program fields shown in the model's capability directory."""
    entry: Dict[str, Any] = {
        "id": program.get("id", ""),
        "capability": program.get("capability", ""),
        "task_example": program.get("task_description", ""),
        "preconditions": program.get("preconditions") or [],
        "input_schema": program.get("input_schema") or {},
        "outputs": program.get("outputs") or [],
        "side_effects": program.get("side_effects") or [],
    }
    verified_runs = int(((program.get("feedback") or {}).get("business") or {}).get("verified") or 0)
    if verified_runs > 0:
        entry["verified_runs"] = verified_runs
    return entry

def _contract_key(program: Dict[str, Any]) -> tuple:
    capability = "".join(sorted(
        char.lower() for char in str(program.get("capability", "")) if char.isalnum()))
    preconditions = tuple(sorted(tokenize(" ".join(program.get("preconditions") or []))))
    outputs = tuple(sorted(tokenize(" ".join(program.get("outputs") or []))))
    schema = json.dumps(program.get("input_schema") or {}, sort_keys=True, ensure_ascii=False)
    side_effects = tuple(sorted(str(item) for item in program.get("side_effects") or []))
    return capability, preconditions, outputs, schema, side_effects

def _quality_speed_rank(program: Dict[str, Any], order: int) -> tuple:
    business = (program.get("feedback") or {}).get("business") or {}
    quality_known = bool(business.get("sample_sufficient"))
    quality = business.get("success_rate") if quality_known else None
    performance = program.get("performance") or {}
    speed_known = bool(performance.get("sample_sufficient"))
    latency = performance.get("avg_latency_ms") if speed_known else None
    return (
        0 if quality_known else 1,
        -float(quality) if quality is not None else 0.0,
        0 if latency is not None else 1,
        float(latency) if latency is not None else float("inf"),
        order,
    )

def select_program_candidates(
    query: str,
    programs: List[Dict[str, Any]],
    *,
    include_candidates: bool = False,
) -> List[Dict[str, Any]]:
    """Keep up to eight relevant programs and one representative per contract."""
    groups: Dict[tuple, tuple[tuple, float, Dict[str, Any], int]] = {}
    fallback_groups: Dict[tuple, tuple[tuple, float, Dict[str, Any], int]] = {}
    reuse_intent = bool(_REUSE_INTENT_RE.search(query or ""))
    for order, program in enumerate(programs):
        is_routed = bool(program.get("routed"))
        is_auto = bool(
            include_candidates
            and program.get("automatic_candidate")
            and program.get("run_verified", True)
            and not program.get("invalid_reason")
        )
        if not is_routed and not is_auto:
            continue
        # 无参固定快照不能用于不同任务（kernel.py 会直接拒回 program_not_applicable），避免注入目录诱捕主模型踩坑
        if not program.get("input_schema"):
            src = str(program.get("task_description") or "").strip()
            if src and src != (query or "").strip():
                continue
        key = _contract_key(program)
        rank = (0 if is_routed else 1, *_quality_speed_rank(program, order))
        score = relevance(query, _candidate_text(program))
        if score >= _MIN_RELEVANCE:
            current = groups.get(key)
            if current is None or rank < current[0]:
                groups[key] = (rank, score, program, order)
        elif reuse_intent:
            current = fallback_groups.get(key)
            if current is None or rank < current[0]:
                fallback_groups[key] = (rank, 0.0, program, order)

    if groups:
        chosen = sorted(groups.values(), key=lambda item: (-round(item[1], 4), item[0], item[3]))
    elif fallback_groups:
        chosen = sorted(fallback_groups.values(), key=lambda item: (item[0], item[3]))
    else:
        chosen = []

    selected = []
    prompt_bytes = 2  # JSON array brackets
    for _, _, program, _ in chosen:
        if len(selected) >= _MAX_CANDIDATES:
            break
        entry = program_prompt_entry(program)
        entry_bytes = len(json.dumps(entry, ensure_ascii=False).encode("utf-8"))
        separator_bytes = 2 if selected else 0  # comma and space from json.dumps
        if prompt_bytes + separator_bytes + entry_bytes > _MAX_PROMPT_BYTES:
            continue
        selected.append(program)
        prompt_bytes += separator_bytes + entry_bytes
    return selected
