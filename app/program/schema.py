"""工件格式（synapse.program/v1）。

= graph_config.json（引擎既有的拓扑配置）扩展字段：
- capability / preconditions / outputs: 程序能力与组合契约
- budget:       跨节点累计预算（max_tokens / max_steps / deadline_s），0=不封顶
- tier:         节点级模型档位（cheap/strong），编译期用 strong、运行期决策点用 cheap
- acceptance:   验收契约（tests + pass_n），程序带着契约出生，过不过决定能否登记
- provenance:   溯源（compiled_by / trace_ref），区分手工 vs 蒸馏 vs LLM 编译

节点 kind 直接映射到引擎已注册的 handler（见 graph_runtime._HANDLERS）：
  tool  -> tool_node   (registry.acall)
  llm   -> llm_node    (router.chat，tier 决定用哪档模型)
  verify-> verify_node (确定性门函数)
  hitl  -> approval_node (HumanApprovalNode，interrupt/resume 免费继承)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field, ValidationError, field_validator

SchemaVersion = Literal["synapse.program/v1"]
NodeKind = Literal["tool", "llm", "verify", "hitl",
                   "start", "llm_call", "knowledge", "code", "branch", "answer"]
# kind=llm 的 tier 字段已废弃（2026-09-06 用户拍板：程序不自选模型，统一走
# 项目配置链路 agent._active_model）——字段仅为旧工件 JSON 解析兼容保留，
# to_graph_spec 不透传、运行期零消费。
# > purpose 扫描）。预设为场景语义命名：cheap=日常对话/strong=通用强推理/code=代码、
# deep-reason=深度推理与超长上下文、fast-batch=批量/自动化预算档。新增场景档需在此同步登记。
Tier = Literal["cheap", "strong", "code", "deep-reason", "fast-batch"]
OnFail = Literal["retry", "abort", "recompile"]
CompiledBy = Literal["manual", "llm", "distill", "auto"]


def _entry_node_id(nodes: List["NodeSpec"], edges: List[List[str]]) -> str:
    """从无入边的节点进入，确保入口处的审批、验证和分支也会执行。"""
    targets = {edge[1] for edge in edges if len(edge) >= 2}
    for node in nodes:
        if node.id not in targets:
            return node.id
    # 纯环没有无入边节点，从声明的首节点开始，仍须执行前置审批。
    return nodes[0].id if nodes else "llm_node"

# 工件节点 kind -> 引擎 handler 名（必须存在于 _HANDLERS）
_KIND_TO_HANDLER = {
    "tool": "tool_node",
    "llm": "llm_node",
    "verify": "verify_node",
    "hitl": "approval_node",
    # Dify 风格通用工作流节点
    "start": "start_node",
    "llm_call": "llm_call_node",
    "knowledge": "knowledge_node",
    "code": "code_node",
    "branch": "branch_node",
    "answer": "answer_node",
}
# 引擎既有的 router 名（与 _load_graph_spec 默认一致）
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
    # —— Dify 风格工作流扩展（对应 kind 使用，其余忽略）——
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
        """编译期拒绝 ``{"type":"program"}`` 契约（fail-closed）。

        该类型在 evaluate_condition 里是**永真占位**——声明它的 verify 节点等于没穿
        验证门（本模块 docstring 声称「委托给验收门」但 verify_node 运行期拿不到
        acceptance 上下文，从未真正执行）。与其让工件带着空门出生，不如在 schema
        校验（编译/注册）阶段直接拒绝，让生产者改用 contains/regex/json_valid/
        schema/non_empty 或去掉该 verify 节点。
        """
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
    # 执行事实与业务验收分离；该标记不能独立授予自动路由资格。
    run_verified: bool = False
    recorded_tests: bool = False
    source_thread: Optional[str] = None
    environment: Dict[str, Any] = Field(default_factory=dict)
    invalid_reason: Optional[str] = None


class ProgramMatch(BaseModel):
    """路由前置的命中规则（纯启发，无 LLM）：关键词 / 正则 / 显式 @program 指令。

    - keywords: 任一命中即算匹配（不要求全中），用于"这类请求走程序"。
    - regex:    正则命中（优先级高于关键词）。
    - priority: 多个程序同时命中时取分高者。
    显式 ``@program <id>`` 指令优先级最高，直接路由到该 id（绕过关键词/正则）。
    """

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

    # ---------- 校验 ----------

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
                # 弱约束：llm 节点建议有 prompt 或 tier；不致命
                pass
        for e in self.edges:
            if len(e) not in (2, 3):
                errs.append(f"edge 形状应为 [from,to] 或 [from,to,case]: {e}")
                continue
            if e[0] not in ids:
                errs.append(f"edge 起点不存在: {e[0]}")
            if e[1] not in ids:
                errs.append(f"edge 终点不存在: {e[1]}")
        # 静态边单后继（内核 SynapseGraph._edges 是 {source: target} dict，同一
        # 节点第二条出边抛 EdgeConflictError）。约束前移到编译期；fan-in 合法。
        # 例外：branch（IF/ELSE）节点是"择一多分支"，允许多条带 case 标签的出边，
        # 运行期由 branch_router 只选其一（并非并行 fan-out）。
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

    # ---------- 映射到引擎 graph_spec ----------

    def to_graph_spec(self) -> Dict[str, Any]:
        """把工件翻译成引擎 _load_graph_spec 同款拓扑 dict。

        节点 handler 由 kind 固定映射（复用已注册 handler，零引擎改动）；
        **llm/tool 节点 router 一律不挂**——程序图是声明式拓扑，后继由工件的
        edges 决定（无出边即终结）。此前按 kind 复用默认 loop 的 router
        （route_llm 等），而那些 router 返回的是**默认图的节点名**（tool_node /
        llm_node / final_node），在程序拓扑里必然不存在 → NodeNotFoundError
        （实测 memory-tidy-report：report(llm) 执行后 routed to unknown node
        'tool_node'，整轮崩掉降级纯聊天）。

        **verify 例外（挂回 route_verify）**：route_verify 是双模路由器——有
        `_program_current` 时走程序分支（通过→后继边 / 失败→回前驱重试 /
        熔断→final_node 收尾，见 graph_runtime），返回的都是程序图节点；
        无 `_program_current`（default loop）才走原语义。verify 是确定性门
        （不产 tool_calls、不产文本），挂 router 无 NodeNotFoundError 风险，
        却能让工件 on_fail 声明（retry/abort/recompile）真正生效——此前
        router 全 None 导致「失败也按边继续」（实测 db-knowledge-report 的
        check(verify) 校验不过仍会执行 save(write_file)）。

        hitl 节点挂 route_approval，拒绝时结束图执行，批准时沿声明的后继边继续。

        工件的 tier / tool / args / prompt 作为节点扩展属性（extensions）透传，
        运行期由对应 handler 读取（现有 llm_node 已支持按 tier 选模型）。
        """
        spec_nodes = []
        for n in self.nodes:
            spec_nodes.append({
                "id": n.id,
                "handler": _KIND_TO_HANDLER[n.kind],
                "router": {"verify": "route_verify", "hitl": "route_approval"}.get(n.kind),
                "max_retries": n.retry,
                # 程序标记：build_graph 据此对节点做配置包裹（_node_cfg / 预算护栏），
                # 默认（手工 graph_spec）节点不带此标记 → 运行期行为零变化。
                "__program__": True,
                # tier 不透传（2026-09-06 用户拍板：程序不自选模型，统一走项目
                # 配置链路 agent._active_model）。NodeSpec.tier 字段仅为旧工件
                # JSON 解析兼容保留，运行期零消费。
                # 扩展属性：编译期声明、运行期消费
                "tool": n.tool,
                "args": n.args,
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
            # 入口点必须是工件里真实存在的节点 id（不是引擎默认图的 handler 名）。
            # 按拓扑入口运行，避免跳过前置审批或验证节点。
            "entry_default": _entry_node_id(self.nodes, self.edges),
            "entry_no_plan": _entry_node_id(self.nodes, self.edges),
            "nodes": spec_nodes,
            # build_graph 按 {"from","to"} 字典消费边；branch 边额外带 case。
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
    """verify 节点的语义契约求值器（确定性、可复现，不依赖 LLM）。

    ``cond`` 的两种形态：
    - ``"verification"``（legacy）或空 → 交回通用门（``_objective_verify``），
      返回 ``(True, None)`` 表示"本求值器不接管"。
    - 契约 JSON（``{"type": ...}``）→ 按类型判定，返回 ``(ok, reason)``。
      支持类型：
        - ``contains``   ``{"type":"contains","text":"..."}`` 文本必须包含子串
        - ``regex``      ``{"type":"regex","pattern":"..."}`` 正则须匹配
        - ``json_valid`` 工具产出须为合法 JSON
        - ``schema``     ``{"type":"schema","required":["k1","k2"]}`` 须含字段
        - ``non_empty``  产出不得为空
    非 JSON 字符串按"必须包含该子串"处理（兼容手写契约）。
    """
    if not cond:
        return (True, None)
    raw = cond.strip()
    if raw == "verification":
        return (True, None)

    # 非 JSON → 视为"必须包含此子串"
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
        # 未实现的永真占位（曾在此放行 = 验证门空转）。schema 层已编译期拒绝该类型
        # （NodeSpec.condition validator）；此处兜底 fail-closed：即便旧工件/手工图
        # 绕过 schema 校验流进运行期，也判失败而非静默放行。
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
    """把现有 graph_config.json 包成合法工件（证明：现有拓扑即已是程序）。

    缺的 budget/acceptance/provenance 用默认值——即"未声明预算、未带验收契约"
    的裸程序，可作为 Stage 1 手写工件的最小起点。
    """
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
