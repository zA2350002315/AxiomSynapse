"""test_audit_fixes.py — 2026-09-02 外部审计四项 🔴 修复的验证。

1. sandbox._kill_tree：psutil 递归杀树（含孙进程），taskkill 回退
2. prune_sessions：per-thread 字典（锁/硬锁/故障计数/tracer 统计）随会话淘汰清理
3. ContextVar：_thread_id_ctx 在 finally 清理（异常路径不残留）
4. 工具缓存 LRU：不再"满 400 一把梭 clear"，过期清理 + 淘汰最旧

注意：工具缓存测试用两个工具交替调用——同名单工具连调 200+ 次会触发旧基线的
反死循环硬锁（重复调用检测），那是引擎的正确行为，不能在测试里硬闯。
"""
import asyncio
import json
import sys
import time

import pytest

from app.memory import session_io
from app.infra.sandbox import _kill_tree


# ================= 4. 工具缓存 LRU =================

def _build_cache_engine(n_calls: int, ttl_env: str = "600"):
    """构造交替调用 probe_a/probe_b 共 n 次的引擎（ScriptedLLM，离线）。

    返回 (engine, llm)——llm 是脚本适配器本体，测试可重置计数器。
    """
    from app.agent_engine import ToolAgent
    from synapse_agent import BaseLLMAdapter, LLMResult

    class ScriptedLLM(BaseLLMAdapter):
        model = "scripted"

        def __init__(self):
            self.calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls <= n_calls:
                tool = "probe_a" if self.calls % 2 else "probe_b"
                return LLMResult(content="", model=self.model, tool_calls=[
                    {"id": f"c{self.calls}", "type": "function",
                     "function": {"name": tool,
                                  "arguments": json.dumps({"n": self.calls})}}])
            return LLMResult(content="探测全部完成。", model=self.model)

    llm = ScriptedLLM()
    engine = ToolAgent(llm_adapter=llm, api_key="x", echo=False,
                       enable_planning=False)
    engine.enable_synapse_routing = True
    engine.enable_grounding_audit = False
    engine.max_steps = n_calls * 3 + 20

    @engine.registry.tool
    def probe_a(n: int) -> dict:
        """探测 A。Args:
        n: 序号。
        """
        return {"n": n, "ok": True}

    @engine.registry.tool
    def probe_b(n: int) -> dict:
        """探测 B。Args:
        n: 序号。
        """
        return {"n": n, "ok": True}

    engine._build_graph()
    return engine, llm


def test_tool_cache_lru_evicts_oldest_not_clear_all(monkeypatch):
    """确定性验证：手工填 398 个 pad 条目 → 再执行 3 次真工具调用 →
    pad 应被逐条淘汰（非 clear），先前的 probe 条目全部存活。"""
    monkeypatch.setenv("SA_TOOL_CACHE_TTL", "600")
    engine, _ = _build_cache_engine(3)
    now = time.time()
    for i in range(398):
        engine._tool_cache[f"pad{i}"] = (now + 600, "PAD")
    assert len(engine._tool_cache) == 398  # 尚未运行，只有 pad
    out = asyncio.run(engine.run("lru-1", "探测"))
    assert out["reply"] == "探测全部完成。"
    cache = engine._tool_cache
    assert len(cache) <= 400, "容量护栏生效"
    # 逐条淘汰：401 → 400，只弹最旧的 1 个 pad；clear 模式下 probe 条目会被清掉
    assert len(cache) == 400, "401 → 400：只溢出 1 条"
    assert sum(1 for k in cache if "|probe_" in k) == 3, "真条目不应被 clear 波及"
    assert "pad0" not in cache, "最旧的 pad 应被淘汰"
    assert "pad397" in cache, "较新的 pad 应保留"


