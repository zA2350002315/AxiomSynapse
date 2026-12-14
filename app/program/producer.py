"""Stage 1 生产者（Agent 即编译器的「编译前端」）。

此前工件只能手写（compiled_by="manual"）或从现有 graph_config 包一层；本模块
补齐「任务描述 → 可执行工件」的自动编译——这是范式里唯一空缺的一环：

    自然语言任务  ──produce()──▶  ProgramArtifact(compiled_by="llm")
                                        │
                                        ▼
                              validate_topology()
                                   │ 不过
                                   ▼
                      失败重编译回路（recompile，至多 max_retries 次）

设计纪律（对齐项目约定）：
- LLM 调用通过可注入的 ``llm`` 回调解耦（默认由 agent 注入 LLMRouter.chat），
  单测用 async stub 即可零 token 验证「prompt→解析→校验→重编译」全链路。
- 解析复用 app.structured.validate_json（输出漂移 → StructuredOutputError）。
- 失败重编译回路：JSON/schema/拓扑校验不过，就把错误反馈回模型重出，不静默丢弃。
- **回路可接真 run**：``produce(..., run_check=...)`` 在静态校验通过后再真实执行一次；
  运行失败（抛异常 / error / 挂起 / 无产出）同样作为反馈回模型重出，闭环「编译→跑→跑挂→重编译」。
- fail-safe：任何异常都收敛成 ProduceError（带最后一次原始输出），绝不冒泡进主流程。
"""
from __future__ import annotations

import json
from typing import Awaitable, Callable, Dict, List, Optional

from app.program.schema import ProgramArtifact
from app.services.structured import StructuredOutputError, validate_json

logger = __import__("logging").getLogger("synapse.program.producer")

# llm 回调签名：async (messages, model|None) -> str
LLMCaller = Callable[[List[Dict[str, str]], Optional[str]], Awaitable[str]]

# 运行期检查回调：async (artifact) -> Optional[str]
#   返回 None/"" 表示该程序真跑通过；返回非空字符串 = 运行错误，将作为反馈回模型重编译。
#   「重编译回路接真 run」即依赖此钩子：静态校验通过后真实执行一次，跑挂了就重出。
RunChecker = Callable[[ProgramArtifact], Awaitable[Optional[str]]]


class ProduceError(Exception):
    """编译失败（重试耗尽 / 模型持续输出非法工件）。

    携带最后一次原始文本与错误清单，便于诊断与把错误反馈回模型重编译。
    """

    def __init__(self, message: str, *, raw: str = "", errors: Optional[List[str]] = None):
        super().__init__(message)
        self.raw = raw
        self.errors = errors or []


# 给模型的工件 schema 速查（避免它凭空造字段）
_SCHEMA_HINT = """\
你是「Agent 即编译器」的编译前端。把用户任务编译成一个 JSON 工件（ProgramArtifact）。

字段约束（严格按此，不要加额外字段）：
- id: 小写短横线程序标识，如 "weekly-report"。
- version: 整数，默认 1。
- task: {"description": "任务一句话描述", "intent": "任务意图关键词"}。
- capability: 一句话说明该程序可复用的能力，不要只复述某次任务的具体值。
- preconditions: 字符串数组，只写运行前必须成立的条件；可变值写入 input_schema，不重复写。
- outputs: 字符串数组，说明可观察的产出或结果形状，不写未经验证的质量承诺。
- input_schema: 可选的 object JSON Schema；节点字段可用 {{inputs.参数名}}，整值引用保留类型。
  仅声明确实可变的输入，不修改验收命令或产物哈希；参数化程序 match 设 null，由主循环绑定本次参数。
- budget: {"max_tokens":0,"max_steps":0,"deadline_s":0}（0=不封顶，默认全 0）。
- nodes: 节点数组。每个节点：
    - id: 唯一小写标识
    - kind: 只能是 "llm" | "tool" | "verify" | "hitl"
    - tool: kind=tool 必填，写**真实存在的工具名**（见下方可用工具清单；不要编造）
    - args: 工具参数对象。**必须包含该工具在清单中标注「必填」的全部字段**——
      缺必填参数的工具调用会在运行期被参数校验直接拒绝（invalid_params），
      导致程序验证不通过、整轮重编译。可选字段可省略；必填字段的值从任务描述
      里提取或给出合理占位。无参数的工具才可写 {}
    - prompt: kind=llm 时必填，本节点要模型做的具体事（程序不选模型，统一走项目配置）
      （cheap=日常/strong=通用强/code=代码/deep-reason=深度推理长上下文/fast-batch=批量预算档）
    - prompt: kind=llm 时的半结构化提示
    - condition: kind=verify 时的验证契约（JSON 字符串，如 {"type":"non_empty"}）
    - on_fail: "retry" | "abort" | "recompile"（默认 retry）
- edges: [["from_node_id","to_node_id"]] 数组，必须引用真实存在的节点 id。
- acceptance: {"tests":[...], "pass_n":1}。tests 为验收命令或测试文件路径；
  若无法给出可运行测试就留空数组 []（不要编造不存在的命令/路径）。
- provenance: {"compiled_by":"llm", "source_task":"<用户原话>"}
- match: 路由前置命中规则（可选）。{"keywords":[...], "regex":null, "priority":0}，
  用于让同类请求自动路由到本程序；若任务太泛或不宜强制路由，设 null。

约束铁律：
1. tool 节点的 tool 必须是「可用工具清单」里的名字，否则编译会被拒。
2. tool 节点的 args 必须含全清单标注「必填」的参数——缺必填参数 = 运行必失败
   （invalid_params），验证不会通过。
3. edges 里每个 id 都必须在 nodes 里真实存在。
4. 每个节点**最多一条出边**（静态拓扑不支持分叉）——需要并行时，改为多个工具
   节点各自独立、共同汇入同一个后续节点（fan-in 合法；fan-out 编译会被拒）。
5. 只输出一个 JSON 对象，不要解释、不要 markdown 围栏。"""


