"""工件格式（synapse.program/v1）。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field, ValidationError, field_validator

SchemaVersion = Literal["synapse.program/v1"]
NodeKind = Literal["tool", "llm", "verify", "hitl",
                   "start", "llm_call", "knowledge", "code", "branch", "answer"]
Tier = Literal["cheap", "strong", "code", "deep-reason", "fast-batch"]
OnFail = Literal["retry", "abort", "recompile"]
CompiledBy = Literal["manual", "llm", "distill", "auto"]

def _entry_node_id(nodes: List["NodeSpec"], edges: List[List[str]]) -> str:
    """从无入边的节点进入，确保入口处的审批、验证和分支也会执行。"""
    targets = {edge[1] for edge in edges if len(edge) >= 2}
    for node in nodes:
        if node.id not in targets:
            return node.id
    return nodes[0].id if nodes else "llm_node"

_KIND_TO_HANDLER = {
    "tool": "tool_node",
    "llm": "llm_node",
    "verify": "verify_node",
    "hitl": "approval_node",
    "start": "start_node",
    "llm_call": "llm_call_node",
    "knowledge": "knowledge_node",
    "code": "code_node",
    "branch": "branch_node",
    "answer": "answer_node",
}
_KIND_TO_ROUTER = {
    "tool": "route_tool",
    "llm": "route_llm",
    "verify": "route_verify",
    "hitl": "route_approval",
}

class NodeSpec(BaseModel):
    id: str
    kind: NodeKind
    tool: Optional[str] = None          # kind=tool 时指定工具名
    args: Dict[str, Any] = Field(default_factory=dict)
    tier: Optional[Tier] = None          # kind=llm 时声明模型档位
    prompt: Optional[str] = None         # kind=llm 时的结构化/半结构化提示
    retry: int = 0
    on_fail: OnFail = "retry"
    output_schema: Optional[Dict[str, Any]] = None
    condition: Optional[str] = None      # kind=verify 时的验证条件标识
    system: Optional[str] = None        # llm_call 的 system 模板
    template: Optional[str] = None      # answer 的输出模板
    cases: Optional[List[Dict[str, Any]]] = None   # branch 的 case 列表
    default_case: Optional[str] = None  # branch 兜底 case id
    params: Dict[str, Any] = Field(default_factory=dict)  # code 入参
    code: Optional[str] = None        # code 节点源码
    top_k: Optional[int] = None         # knowledge 返回条数
    max_tokens: Optional[int] = None    # llm_call 单次上限

    @field_validator("condition")
    @classmethod
    def _reject_unimplemented_program_condition(cls, v: Optional[str]) -> Optional[str]:
        """编译期拒绝 ``{"type":"program"}`` 契约（fail-closed）。"""
        if not v:
            return v
        try:
            spec = json.loads(v)
        except Exception:
            return v  # 非 JSON 文本契约（含子串断言），交给求值器处理
        if isinstance(spec, dict) and spec.get("type") == "program":
            raise ValueError(
                'condition {"type":"program"} 是未实现的永真占位，编译期拒绝：'
                "请改用 contains/regex/json_valid/schema/non_empty 契约，"
                "或删除该 verify 节点（程序级验收由 acceptance.tests 承担，不在图内）")
        return v

class Budget(BaseModel):
    max_tokens: int = 0     # 0 = 不封顶
    max_steps: int = 0      # 0 = 沿用引擎 max_steps
    deadline_s: int = 0     # 0 = 不限制

class ArtifactCheck(BaseModel):
    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

class QueryResultCheck(BaseModel):
    tool: str = Field(min_length=1)
    structure: Dict[str, Any]

class Acceptance(BaseModel):
    tests: List[str] = Field(default_factory=list)  # 测试路径或命令
    artifacts: List[ArtifactCheck] = Field(default_factory=list)
    query_result: Optional[QueryResultCheck] = None
    pass_n: int = Field(default=1, ge=1)                # 连续通过次数门槛

class Provenance(BaseModel):
    compiled_by: CompiledBy = "manual"
    trace_ref: Optional[str] = None
    source_task: Optional[str] = None
    run_verified: bool = False
    reuse_verified: bool = False
    recorded_tests: bool = False
    source_thread: Optional[str] = None
    environment: Dict[str, Any] = Field(default_factory=dict)
    invalid_reason: Optional[str] = None

class ProgramMatch(BaseModel):
    """路由前置的命中规则（纯启发，无 LLM）：关键词 / 正则 / 显式 @program 指令。"""

    keywords: List[str] = Field(default_factory=list)
    exact: Optional[str] = None  # 已完成任务仅在原任务范围内自动复用
    regex: Optional[str] = None
    priority: int = 0

class ProgramArtifact(BaseModel):
    schema_version: SchemaVersion = "synapse.program/v1"
    id: str
    version: int = 1
    task: Dict[str, Any] = Field(default_factory=dict)
    capability: str = ""
    preconditions: List[str] = Field(default_factory=list)
    outputs: List[str] = Field(default_factory=list)
    input_schema: Dict[str, Any] = Field(default_factory=dict)
    budget: Budget = Field(default_factory=Budget)
    nodes: List[NodeSpec]
    edges: List[List[str]] = Field(default_factory=list)
    acceptance: Acceptance = Field(default_factory=Acceptance)
    provenance: Provenance = Field(default_factory=Provenance)
    match: Optional[ProgramMatch] = None   # 路由前置命中规则（可空 = 仅显式 @program 可触发）

    @field_validator("input_schema")
    @classmethod
    def _validate_input_schema(cls, value):
        if value:
            from jsonschema import Draft202012Validator
            def check_refs(item):
                if isinstance(item, dict):
                    for key, val in item.items():
                        if key in ("$ref", "$dynamicRef") and not str(val).startswith("#"):
                            raise ValueError("输入 Schema 不允许外部引用")
                        check_refs(val)
                elif isinstance(item, list):
                    for val in item:
                        check_refs(val)
            check_refs(value)
            if value.get("type") != "object":
                raise ValueError("输入 Schema 必须是 object")
            try:
                Draft202012Validator.check_schema(value)
            except Exception as exc:
                raise ValueError("输入 Schema 无效") from exc
        return value

    def bind_inputs(self, arguments: Optional[Dict[str, Any]] = None) -> "ProgramArtifact":
        """Bind one immutable execution snapshot; other node references remain runtime templates."""
        from jsonschema import Draft202012Validator
        if not self.input_schema:
            if arguments:
                raise ValueError("此程序未声明可变输入")
            return self.model_copy(deep=True)
        props = self.input_schema.get("properties", {}) if isinstance(self.input_schema, dict) else {}
        req = set(self.input_schema.get("required") or []) if isinstance(self.input_schema, dict) else set()
        if arguments is None:
            values = {
                key: prop["default"] for key, prop in props.items()
                if isinstance(prop, dict) and "default" in prop
            }
        else:
            values = dict(arguments)
            for key, prop in props.items():
                if key not in values and key not in req and isinstance(prop, dict) and "default" in prop:
                    values[key] = prop["default"]
        errors = list(Draft202012Validator(self.input_schema).iter_errors(values))
        if errors:
            raise ValueError("程序输入不符合声明：" + "; ".join(e.message for e in errors[:3]))
        pattern = re.compile(r"\{\{\s*inputs\.([\w]+)\s*\}\}")
        def lookup(match):
            key = match.group(1)
            if key not in values:
                raise ValueError(f"缺少程序输入：{key}")
            return values[key]
        def render(value):
            if isinstance(value, str):
                whole = pattern.fullmatch(value)
                if whole:
                    return lookup(whole)
                return pattern.sub(lambda m: str(lookup(m)), value)
            if isinstance(value, dict):
                return {k: render(v) for k, v in value.items()}
            if isinstance(value, list):
                return [render(v) for v in value]
            return value
        bound = self.model_copy(deep=True)
        for index, node in enumerate(bound.nodes):
            data = node.model_dump()
            for field in ("args", "prompt", "system", "template", "params", "cases"):
                data[field] = render(data[field])
            bound.nodes[index] = NodeSpec.model_validate(data)
        return bound

    def validate_topology(self) -> List[str]:
        """返回错误列表（空=OK）。检查边引用的节点存在、tool 节点有 tool 名。"""
        errs: List[str] = []
        ids = {n.id for n in self.nodes}
        if len(ids) != len(self.nodes):
            errs.append("节点 ID 重复")
        for n in self.nodes:
            if n.kind == "tool" and not n.tool:
                errs.append(f"node '{n.id}': kind=tool 必须指定 tool")
            if n.kind == "llm" and not n.prompt and "llm" not in (n.tier or ""):
                pass
        for e in self.edges:
            if len(e) not in (2, 3):
                errs.append(f"edge 形状应为 [from,to] 或 [from,to,case]: {e}")
                continue
            if e[0] not in ids:
                errs.append(f"edge 起点不存在: {e[0]}")
            if e[1] not in ids:
                errs.append(f"edge 终点不存在: {e[1]}")
        kind_by_id = {n.id: n.kind for n in self.nodes}
        fan_out: Dict[str, List[List[Any]]] = {}
        for e in self.edges:
            if len(e) in (2, 3) and e[0] in ids:
                fan_out.setdefault(e[0], []).append(e)
        for src, outs in fan_out.items():
            if kind_by_id.get(src) == "branch":
                unlabeled = [e for e in outs if len(e) != 3]
                if unlabeled:
                    errs.append(
                        f"branch node '{src}' 的出边必须带 case 标签 [from,to,case]")
                continue
            dsts = [e[1] for e in outs]
            if len(dsts) > 1:
                errs.append(
                    f"node '{src}' 有 {len(dsts)} 条出边（{', '.join(dsts)}）——"
                    f"除 branch 外每个节点最多一条出边；并行请改为 fan-in 汇聚")
        return errs

    def to_graph_spec(self) -> Dict[str, Any]:
        """把工件翻译成引擎 _load_graph_spec 同款拓扑 dict。"""
        spec_nodes = []
        for n in self.nodes:
            spec_nodes.append({
                "id": n.id,
                "handler": _KIND_TO_HANDLER[n.kind],
                "router": {"verify": "route_verify", "hitl": "route_approval"}.get(n.kind),
                "max_retries": n.retry,
                "__program__": True,
                "tool": n.tool,
                "args": n.args,
                "tier": n.tier,
                "prompt": n.prompt,
                "on_fail": n.on_fail,
                "output_schema": n.output_schema,
                "condition": n.condition,
                "system": n.system,
                "template": n.template,
                "cases": n.cases,
                "default_case": n.default_case,
                "params": n.params,
                "code": n.code,
                "top_k": n.top_k,
                "max_tokens": n.max_tokens,
            })
        return {
            "version": self.version,
            "entry_default": _entry_node_id(self.nodes, self.edges),
            "entry_no_plan": _entry_node_id(self.nodes, self.edges),
            "nodes": spec_nodes,
            "edges": [
                {"from": e[0], "to": e[1], **({"case": e[2]} if len(e) == 3 else {})}
                for e in self.edges],
            "extensions": {
                "budget": self.budget.model_dump(),
                "acceptance": self.acceptance.model_dump(),
                "provenance": self.provenance.model_dump(),
                "program_id": self.id,
            },
        }

def evaluate_condition(cond: Optional[str], text: str) -> Tuple[bool, Optional[str]]:
    """verify 节点的语义契约求值器（确定性、可复现，不依赖 LLM）。"""
    if not cond:
        return (True, None)
    raw = cond.strip()
    if raw == "verification":
        return (True, None)

    try:
        spec = json.loads(raw)
    except Exception:
        ok = raw in (text or "")
        return (ok, None if ok else f"缺少必要文本：{raw[:60]}")

    if not isinstance(spec, dict):
        return (False, "契约须为 JSON 对象")
    t = spec.get("type")
    if t == "contains":
        sub = str(spec.get("text", ""))
        ok = sub in (text or "")
        return (ok, None if ok else f"缺少必要文本：{sub[:60]}")
    if t == "regex":
        pat = str(spec.get("pattern", ""))
        try:
            ok = bool(re.search(pat, text or ""))
        except Exception as exc:  # noqa: BLE001
            return (False, f"正则非法：{exc}")
        return (ok, None if ok else f"正则未匹配：{pat[:60]}")
    if t == "json_valid":
        try:
            json.loads(text or "")
            return (True, None)
        except Exception as exc:  # noqa: BLE001
            return (False, f"JSON 解析失败：{exc}")
    if t == "schema":
        try:
            obj = json.loads(text or "")
        except Exception as exc:  # noqa: BLE001
            return (False, f"JSON 解析失败：{exc}")
        if not isinstance(obj, dict):
            return (False, "产出不是 JSON 对象")
        req = list(spec.get("required", []) or [])
        missing = [k for k in req if k not in obj]
        if missing:
            return (False, f"缺少字段：{missing}")
        return (True, None)
    if t == "non_empty":
        _stripped = (text or "").strip()
        return (bool(_stripped), None if _stripped else "产出为空")
    if t == "program":
        return (False, '契约类型 "program" 未实现（永真占位已废弃）：'
                       "请改用 contains/regex/json_valid/schema/non_empty")
    return (False, f"未知验收类型：{t}")

def load_artifact(path: str | Path) -> ProgramArtifact:
    """从 JSON 文件加载并校验工件。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"artifact not found: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    return ProgramArtifact.model_validate(data)

def from_graph_config(path: str | Path) -> ProgramArtifact:
    """把现有 graph_config.json 包成合法工件（证明：现有拓扑即已是程序）。"""
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    nodes = []
    for nd in data.get("nodes", []):
        hid = nd.get("handler", "")
        kind = ("verify" if "verify" in hid else "hitl" if "approval" in hid
                else "tool" if "tool" in hid else "llm")
        nodes.append(NodeSpec(
            id=nd["id"], kind=kind,  # type: ignore[arg-type]
            retry=nd.get("max_retries", 0),
        ))
    edges = [list(e) for e in data.get("edges", [])]
    return ProgramArtifact(
        id=p.stem, version=int(data.get("version", 1)),
        nodes=nodes, edges=edges,
        provenance=Provenance(compiled_by="manual", source_task="existing-graph-config"),
    )
