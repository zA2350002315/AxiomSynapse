"""WorkerManager —— 子 Agent 动态管理：workers.json 配置 + 运行时启停。

- ``workers.json`` 是唯一配置源（用户可在设置面板创建/编辑/删除子 Agent）；
- 每个子 Agent 定义：id（ASCII 工具前缀）/ name（展示名）/ prompt（职责）/ tools（工具子集）；
- 引擎启动后按配置逐个接入（``ToolAgent.add_mcp_adapter``），可随时启停。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.mcp_adapter import MCPToolAdapter

WORKERS_FILE = Path(__file__).resolve().parents[2] / "workers.json"

# 子 Agent 可选工具（内建函数）
AVAILABLE_TOOLS = [
    {"name": "http_get", "desc": "只读 · HTTP GET 请求", "readonly": True},
    {"name": "http_post", "desc": "⚠ 副作用 · HTTP POST 请求", "readonly": False},
    {"name": "db_query", "desc": "只读 · SQLite 查询", "readonly": True},
    {"name": "db_execute", "desc": "⚠ 副作用 · SQLite 写操作", "readonly": False},
    {"name": "image_gen", "desc": "生图 · 主代理内建工具，直调 image_backends（配置单一源 = models.json 的 purpose:image 条目），返回可展示链接", "readonly": True},
    {"name": "list_skills", "desc": "只读 · 列出技能库全部技能（SKILL.md 名称/描述）", "readonly": True},
    {"name": "find_skill", "desc": "只读 · 按关键词检索技能（匹配名称/描述）", "readonly": True},
    {"name": "load_skill", "desc": "⚠ 加载技能 · 读取 SKILL.md 指令全文注入上下文（第三方技能须人工确认）", "readonly": False},
    {"name": "read_skill_file", "desc": "只读 · 读取技能目录内的引用文件（references/ 等）", "readonly": True},
    {"name": "run_skill_script", "desc": "⚠ 执行技能脚本 · 沙箱执行技能目录内 scripts/（禁网络/API key，第三方技能须人工确认）", "readonly": False},
]


def load_workers() -> List[Dict[str, Any]]:
    if not WORKERS_FILE.exists():
        return []
    try:
        items = json.loads(WORKERS_FILE.read_text(encoding="utf-8"))
        return items if isinstance(items, list) else []
    except Exception:  # noqa: BLE001
        return []


def save_workers(items: List[Dict[str, Any]]) -> None:
    WORKERS_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


class WorkerManager:
    """持有运行中的 worker 适配器（adapter.name = f"worker-{id}"）。"""

    def __init__(self) -> None:
        self._running: Dict[str, MCPToolAdapter] = {}
        self._lock = asyncio.Lock()  # sync 互斥：防并发全量同步时重复注册 worker 工具

    # ---------- 启动 / 停止 ----------

    def _cmd_for(self, cfg: Dict[str, Any]) -> List[str]:
        cmd = [
            sys.executable, "-m", "app.agent_worker",
            "--name", cfg.get("name", cfg["id"]),
            "--id", cfg["id"],
            "--system-prompt", cfg.get("prompt", ""),
            "--tools", ",".join(cfg.get("tools", [])),
        ]
        # 子 Agent 可选绑定独立模型（workers.json 的 model 字段）；缺省则沿用全局默认
        if cfg.get("model"):
            cmd += ["--model", cfg["model"]]
        return cmd

    async def start(self, engine, cfg: Dict[str, Any]) -> MCPToolAdapter:
        """启动一个子 Agent（幂等：已在跑则返回现有）。"""
        wid = cfg["id"]
        if wid in self._running:
            return self._running[wid]
        # 子进程继承父进程 env（已含 load_env 注入的 .env）；显式补全模型相关 key 以防漏传
        child_env = {
            **os.environ,
            "DEEPSEEK_API_KEY": os.environ.get("DEEPSEEK_API_KEY", ""),
            "DEEPSEEK_BASE_URL": os.environ.get("DEEPSEEK_BASE_URL", ""),
            "OPENROUTER_API_KEY": os.environ.get("OPENROUTER_API_KEY", ""),
            "OPENROUTER_BASE_URL": os.environ.get("OPENROUTER_BASE_URL", ""),
            "OPENROUTER_CHAT_MODEL": os.environ.get("OPENROUTER_CHAT_MODEL", ""),
            "OPENAI_API_KEY": os.environ.get("OPENAI_API_KEY", ""),
            "ANTHROPIC_API_KEY": os.environ.get("ANTHROPIC_API_KEY", ""),
            "GLM_API_KEY": os.environ.get("GLM_API_KEY", ""),
            "QWEN_API_KEY": os.environ.get("QWEN_API_KEY", ""),
            "DASHSCOPE_API_KEY": os.environ.get("DASHSCOPE_API_KEY", ""),
            "SA_WORKDIR": os.environ.get("SA_WORKDIR", ""),
        }
        adapter = MCPToolAdapter(
            self._cmd_for(cfg),
            name=f"worker-{wid}",
            sensitive_all=True,
            env=child_env,
            cwd=str(Path(__file__).resolve().parents[2]),
            timeout=120.0,  # 子 Agent 首调慢（加载模型/工具），加大 SDK 读超时防误判
        )
        try:
            await engine.add_mcp_adapter(adapter)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"子 Agent '{cfg.get('name', wid)}' 启动失败: {type(exc).__name__}: {exc}") from exc
        self._running[wid] = adapter
        return adapter

    async def stop(self, engine, wid: str) -> None:
        """停止并移除一个子 Agent（幂等）。"""
        adapter = self._running.pop(wid, None)
        if adapter is not None:
            await engine.remove_mcp_adapter(adapter.name)

    async def sync(self, engine, items: List[Dict[str, Any]]) -> Dict[str, Any]:
        """按配置全量同步：启动未跑的、停止已删的。返回 {running, stopped}。"""
        # 互斥：ThreadingHTTPServer 多线程下 ensure_agent / 前端启停可能并发调 sync，
        # 不加锁会并发穿透 _running 检查 → 同一 worker 重复 add_mcp_adapter → 工具重复注册
        async with self._lock:
            wanted = {c["id"]: c for c in items if c.get("enabled", True)}
            started, stopped = [], []
            for wid, cfg in wanted.items():
                if wid not in self._running:
                    await self.start(engine, cfg)
                    started.append(wid)
            for wid in list(self._running):
                if wid not in wanted:
                    await self.stop(engine, wid)
                    stopped.append(wid)
            return {"started": started, "stopped": stopped}

    def running(self) -> List[str]:
        return list(self._running)
