"""A2A 入站收件箱共享存储：本端被对端 Agent 经 SendMessage 调用时，把「谁发了什么」落盘，
供前端「A2A 收件箱」展示——解决此前「后端收到并处理了，但前端没有任何可见入口」的缺口。

与 ``a2a_delegations_store.py`` 同风格：append-only jsonl，零外部依赖、无锁风险，量级小可接受顺序扫描。
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.app_paths import WRITABLE_DIR as ROOT
STORE_FILE = ROOT / "a2a_inbox.jsonl"


def add_inbound(*, sender: str, sender_id: str, content: str, thread_id: str) -> str:
    """写一条入站 A2A 消息，返回 inbox id。写盘失败静默不影响主流程。"""
    iid = "in-" + uuid.uuid4().hex[:12]
    entry: Dict[str, Any] = {
        "id": iid,
        "ts": time.time(),
        "sender": sender or "对端 Agent",
        "sender_id": sender_id or sender or "对端 Agent",
        "content": content or "",
        "thread_id": thread_id or "",
        "read": False,
    }
    try:
        with STORE_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except Exception:  # noqa: BLE001
        pass
    return iid


def list_inbound(*, only_unread: bool = False) -> List[Dict[str, Any]]:
    """列出入站消息（新→旧）。``only_unread`` 时仅返回未读。"""
    items: List[Dict[str, Any]] = []
    try:
        if not STORE_FILE.exists():
            return items
        with STORE_FILE.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if only_unread and e.get("read"):
                    continue
                items.append(e)
    except Exception:  # noqa: BLE001
        return items
    items.sort(key=lambda x: x.get("ts", 0), reverse=True)
    return items


def mark_read(iid: str) -> bool:
    """标记某条为已读（原地改写 jsonl 中该条记录的 read 字段）。返回是否找到。"""
    return _mutate(iid, {"read": True})


def delete_inbound(iid: str) -> bool:
    """删除某条入站消息。返回是否找到。"""
    return _mutate(iid, None)


def unread_count() -> int:
    try:
        return sum(1 for e in list_inbound() if not e.get("read"))
    except Exception:  # noqa: BLE001
        return 0


def _mutate(iid: str, patch: Optional[Dict[str, Any]]) -> bool:
    """原地改写/删除一条记录：``patch=None`` 表示删除。返回是否命中。"""
    try:
        if not STORE_FILE.exists():
            return False
        lines = STORE_FILE.read_text(encoding="utf-8").splitlines()
        out: List[str] = []
        found = False
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except Exception:  # noqa: BLE001
                out.append(line)
                continue
            if e.get("id") == iid:
                found = True
                if patch is None:
                    continue  # 删除：跳过该行
                e.update(patch)
                out.append(json.dumps(e, ensure_ascii=False, default=str))
            else:
                out.append(line)
        if not found:
            return False
        STORE_FILE.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")
        return True
    except Exception:  # noqa: BLE001
        return False
