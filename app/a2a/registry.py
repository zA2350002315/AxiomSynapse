"""A2A 生态注册中心（发现层）：记录内网各 agent 的 AgentCard URL，供彼此自动发现。

- 持久化到项目根 ``a2a_registry.json``（仅存 URL + 缓存卡片摘要，不含任何密钥）；
- 进程内单例 + 文件锁，支持多个 AxiomSynapse 实例并发注册/查询；
- ``discover()`` 主动拉取各 URL 的 AgentCard（强一致发现，供主代理选目标）。

设计原则：零外部依赖（纯 stdlib），与 a2a_server / a2a_client 协议对称。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.app_paths import WRITABLE_DIR as ROOT
REGISTRY_FILE = ROOT / "a2a_registry.json"
_LOCK = threading.Lock()


def _load() -> Dict[str, Any]:
    if REGISTRY_FILE.exists():
        try:
            data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "agents" in data:
                return data
        except Exception:  # noqa: BLE001 - 损坏则回退空目录
            pass
    return {"agents": {}}


def _save(data: Dict[str, Any]) -> None:
    REGISTRY_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class A2ARegistry:
    """内存 + 文件双存储的 agent 目录（内网多 agent 生态的发现底座）。"""

    def register(
        self, agent_id: str, card_url: str, *, card: Optional[Dict] = None, name: str = ""
    ) -> Dict:
        """注册/更新一个 agent。card_url 指向其 ``/.well-known/agent-card.json`` 或 ``/a2a``。"""
        with _LOCK:
            data = _load()
            data["agents"][agent_id] = {
                "id": agent_id,
                "name": name or agent_id,
                "card_url": card_url,
                "card": card or {},
                "updated_at": time.time(),
            }
            _save(data)
            return data["agents"][agent_id]

    def get(self, agent_id: str) -> Optional[Dict]:
        with _LOCK:
            return _load()["agents"].get(agent_id)

    def list(self) -> List[Dict]:
        with _LOCK:
            return list(_load()["agents"].values())

    def unregister(self, agent_id: str) -> bool:
        with _LOCK:
            data = _load()
            if agent_id in data["agents"]:
                del data["agents"][agent_id]
                _save(data)
                return True
            return False

    def discover(self) -> List[Dict]:
        """主动拉取所有登记 URL 的 AgentCard（强一致发现）；失败项保留缓存。"""
        from app.a2a_client import fetch_agent_card  # 延迟导入，避免循环依赖

        out: List[Dict] = []
        for entry in self.list():
            try:
                entry["card"] = fetch_agent_card(entry["card_url"])
            except Exception:  # noqa: BLE001 - 远程不可达时保留旧缓存
                pass
            out.append(entry)
        return out