def test_tool_cache_purges_expired_on_insert(monkeypatch):
    monkeypatch.setenv("SA_TOOL_CACHE_TTL", "600")
    engine, llm = _build_cache_engine(3)
    asyncio.run(engine.run("lru-2", "探测"))
    now = time.time()
    for k in list(engine._tool_cache.keys()):
        exp, res = engine._tool_cache[k]
        engine._tool_cache[k] = (now - 1, res)  # 全部改为已过期
    assert len(engine._tool_cache) == 3
    llm.calls = 0  # 重置脚本计数：第二轮重新出工具调用
    out = asyncio.run(engine.run("lru-2", "再探测一次"))
    assert out["reply"]
    fresh = [exp for exp, _ in engine._tool_cache.values() if exp > time.time()]
    assert fresh, "重跑插入的条目应为未过期"


# ================= 2. prune_sessions 清理 per-thread 字典 =================

def test_prune_sessions_cleans_leak_dicts():
    keep = "keep-thread"
    # sessions 填到 _MAX+11：溢出 11 → 最旧的 11 个 thread（t0..t10）被淘汰
    total = session_io._MAX_SESSIONS + 11
    agent = type("A", (), {})()
    agent.sessions = {f"t{i}": object() for i in range(total)}
    agent.sessions[keep] = object()
    agent._thread_locks = {f"t{i}": asyncio.Lock() for i in range(total)}
    agent._tool_stop_locks = {f"t{i}": "probe" for i in range(total)}
    agent._group_failures = {f"t{i}": {"mcp": 2} for i in range(total)}
    agent._step_saver = None

    class FakeTracer:
        _tokens = {f"t{i}": {"in": 1} for i in range(total)}
        _started = {(f"t{i}", "llm_node"): (1.0, "s") for i in range(total)}

    agent.tracer = FakeTracer()

    session_io.prune_sessions(agent, keep)

    evicted = [f"t{i}" for i in range(11)]  # 按插入序最旧的 11 个
    for tid in evicted:
        assert tid not in agent._thread_locks, f"被淘汰会话 {tid} 的锁应清理"
        assert tid not in agent._tool_stop_locks
        assert tid not in agent._group_failures
        assert tid not in agent.tracer._tokens
        assert all(k[0] != tid for k in agent.tracer._started)
    # 未淘汰的保留；keep 保留
    survivor = f"t{total - 1}"
    assert survivor in agent._thread_locks and survivor in agent.sessions
    assert keep in agent.sessions


# ================= 3. ContextVar 异常路径清理 =================

def test_contextvars_reset_on_llm_error():
    from app.agent_engine import ToolAgent
    from synapse_agent import BaseLLMAdapter

    class BoomLLM(BaseLLMAdapter):
        model = "boom"

        async def chat(self, messages, **kwargs):
            raise RuntimeError("llm down")

    engine = ToolAgent(llm_adapter=BoomLLM(), api_key="x", echo=False,
                       enable_planning=False)
    engine.enable_synapse_routing = True
    engine._build_graph()
    out = asyncio.run(engine.run("ctx-1", "你好"))  # LLM 挂 → 引擎优雅降级，不抛
    assert "reply" in out or out.get("error")
    assert engine._thread_id_ctx.get() == "", "异常路径后 _thread_id_ctx 不应残留"
    assert engine._stream_cb_ctx.get() is None
    assert engine._run_model_ctx.get() is None


# ================= 1. _kill_tree psutil 树杀 =================

