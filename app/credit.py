"""信用归因（Credit Assignment）—— 人脑模拟「预测误差 → 归因」的落地。

大脑靠「预期 vs 实际」的误差学习（多巴胺），并把这个误差**回传到导致错误的
那个决策**（RL 的 credit assignment）。本模块做同样的事：

- 输入：一次任务的轨迹（消息序列）+ 结果（reward 成败）
- 归因：定位「关键错误决策」——用启发式规则识别可解释的失败模式
  （τ-bench 实测的主要失败模式：确认后未执行 / 工具策略错误 / 重复询问）
- 输出：归因报告 + 应降权的突触边（供 synapses 按误差更新，替代纯频率统计）

用途：ToolAgent 每任务结束后调用；失败任务写入「教训」，成功任务写入「经验」，
让突触从「统计表」升级为「学习器」——从错误中归因，而不是笼统记频率。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

# 写操作判定（单一真源）：引擎与 credit 共用 app.write_ops.is_write_action，
# 避免两套不一致（旧版 credit 用前缀匹配，漏判 set_/post_/apply_ 类写工具）。
from app.write_ops import is_write_action as is_write_tool, is_query_request, last_user_text

# 用户「明确选择/确认」信号词（τ-bench 用户给出决策的典型表达）。
# 仅保留「决策强度」信号，剔除 please/ok/sure/fine 等礼貌/敷衍填充词——
# 否则 "ok, 帮我查下订单" 这类纯查询会被误判为确认，错误触发 confirm_no_execute。
_CONFIRM_WORDS = ("go with", "i'd like", "i would like", "yes",
                  "confirm", "choose", "pick", "prefer", "that one", "do it",
                  "go ahead", "use the")


def extract_tool_calls(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """从轨迹消息提取工具调用序列：[{name, args, id, result_head}]。

    并行工具调用（assistant 一次声明 N 个 tool_calls）时，tool 响应必须按
    tool_call_id 精确配对——按 ``calls[-1]`` 顺序挂会全部挂到最后一条，
    前 N-1 条的 result_head 丢失，导致失败判定失效（实测 3 次 http_get 失败
    只归因到 unfinished 的根因）。
    """
    calls: List[Dict[str, Any]] = []
    by_id: Dict[str, Dict[str, Any]] = {}
    for m in messages:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            for tc in m["tool_calls"]:
                fn = tc.get("function", {})
                call = {
                    "name": fn.get("name", ""),
                    "args": fn.get("arguments", ""),
                    "id": tc.get("id", ""),
                    "result_head": "",
                }
                calls.append(call)
                if call["id"]:
                    by_id[call["id"]] = call
        elif m.get("role") == "tool":
            head = str(m.get("content", ""))[:120]
            cid = m.get("tool_call_id")
            target = by_id.get(cid) if cid else None
            if target is None:
                # 旧数据无 tool_call_id：顺序回退到最近一个未填 result_head 的调用
                for call in reversed(calls):
                    if not call["result_head"]:
                        target = call
                        break
            if target is not None and not target["result_head"]:
                target["result_head"] = head
    return calls


def _user_confirm_after(messages: List[Dict[str, Any]]) -> bool:
    """最后一个工具调用之后，用户是否有明确的确认/选择表达。

    忽略模拟器终止符 ###STOP###（它是对话终结信号，不是用户真实表达）——
    看 STOP 之前那条真实用户消息。``last_call_idx`` 曾为死参数（函数内部
    重算用户序列、从不使用），已移除。
    """
    users = [str(m.get("content", "")) for m in messages if m.get("role") == "user"]
    # 去掉 STOP 终止符，取真实用户表达
    real = [u for u in users if "###stop###" not in u.lower()]
    if not real:
        return False
    tail = " ".join(real[-3:]).lower()
    return any(w in tail for w in _CONFIRM_WORDS)


def _is_failed_result(head: str) -> bool:
    """判定工具返回是否为失败（覆盖常见失败形态，不依赖单一关键词）。

    http_get 对不存在域名返回 ``ValueError: HTTP 请求失败: <urlopen error
    [Errno 11001] getaddrinfo failed>``；部分工具失败只返回 ``{"status": 0}``
    或超时文本——关键词必须覆盖：error / not found / 不存在 / status 0 /
    超时 / 连接失败 / 无法 / 拒绝。
    """
    h = (head or "").lower()
    if "error" in h or "not found" in h or "不存在" in h or "failed" in h:
        return True
    if "timeout" in h or "timed out" in h or "超时" in h:
        return True
    if "refused" in h or "拒绝" in h or "无法" in h or "couldn't" in h or "can't resolve" in h:
        return True
    if '"status": 0' in h or '"status":0' in h or "status code 0" in h:
        return True
    if "getaddrinfo" in h or "connection" in h or "连接失败" in h:
        return True
    return False


def analyze_trajectory(messages: List[Dict[str, Any]], reward: float,
                       decisions_taken: Optional[List[tuple]] = None) -> Dict[str, Any]:
    """归因一条轨迹：成功返回经验摘要；失败定位关键错误决策。

    ``decisions_taken``：graph_runtime 记录的实际路由选择 ``[(dp, choice)]``，
    成功时透传给 reinforce_success 记决策 ok（见其 docstring）。

    返回：
        {
          "reward": float, "ok": bool,
          "tool_count": int, "write_count": int,
          "error_type": str | None,   # 失败时的归因（None=成功）
          "evidence": str,            # 归因证据（可读）
          "key_decision": str | None, # 关键决策点描述
          "suggestion": str,          # 下次建议
          "penalize_edges": list,     # 应降权的突触边（引擎图节点）
        }
    """
    calls = extract_tool_calls(messages)
    write_calls = [c for c in calls if is_write_tool(c["name"])]
    ok = reward >= 1.0

    report: Dict[str, Any] = {
        "reward": float(reward), "ok": ok,
        "tool_count": len(calls), "write_count": len(write_calls),
        "error_type": None, "evidence": "", "key_decision": None,
        "suggestion": "", "penalize_edges": [],
    }
    if ok:
        reinforce_success(messages, reward, decisions_taken)  # 成功强化：路径/决策信用记为 ok
        return report  # 成功：无失败归因（经验提炼留给 distill）

    # ---- 失败归因（启发式，基于 τ-bench 实测失败模式） ----

    # ① 确认后未执行：用户已明确选择/确认，但 agent 未调用任何写操作
    if not write_calls and _user_confirm_after(messages):
        report["error_type"] = "confirm_no_execute"
        report["key_decision"] = "用户已确认意图后，模型仍只做读操作/口头复述，未执行写操作"
        report["evidence"] = f"共 {len(calls)} 次工具调用全部为读类（{', '.join(dict.fromkeys(c['name'] for c in calls))[:60]}），无写操作"
        report["suggestion"] = "用户信息齐全且明确确认后，必须直接调用写操作工具（exchange/update/cancel 等），不要反复确认或只复述计划"
        # reflect_node 是质量闸门（fail-safe 放行），不应因任务级失败被降权；
        # 仅 final_node 承担"已确认却未执行"的归因。
        report["penalize_edges"] = ["llm_node>final_node"]
        return report

    # ② 调用了不存在的工具（模型幻觉/工具集不匹配）——最明确的策略错误
    for c in calls:
        head = (c.get("result_head") or "").lower()
        if "unknown tool" in head or ("报错" in head and "不存在" in head):
            report["error_type"] = "unknown_tool"
            report["key_decision"] = f"调用了不存在的工具 {c['name']}（模型幻觉，工具集里没有它）"
            report["evidence"] = f"工具 {c['name']} 返回 {head[:60]}"
            report["suggestion"] = "调用工具前先确认工具确实存在（看可用工具目录），不要凭空发明工具名"
            report["penalize_edges"] = ["llm_node>tool_node"]
            return report

    # ③ 工具策略错误：同一工具连续失败（Error/not found/status 0/超时等）
    consec_fail = 0
    last_name = None
    for c in calls:
        failed = _is_failed_result(c.get("result_head") or "")
        if failed and c["name"] == last_name:
            consec_fail += 1
            if consec_fail >= 2:
                report["error_type"] = "tool_strategy_error"
                report["key_decision"] = f"工具 {c['name']} 连续失败未换策略"
                report["evidence"] = f"{c['name']} 连续 {consec_fail + 1} 次失败仍重复调用"
                report["suggestion"] = "工具连续失败时应更换策略（换参数/换工具/询问用户），不要重复同样的失败调用"
                report["penalize_edges"] = ["llm_node>tool_node", "tool_node>llm_node"]
                return report
        else:
            consec_fail = 1 if failed else 0
        last_name = c["name"]

    # ③ 无任何写操作且工具调用很少 → 过早收尾/未推进。
    # 纯查询任务（用户仅问信息、本就不该写）失败不算 premature_stop——
    # 否则 "帮我查下订单" 失败会被错误归因成 "写操作缺失"。
    if (not write_calls and len(calls) <= 2
            and not is_query_request(last_user_text(messages))):
        report["error_type"] = "premature_stop"
        report["key_decision"] = "任务未完成即收尾（写操作缺失）"
        report["evidence"] = f"仅 {len(calls)} 次工具调用、0 次写操作即结束"
        report["suggestion"] = "完成用户请求的所有操作（含写操作）后再总结回复"
        report["penalize_edges"] = ["llm_node>final_node"]
        return report

    # ④ 兜底：有工具调用但失败
    report["error_type"] = "unfinished"
    report["key_decision"] = "任务未达成功判据"
    report["evidence"] = f"{len(calls)} 次工具调用（含 {len(write_calls)} 次写操作）后 reward={reward}"
    report["suggestion"] = "核对用户请求的每项操作是否全部完成、参数是否正确"
    # reflect_node 是质量闸门，不因其后的任务级失败被降权；unfinished 不再惩罚任何突触边。
    report["penalize_edges"] = []
    return report


# error_type -> 惩罚力度（替代原固定 5 次）：错误越明确、越可避，降权越重
_PENALTY_BY_ERROR = {
    "unknown_tool": 8,          # 调用不存在工具（模型幻觉，最明确）
    "tool_strategy_error": 8,    # 同一工具连续失败不换策略
    "confirm_no_execute": 5,     # 用户已确认却未执行写操作
    "premature_stop": 3,         # 任务未完成即收尾
    "unfinished": 3,             # 任务未达成功判据（兜底）
}


def penalize_edges(edge_keys: List[str], note: str = "credit_assign",
                   error_type: Optional[str] = None,
                   decisions_taken: Optional[List[tuple]] = None) -> int:
    """按归因结果降权突触边（误差驱动：失败的关键边多次 fail，等效大幅降权）。

    ``error_type`` 决定惩罚力度（见 ``_PENALTY_BY_ERROR``，默认 5）。
    ``unfinished`` 惩罚路由决策点 D1.end / D3.give_up（导致任务 unfinished 的
    结束/放弃选择），让 M1 决策信用也学到"这次结束/放弃是错的"——
    **但仅当该选择确实被走过**（``decisions_taken`` 里含该决策点）：
      - 硬编码归因曾把 fail 记给"根本没走的选择"（如 D1 学成 reflect 后任务
        失败仍扣 end），信用表被污染；
      - 且调用方漏传 ``error_type`` 时此分支从不触发（engine:721 曾只传
        note="finalize"），决策信用层因此全程失联。
    ``decisions_taken`` 为 None（学习路由未开启/未记录）时跳过全部决策记账——
    生产静态路由不往学习表里写脏数据。

    返回处理的边数。幂等安全：重复调用只累计 fail。
    """
    from app import synapses
    n = 0
    penalty = _PENALTY_BY_ERROR.get(error_type, 5)
    for key in edge_keys or []:
        if ">" not in key:
            continue
        from_node, to_node = key.split(">", 1)
        for _ in range(penalty):
            synapses.record(from_node, to_node, ok=False, duration_ms=0)
        n += 1
    if error_type == "unfinished" and decisions_taken:
        taken = set(map(tuple, decisions_taken))
        # 任务 unfinished：本次"结束/放弃"的路由选择被证明是错的——
        # 只惩罚实际走过的选择（reflect/give_up 学成后同理只扣走过的）
        if ("D1", "end") in taken:
            synapses.decision_record("D1", "end", ok=False)
        if ("D3", "give_up") in taken:
            synapses.decision_record("D3", "give_up", ok=False)
    if n or (error_type == "unfinished" and decisions_taken):
        synapses._persist()
    return n


def reinforce_success(messages: List[Dict[str, Any]], reward: float,
                      decisions_taken: Optional[List[tuple]] = None) -> int:
    """成功强化（Hebbian 补半边）：把本次成功任务的路径与所走决策点记为 ok=True。

    - ``decisions_taken``：graph_runtime 路由时记录的 ``[(dp, choice)]``（含默认
      选择——决策信用必须双向记账，否则非默认选项永远无 ok 样本、默认选项只挨
      fail，best_choice 的滞回比较建立在失真的 ok_rate 上）。
      为 None 时仅做 M2 路径固化。
    - 路径：``path_fingerprint`` 命中则 ``path_record(ok=True)``，达阈值自动固化捷径。

    返回处理的记录数（用于日志/测试断言）。
    """
    from app import synapses
    recs = 0
    if decisions_taken:
        for dp, choice in decisions_taken:
            synapses.decision_record(dp, choice, ok=True)
            recs += 1
    fp = synapses.path_fingerprint(messages)
    if fp:
        synapses.path_record(fp, ok=True, example=summarize_success(messages, reward)[:80])
        recs += 1
    return recs


def apply_decay(window_days: int = 30) -> int:
    """遗忘窗口：回弹长期未被成功走通的惩罚边（防偏见累积）。

    委托 ``synapses.decay_stale``，进程内最多每天执行一次。返回回弹边数。
    """
    from app import synapses
    return synapses.decay_stale(window_days)


def summarize_success(messages: List[Dict[str, Any]], reward: float) -> str:
    """成功任务的归因摘要（供经验蒸馏/技能沉淀用）。"""
    calls = extract_tool_calls(messages)
    writes = [c["name"] for c in calls if is_write_tool(c["name"])]
    if writes:
        return f"任务成功：用了 {'/'.join(dict.fromkeys(writes))} 等 {len(calls)} 次工具调用完成，可复用此路径"
    return f"任务成功：{len(calls)} 次工具调用（无写操作）"