# 最小 few-shot：对齐输出形状（用 json.dumps 生成，保证转义正确）
_FEWSHOT_ART = {
    "id": "weekly-report", "version": 1,
    "task": {"description": "每周一生成销售周报", "intent": "周报"},
    "budget": {"max_tokens": 0, "max_steps": 0, "deadline_s": 0},
    "nodes": [
        {"id": "read", "kind": "tool", "tool": "filesystem_read", "args": {"path": "sales.csv"}},
        {"id": "analyze", "kind": "llm", "prompt": "基于销售数据写周报要点"},
        {"id": "save", "kind": "tool", "tool": "filesystem_write", "args": {"path": "report.md"}},
        {"id": "check", "kind": "verify", "condition": '{"type":"non_empty"}'},
    ],
    "edges": [["read", "analyze"], ["analyze", "save"], ["save", "check"]],
    "acceptance": {"tests": [], "pass_n": 1},
    "provenance": {"compiled_by": "llm", "source_task": "每周一把销售数据做成周报并落盘"},
    "match": {"keywords": ["周报", "销售周报"], "regex": None, "priority": 1},
}
_FEWSHOT_USER = (
    "任务：每周一把销售数据做成周报并落盘。可用工具："
    "filesystem_read, filesystem_write, 数据分析。\n请编译成工件。"
)
_FEWSHOT_REPLY = json.dumps(_FEWSHOT_ART, ensure_ascii=False)


def _tool_catalog(tools) -> str:
    """工具清单（给编译器的唯一工具信息来源）。

    兼容两种形态：纯名字（str）或 OpenAPI function dict（含 parameters schema）。
    对后者输出**每个参数的名字/类型/是否必填/描述**——编译器必须据此填全
    tool 节点的 args 必填字段，否则运行期 invalid_params、验证必不通过。
    """
    if not tools:
        return ("（未提供工具清单——除非你确定工具存在，否则尽量不要用 tool 节点，"
                "改用 llm 节点完成；若必须用 tool，请只写常见确定存在的工具名）")
    lines = []
    for t in tools:
        if isinstance(t, str):
            lines.append(f"- {t}")
            continue
        fn = t.get("function") or t
        name = fn.get("name") or fn.get("id") or str(t)
        params = fn.get("parameters") or {}
        props = params.get("properties") or {}
        req = params.get("required") or []
        if not props:
            lines.append(f"- {name}（无参数）")
            continue
        parts = []
        for pname, meta in props.items():
            meta = meta or {}
            ptype = meta.get("type", "?")
            mark = "必填" if pname in req else "可选"
            desc = str(meta.get("description") or "")[:48]
            parts.append(f"{pname}({ptype},{mark})" + (f"：{desc}" if desc else ""))
        lines.append(f"- {name}：参数 {{ {'; '.join(parts)} }}")
    return ("可用工具清单（tool 节点的 args **必须**包含全部标注「必填」的字段）：\n"
            + "\n".join(lines))


