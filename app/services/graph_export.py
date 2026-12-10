"""图拓扑导出（2026-09-04）：把运行中的 SynapseGraph 导出为 mermaid / dot。

用途：调试与文档。节点取自 ``agent.app._nodes``；边由两部分合并——
① 静态边 ``agent.app._edges``（graph_config.json 声明的固定边）；
② 动态边：用 AST 解析各 router 函数的字面量 ``return "node"``（含 ``a if c else b``
   双分支），自动推出「节点 → 下一节点」跳转，避免手写边表与代码漂移。

仅读图内部结构，零副作用。
"""
from __future__ import annotations

import ast
import inspect
from typing import List, Tuple

# 图语义里的特殊终节点（非真实 handler）
_TERMINALS = {"__END__"}


def _router_targets(fn) -> List[str]:
    """解析一个 router 函数源码，抽取其返回的字面量节点名（字符串常量）。"""
    try:
        src = inspect.getsource(fn)
    except (OSError, TypeError):
        return []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    targets: List[str] = []

    def _const_str(node) -> str | None:
        # f-string / 普通字符串字面量
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Return) and node.value is not None:
            v = node.value
            # return "x"
            s = _const_str(v)
            if s is not None:
                targets.append(s)
            # return "x" if cond else "y"
            elif isinstance(v, ast.IfExp):
                for br in (v.body, v.orelse):
                    s2 = _const_str(br)
                    if s2 is not None:
                        targets.append(s2)
    return targets


def _collect_edges(app) -> List[Tuple[str, str]]:
    edges: List[Tuple[str, str]] = []
    nodes = set(app._nodes.keys())
    # ① 静态边
    for src, tgt in (app._edges or {}).items():
        if src in nodes or src in _TERMINALS:
            edges.append((src, tgt))
    # ② 动态边：router 返回字面量
    for src, fn in (app._routers or {}).items():
        for tgt in _router_targets(fn):
            if tgt in nodes or tgt in _TERMINALS:
                edges.append((src, tgt))
    # 去重 + 稳定排序
    seen = set()
    out = []
    for e in sorted(edges):
        if e not in seen:
            seen.add(e)
            out.append(e)
    return out


def export_graph(agent, fmt: str = "mermaid") -> str:
    """导出当前图拓扑为 mermaid 或 dot 文本。

    :param agent: ToolAgent 实例（需已 build_graph，agent.app 非空）。
    :param fmt: "mermaid"（默认）或 "dot"。
    :raises RuntimeError: agent.app 未构建时。
    """
    app = getattr(agent, "app", None)
    if app is None:
        raise RuntimeError("agent.app 尚未构建（请先发一条消息触发 ensure_agent）")
    nodes = list(app._nodes.keys())
    edges = _collect_edges(app)
    entry = app._entry_point
    fmt = (fmt or "mermaid").lower()
    if fmt == "dot":
        return _to_dot(nodes, edges, entry)
    return _to_mermaid(nodes, edges, entry)


def _to_mermaid(nodes: List[str], edges: List[Tuple[str, str]], entry) -> str:
    lines = ["graph TD"]
    # 入口标记
    if entry:
        lines.append(f'    entry(["entry: {entry}"]) --> {entry}')
    for n in nodes:
        lines.append(f"    {n}[{n}]")
    for src, tgt in edges:
        style = " -.-> " if tgt in _TERMINALS else " --> "
        lines.append(f"    {src}{style}{tgt}")
    return "\n".join(lines)


def _to_dot(nodes: List[str], edges: List[Tuple[str, str]], entry) -> str:
    lines = ["digraph synapse {", "  rankdir=TD;"]
    for n in nodes:
        lines.append(f'  "{n}";')
    if entry:
        lines.append(f'  "entry" [label="entry: {entry}", shape=point];')
        lines.append(f'  "entry" -> "{entry}";')
    for src, tgt in edges:
        attr = ' [style=dashed]' if tgt in _TERMINALS else ""
        lines.append(f'  "{src}" -> "{tgt}"{attr};')
    lines.append("}")
    return "\n".join(lines)