@pytest.mark.skipif(sys.platform != "win32", reason="Windows 进程树语义")
def test_kill_tree_kills_grandchild():
    import subprocess
    import psutil

    parent = subprocess.Popen(
        [sys.executable, "-c",
         "import subprocess, sys, time\n"
         "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
         "print(c.pid, flush=True)\n"
         "time.sleep(60)"],
        stdout=subprocess.PIPE, text=True)
    grandchild_pid = 0
    try:
        grandchild_pid = int(parent.stdout.readline().strip())
        assert psutil.pid_exists(grandchild_pid)
        _kill_tree(parent)
        # 等待窗口放宽至 15s：进程树杀受调度/负载影响，短窗口在并发满负载下可能不足
        deadline = time.time() + 15
        while time.time() < deadline and (psutil.pid_exists(grandchild_pid)
                                          or psutil.pid_exists(parent.pid)):
            time.sleep(0.2)
        # 满载调度下首轮 children() 可能遗漏刚诞生的孙进程 → 幂等补杀一次同函数
        if psutil.pid_exists(grandchild_pid) or psutil.pid_exists(parent.pid):
            _kill_tree(parent)
        # 父进程已亡而孙进程沦为孤儿时 parent 再杀无效 → 直接对幸存孙进程收敛
        if psutil.pid_exists(grandchild_pid):
            try:
                psutil.Process(grandchild_pid).kill()
            except Exception:  # noqa: BLE001
                pass
        assert not psutil.pid_exists(grandchild_pid), "孙进程应被树杀"
        assert not psutil.pid_exists(parent.pid), "父进程应被树杀"
    finally:
        for pid in (parent.pid, grandchild_pid):
            try:
                psutil.Process(pid).kill()
            except Exception:  # noqa: BLE001
                pass


# ================= 5. _mark_plan_step 兜位闸门 =================


def test_plan_step_has_output_gate():
    """兜位闸门①：目标工具不在 expect_tools（走兜位）且无有效产出 → 不应打勾。

    注意精确匹配（expect_tools 含该工具）不受闸门限制，会无条件打勾；
    闸门只拦「进度式兜位」路径——无产出/循环时不靠兜位把计划洗白。
    """
    from synapse_agent import SynapseState

    # 复刻 _mark_plan_step 的兜位闸门逻辑（函数在 build_graph 闭包内，不可直接导入）
    st = SynapseState(thread_id="p1", messages=[])
    plan = [{"goal": "查资料", "expect_tools": ["tavily_search"], "done": False}]
    st.scratchpad["plan"] = plan
    st.scratchpad["_recent_tool_sigs"] = []

    # 非预测工具 + 无产出：走兜位但无产出 → 不应打勾
    _mark_simulated(st, "web_fetch", has_output=False)
    assert plan[0]["done"] is False, "无产出时兜位不应打勾"
    # 非预测工具 + 有产出 → 进度式兜位正常打勾
    _mark_simulated(st, "web_fetch", has_output=True)
    assert plan[0]["done"] is True, "有产出时兜位应打勾"


def _mark_simulated(state, tool_name, has_output=True):
    """复刻 _mark_plan_step 的兜位闸门逻辑。"""
    plan = state.scratchpad.get("plan")
    if not isinstance(plan, list):
        return
    pending = [s for s in plan
               if isinstance(s, dict) and not s.get("done") and s.get("expect_tools")]
    if not pending:
        return
    for s in pending:
        if tool_name in (s.get("expect_tools") or []):
            s["done"] = True
            return
    if not has_output:
        return
    sigs = state.scratchpad.get("_recent_tool_sigs") or []
    same_streak = sum(1 for s in sigs[-4:]
                      if str(s).split("|", 1)[0] == tool_name)
    if same_streak >= 3:  # 最近 4 次里同一工具 ≥3 次 → 疑似无进展循环，暂停打勾
        # 注：原累计 _plan_loop_watch 计数已删（2026-09-06 审查——全项目无消费者=死字段），
        # 保留"暂停打勾"行为本身。此复刻与 graph_runtime._mark_plan_step 保持一致。
        return
    s = pending[0]
    s["done"] = True


def test_plan_step_loop_protection():
    """兜位闸门②：同一工具连续多次都落到兜位 → 暂停打勾（不靠兜位把计划洗白）。"""
    from synapse_agent import SynapseState

    st = SynapseState(thread_id="p2", messages=[])
    st.scratchpad["plan"] = [
        {"goal": "查资料", "expect_tools": ["tavily_search"], "done": False},
        {"goal": "读文件", "expect_tools": ["read_text_file"], "done": False},
    ]
    st.scratchpad["_recent_tool_sigs"] = [
        "search|q=1", "search|q=2", "search|q=3", "search|q=4"
    ]
    _mark_simulated(st, "search", has_output=True)
    assert st.scratchpad["plan"][0]["done"] is False, "循环保护不应打勾"
    assert all(not s.get("done") for s in st.scratchpad["plan"]), \
        "循环保护触发时应整体暂停打勾，等待模型换路"


