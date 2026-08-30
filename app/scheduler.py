"""scheduler —— 定时任务调度器（对齐 WorkBuddy automation 能力的引擎侧）。

常驻守护线程：每 20s 扫描 automation_store 的到期任务，逐个在独立线程中
经 run_async 桥接到主事件循环执行 AGENT.run（隔离 thread_id：auto-<name>-<日期>-<随机>）。
- 执行中不重复触发（内存 running 集合 + store.last_status 双保险）
- 单次执行超时 900s（生图/长任务友好），超时记 error
- 结果写回 store（last_status/last_result/next_run 推进），transcripts 由 AGENT.run 常规落盘
- 引擎未就绪（AGENT_STARTED=False）时跳过扫描，等首聊懒启动完成后再接管
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from typing import Callable, Dict, Set

from app import automation_store

_SCAN_INTERVAL = 20.0
_RUN_TIMEOUT = 900.0
# 子图失败的返回文本特征（_parallel_subrun 用这些前缀包裹异常，不会抛到外层）
_FAIL_MARKS = ("[子任务运行失败]", "[执行异常]")


class AutomationScheduler(threading.Thread):
    """后台调度线程。get_agent() 返回就绪的 ToolAgent（未就绪返回 None）；run_async_fn
    为 server 的 run_async 桥接函数（调度线程 → 主事件循环）。"""

    def __init__(self, get_agent: Callable[[], object],
                 run_async_fn: Callable[[object, float], object]) -> None:
        super().__init__(daemon=True, name="automation-scheduler")
        self._get_agent = get_agent
        self._run_async = run_async_fn
        self._running: Set[int] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def run(self) -> None:
        # 启动清扫：上次进程被杀/crash 留下的 running 行（否则会被立刻重拾，且卡在 running）
        try:
            n = automation_store.sweep_stale_running()
            if n:
                print(f"[scheduler] 启动清扫：{n} 个任务上次执行中断，已标记并重排", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[scheduler] 启动清扫失败: {exc}", flush=True)
        while not self._stop.is_set():
            try:
                self._scan_once()
            except Exception as exc:  # noqa: BLE001 - 调度循环本身不允许死
                print(f"[scheduler] 扫描异常: {type(exc).__name__}: {exc}", flush=True)
            self._stop.wait(_SCAN_INTERVAL)

    def stop(self) -> None:
        self._stop.set()

    def _scan_once(self) -> None:
        agent = self._get_agent()
        if agent is None:
            return  # 引擎懒启动未完成
        for a in automation_store.due():
            with self._lock:
                if a["id"] in self._running:
                    continue
                self._running.add(a["id"])
            t = threading.Thread(target=self._execute, args=(agent, a), daemon=True,
                                 name=f"auto-{a['name']}")
            t.start()

    def _execute(self, agent, a: Dict) -> None:
        aid, name = a["id"], a["name"]
        tid = f"auto-{name[:16]}-{time.strftime('%Y%m%d')}-{uuid.uuid4().hex[:4]}"
        print(f"[scheduler:{name}] 触发（thread={tid}）", flush=True)
        automation_store.mark_running(aid, a["schedule"])
        try:
            # 无人值守执行单元：走 fan-out 同款子图（_subgraph=True → 禁用 HITL 挂起
            # 与流式上抛），而非主图 run——定时任务没人来点审批，主图默认 HITL
            # 会在写类工具上无限等待审批位（实测任务卡 running 数分钟）。
            # budget 限制步数，配合 SA_MAX_TASK_TOKENS 兜底开销。
            reply = self._run_async(
                agent._parallel_subrun(
                    f"auto-{name}", a["prompt"], budget=int(os.environ.get(
                        # 默认 24（原 12）：定时任务多跑长活，12 步连"读→分析→产出"
                        # 都不够，必然触发续跑；给够预算比事后接力更省事。
                        "SA_AUTOMATION_BUDGET", "24"))),
                timeout=_RUN_TIMEOUT) or ""
            # 子图失败以错误前缀返回文本（非空）→ 必须显式识别为失败，
            # 否则"有输出"会被误判成成功（静默把失败化装成成功，违反显式失败原则）
            ok = bool(reply.strip()) and not reply.lstrip().startswith(_FAIL_MARKS)
            automation_store.finish(
                aid, "ok" if ok else "error",
                reply if ok else "子图执行无产出",
                a["schedule"])
            print(f"[scheduler:{name}] 完成（{'ok' if ok else '无产出'}，{len(reply)} 字符）", flush=True)
        except Exception as exc:  # noqa: BLE001 - 单次失败不影响任务存续
            automation_store.finish(aid, "error",
                                    f"{type(exc).__name__}: {exc}"[:2000], a["schedule"])
            print(f"[scheduler:{name}] 执行失败: {type(exc).__name__}: {exc}", flush=True)
        finally:
            with self._lock:
                self._running.discard(aid)
