"""A2A 委派转录共享存储：跨 MCP 子进程边界回传远程 Agent 协作对话。

背景：``a2a_delegate`` 工具运行在独立 stdio MCP 子进程，无法直接修改主进程
``state.scratchpad``。方案：子进程把转录写到本机 append-only jsonl 文件，并在工具
结果字符串埋 ``[a2a-dlg:<id>]`` 标记；主进程 ``graph_runtime._exec_one`` 读到标记后
从本存储取回转录、挂到 ``scratchpad['_a2a_delegations']``，最终经 SSE done 透出前端。

即便 ``delegate_and_record`` 在主进程内（parallel_delegate 路径）调用，同样走本存储 +
标记，逻辑统一、无进程位置假设。
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.app_paths import WRITABLE_DIR as ROOT
STORE_FILE = ROOT / "a2a_delegations.jsonl"

# 单条转录保护上限（防止极端长对话撑爆 jsonl / 前端渲染）
_MAX_TRANSCRIPT_MSGS = 200


def record_delegation(
    *,
    peer: str,
    agent_ref: str,
    task: str,
    transcript: Any,
    reply: str,
) -> str:
    """写一条委派转录，返回 delegation id（供标记 ``[a2a-dlg:<id>]`` 引用）。

    ``transcript`` 通常为远程 Agent 的 ``state.messages``（list[dict]）。为保证跨进程
    JSON 安全，做一次 json 往返，丢弃不可序列化对象（default=str）。
    """
    did = "dlg-" + uuid.uuid4().hex[:12]
    if isinstance(transcript, list) and len(transcript) > _MAX_TRANSCRIPT_MSGS:
        transcript = transcript[-_MAX_TRANSCRIPT_MSGS:]
    try:
        transcript_safe = json.loads(json.dumps(transcript, ensure_ascii=False, default=str))
    except Exception:  # noqa: BLE001 - 序列化失败则降级为空转录
        transcript_safe = []
    entry: Dict[str, Any] = {
        "id": did,
        "ts": time.time(),
        "peer": peer,
        "agent_ref": agent_ref,
        "task": task,
        "reply": reply,
        "transcript": transcript_safe,
    }
    try:
        with STORE_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except Exception:  # noqa: BLE001 - 写盘失败不影响主流程
        pass
    return did


def read_delegation(did: str) -> Optional[Dict[str, Any]]:
    """按 id 回读一条委派转录（jsonl 顺序扫描，量级小、可接受）。"""
    try:
        if not STORE_FILE.exists():
            return None
        with STORE_FILE.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if e.get("id") == did:
                    return e
    except Exception:  # noqa: BLE001
        return None
    return None