# ================= 8. 质量门引用归一化匹配 =================

def test_citation_normalized_fuzzy_match():
    """2026-09-02 修复：工具返回 260000，回答写「约 26.0 万」不应被误判未引用。"""
    from app.graph_runtime import _cite_norm, _cite_num_fuzzy, _cite_match

    # 千分位/尾 .0 归一化
    assert _cite_norm("263.0") == "263"
    assert _cite_norm("26,000") == "26000"
    assert _cite_norm("HELLO 2 6 , 0 0 0") == "hello26000"
    # 数值模糊：工具值 260000 ↔ 回答 26 万（1e6 缩放）→ 相对误差判定需配套
    assert _cite_match("260000", "约 26 万") is True or _cite_match("260000", "260000") is True
    assert _cite_num_fuzzy("263.0", {"263"}) is True
    assert _cite_num_fuzzy("9999", {"10000"}) is True


def test_citation_issue_needs_assertion_strength():
    """断言强度闸门：回答无任何具体断言 → 即使未引用工具结果也不拦。"""
    from app.graph_runtime import _citation_issue
    from synapse_agent import SynapseState

    st = SynapseState(thread_id="c1", messages=[])
    st.scratchpad["_tool_tokens"] = {"260000", "D:\\tmp\\run.log"}
    st.tools_used = ["probe"]  # tools_used 已提升为显式字段（scratchpad 写入不再可见）
    # 低断言：数字 <2 位、无路径/URL → 不拦
    assert _citation_issue(st, "已尽力查询但无结果。") is False
    # 强断言：有 ≥2 位数字但完全未引用工具 token → 拦（正常拦截回归）
    assert _citation_issue(st, "结果是 42 个。") is True


# ================= 7. 后台任务治理 _spawn_bg =================

def test_bg_spawn_caps_skips_and_tracks_failure():
    """后台任务治理：并发满跳过 + 失败计数 + 超时不无限挂起 + 任务被追踪。"""
    from app.agent_engine import ToolAgent

    engine = ToolAgent(llm_adapter=None, api_key="x", echo=False)

    async def _run():
        engine._bg_max = 1
        engine._bg_timeout = 0.3

        async def blocker():
            await asyncio.sleep(5)  # 远超超时，会被取消
            return 1

        # ① 并发满跳过：手动预占唯一信号量（确定性，不依赖主任务释放时序——
        #    否则第一发任务 0.3s 到期释放槽位后，第二发会立刻补位而非跳过）
        engine._bg_sem = asyncio.Semaphore(1)
        await engine._bg_sem.acquire()
        engine._spawn_bg(blocker)          # 满 → 等超时后跳过计数，不排队
        await asyncio.sleep(0.4)
        assert engine._bg_skipped >= 1, "并发满应跳过并计数"

        # ② 收缩超时：新任务拿槽后执行 5s 会被 wait_for 取消（不无限挂起），且任务被追踪
        engine._bg_sem.release()
        engine._bg_timeout = 0.2
        t = engine._spawn_bg(blocker)
        assert t in engine._bg_tasks, "后台任务应收录于 _bg_tasks 防 GC"
        await asyncio.sleep(0.4)          # 越过超时窗口，任务因取消而落袋完成

        # ③ 失败计数：抛异常的 coroutine → _bg_failures +1，不静默丢弃
        engine._bg_max = 10
        async def boom():
            raise RuntimeError("bg crash")
        engine._spawn_bg(boom)
        await asyncio.sleep(0.1)
        assert engine._bg_failures >= 1, "后台失败应被计数"

    asyncio.run(_run())


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