class ProgramProducer:
    """把任务描述编译成 ProgramArtifact（compiled_by="llm"）。

    ``llm`` 为可注入的异步回调 ``async (messages, model|None) -> str``；
    默认接线由 agent 注入（包一层 LLMRouter.chat 取 .content）。
    """

    def __init__(self, llm: Optional[LLMCaller] = None, max_retries: int = 2) -> None:
        self._llm = llm
        self.max_retries = max_retries
        self.last_calls = 0   # 本轮 produce 的 LLM 调用次数（含重编译 + 运行期重编译）

    async def produce(self, task: str, *, tools=None, model: Optional[str] = None,
                      max_retries: Optional[int] = None,
                      run_check: Optional[RunChecker] = None,
                      feedback: Optional[str] = None) -> ProgramArtifact:
        if self._llm is None:
            raise ProduceError(
                "ProgramProducer 未配置 llm 回调（默认接线需 agent 注入 router.chat）")
        retries = max_retries if max_retries is not None else self.max_retries
        self.last_calls = 0

        messages: List[Dict[str, str]] = [
            {"role": "system", "content": _SCHEMA_HINT},
            {"role": "user", "content": _FEWSHOT_USER},
            {"role": "assistant", "content": _FEWSHOT_REPLY},
            {"role": "user", "content": (
                f"任务：{task}\n{_tool_catalog(tools)}\n请编译成工件。")},
        ]
        # 重编译场景（运行失败/腐烂自愈）：把上次失败原因作为修正提示，注入到首次尝试之前。
        if feedback:
            messages.append({"role": "user", "content": (
                "⚠ 此前编译出的程序无法正常运行，必须修正后重新输出完整 JSON 工件。"
                f"失败原因：\n{feedback}")})

        last_raw = ""
        last_errors: List[str] = []
        for attempt in range(retries + 1):
            if attempt > 0:
                # 失败重编译回路：把上一轮错误反馈回去，要求重出完整 JSON
                run_mode = any(e.startswith(("程序运行", "程序执行", "工具")) for e in last_errors)
                header = (
                    "\n\n⚠ 上一版工件通过静态校验但**运行失败**，必须修正后重新输出完整 JSON 工件：\n"
                    if run_mode else
                    "\n\n⚠ 上一版工件不合法，必须修正后重新输出完整 JSON 工件：\n"
                )
                feedback = header + "\n".join(f"- {e}" for e in last_errors)
                messages.append({"role": "user", "content": feedback})
            try:
                last_raw = await self._llm(messages, model)
                self.last_calls += 1
                art = validate_json(last_raw, ProgramArtifact)
            except StructuredOutputError as exc:
                last_errors = [f"JSON 解析/schema 不符：{exc}"]
                logger.warning("[producer] 第%d次输出漂移：%s", attempt + 1, exc)
                continue

            # 拓扑 + 非空校验（边引用 / tool 名 / 至少一个节点）
            errs = art.validate_topology()
            if not art.nodes:
                errs = errs + ["artifact 至少需要一个节点"]
            if errs:
                last_errors = errs
                logger.warning("[producer] 第%d次拓扑不合法：%s", attempt + 1, errs)
                continue

            # —— 重编译回路接真 run ——
            # 静态校验通过后，若提供了运行期检查器，则真实执行该程序一次；
            # 运行失败（抛异常 / error / 挂起 / 无产出）就把运行错误作为反馈回模型重出。
            if run_check is not None:
                try:
                    run_err = await run_check(art)
                except Exception as exc:  # noqa: BLE001 - 检查自身崩也当作失败反馈
                    run_err = f"程序执行检查抛异常：{type(exc).__name__}: {exc}"
                if run_err:
                    last_errors = [run_err]
                    logger.warning("[producer] 第%d次运行失败：%s", attempt + 1, str(run_err)[:300])
                    continue

            # 成功：provenance 兜底（模型可能漏填）
            if art.provenance.compiled_by != "llm":
                art.provenance.compiled_by = "llm"
            if not art.provenance.source_task:
                art.provenance.source_task = task
            return art

        raise ProduceError(
            f"编译失败：重试 {retries} 次后仍无合法工件",
            raw=last_raw, errors=last_errors)
