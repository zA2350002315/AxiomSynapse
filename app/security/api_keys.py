"""app/security/api_keys.py — API Key 管理。

提供 API key 的生成、验证、撤销和配额限制。
"""
from __future__ import annotations

import hashlib
import os
import secrets
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# 2026-09-22 安全止血：restricted 角色禁用的危险工具列表（命令执行/代码执行/数据库写/系统文件写）
# 2026-09-23 补全：写文件类（write_file/edit_file/...）同样要求 admin 角色——
# 本机无 key（_api_key_role=None）与 admin 角色不受影响，仅 restricted Key 被收敛。
DANGEROUS_TOOLS = {
    "powershell", "bash", "code_exec", "db_execute", "shell_exec",
    "write_file", "edit_file", "create_directory", "delete_file", "move_file",
    "execute_sql", "git_clone", "git_commit", "git_branch", "rag_add_document",
    "state_set", "graph_goto", "graph_add_correction", "materialize_now", "restore_to",
    "program_call", "run_skill_script",
}


@dataclass
class APIKey:
    """API Key 定义。"""
    key_id: str
    key_hash: str  # 存储哈希，不存储明文
    name: str
    user_id: str
    created_at: float = field(default_factory=time.time)
    expires_at: Optional[float] = None
    last_used_at: Optional[float] = None
    revoked: bool = False
    rate_limit: int = 100  # 每分钟请求数
    daily_limit: int = 10000  # 每日请求数
    usage_today: int = 0
    usage_day: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    # 2026-09-22 安全止血：角色权限。restricted=禁用危险工具，admin=全部工具可用。
    # 已有 Key 无此字段时默认 restricted（安全优先）。
    role: str = "restricted"
    # 限流计数器（内存，单机用）
    _minute_usage: int = field(default=0, repr=False)
    _minute_window: int = field(default=0, repr=False)

    def is_valid(self) -> bool:
        """检查 key 是否有效。"""
        if self.revoked:
            return False
        if self.expires_at and time.time() > self.expires_at:
            return False
        return True

    @property
    def status(self) -> str:
        """状态：active / expired / revoked。"""
        if self.revoked:
            return "revoked"
        if self.expires_at and time.time() > self.expires_at:
            return "expired"
        return "active"

    @property
    def key_prefix(self) -> str:
        """密钥前缀（前 8 字符 + …）。"""
        return f"sk-{self.key_hash[:8]}"

    def to_dict(self) -> Dict[str, Any]:
        """序列化为前端期望的格式。"""
        from datetime import datetime, timezone
        return {
            "id": self.key_id,
            "key_id": self.key_id,
            "name": self.name,
            "user_id": self.user_id,
            "status": self.status,
            "key_prefix": self.key_prefix,
            "created_at": datetime.fromtimestamp(self.created_at, tz=timezone.utc).isoformat(),
            "expires_at": datetime.fromtimestamp(self.expires_at, tz=timezone.utc).isoformat() if self.expires_at else None,
            "last_used_at": datetime.fromtimestamp(self.last_used_at, tz=timezone.utc).isoformat() if self.last_used_at else None,
            "rate_limit": self.rate_limit,
            "daily_limit": self.daily_limit,
            "usage_today": self.usage_today,
            "metadata": self.metadata,
            "role": self.role,
        }

    def check_rate_limit(self) -> bool:
        """检查速率限制（滑动窗口，每分钟）。"""
        now = int(time.time())
        current_minute = now // 60

        # 新的一分钟，重置计数器
        if current_minute != self._minute_window:
            self._minute_window = current_minute
            self._minute_usage = 0

        return self._minute_usage < self.rate_limit

    def check_daily_limit(self) -> bool:
        """检查每日限制。"""
        today = time.strftime("%Y-%m-%d")
        if self.usage_day != today:
            self.usage_day = today
            self.usage_today = 0
        return self.usage_today < self.daily_limit

    def increment_usage(self):
        """增加使用计数。"""
        today = time.strftime("%Y-%m-%d")
        if self.usage_day != today:
            self.usage_day = today
            self.usage_today = 0
        self.usage_today += 1
        self.last_used_at = time.time()

        # 同时增加分钟级计数
        now = int(time.time())
        current_minute = now // 60
        if current_minute != self._minute_window:
            self._minute_window = current_minute
            self._minute_usage = 0
        self._minute_usage += 1


class APIKeyManager:
    """API Key 管理器。"""

    def __init__(self):
        self._keys: Dict[str, APIKey] = {}  # key_id -> APIKey
        self._key_hash_index: Dict[str, str] = {}  # key_hash -> key_id
        self._storage_path = os.path.join(os.getcwd(), "data", "api_keys.json")
        # P2 还债：写操作互斥锁（RLock 允许 rotate_key 内嵌套调用 generate_key 重入）
        self._lock = threading.RLock()
        self._load()

    def _load(self):
        """从 JSON 文件加载 API Keys。"""
        try:
            if os.path.exists(self._storage_path):
                with open(self._storage_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                for kd in data.get("keys", []):
                    api_key = APIKey(**kd)
                    self._keys[api_key.key_id] = api_key
                    self._key_hash_index[api_key.key_hash] = api_key.key_id
        except Exception as e:
            print(f"[api_keys] 加载失败: {e}")

    def _save(self):
        """保存 API Keys 到 JSON 文件。"""
        from pathlib import Path
        path = Path(self._storage_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"keys": [k.__dict__ for k in self._keys.values()]}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def generate_key(
        self,
        name: str,
        user_id: str,
        expires_in_days: Optional[int] = None,
        rate_limit: int = 100,
        daily_limit: int = 10000,
        metadata: Optional[Dict[str, Any]] = None,
        role: str = "restricted",
    ) -> tuple:
        """生成新的 API Key。

        Returns:
            (key_id, plaintext_key) - 明文 key 只返回一次
        """
        key_id = f"key_{secrets.token_hex(8)}"
        plaintext = f"sk-{secrets.token_hex(32)}"
        key_hash = hashlib.sha256(plaintext.encode()).hexdigest()

        expires_at = None
        if expires_in_days:
            expires_at = time.time() + expires_in_days * 86400

        api_key = APIKey(
            key_id=key_id,
            key_hash=key_hash,
            name=name,
            user_id=user_id,
            expires_at=expires_at,
            rate_limit=rate_limit,
            daily_limit=daily_limit,
            metadata=metadata or {},
            role=role if role in ("restricted", "admin") else "restricted",
        )

        with self._lock:
            self._keys[key_id] = api_key
            self._key_hash_index[key_hash] = key_id
            self._save()

        return key_id, plaintext

    def validate_key(self, plaintext_key: str) -> Optional[APIKey]:
        """验证 API Key。

        Args:
            plaintext_key: 明文 key

        Returns:
            有效的 APIKey 对象，无效返回 None
        """
        if not plaintext_key:
            return None

        key_hash = hashlib.sha256(plaintext_key.encode()).hexdigest()
        # 读路径同样加锁：与 generate/revoke/delete 的写互斥，避免读到半更新
        with self._lock:
            key_id = self._key_hash_index.get(key_hash)
            if key_id is None:
                return None

            api_key = self._keys.get(key_id)
            if api_key is None or not api_key.is_valid():
                return None

            # 检查限制（check_daily_limit 会改 usage_today，同锁内完成）
            if not api_key.check_daily_limit():
                return None

            return api_key

    def revoke_key(self, key_id: str) -> bool:
        """撤销 API Key。"""
        with self._lock:
            api_key = self._keys.get(key_id)
            if api_key:
                api_key.revoked = True
                self._save()
                return True
            return False

    def get_key(self, key_id: str) -> Optional[APIKey]:
        """获取 API Key 信息（不包含明文）。"""
        with self._lock:
            return self._keys.get(key_id)

    def list_keys(self, user_id: Optional[str] = None) -> List[APIKey]:
        """列出 API Keys。"""
        with self._lock:
            keys = list(self._keys.values())
        if user_id:
            keys = [k for k in keys if k.user_id == user_id]
        return keys

    def delete_key(self, key_id: str) -> bool:
        """删除 API Key。"""
        with self._lock:
            api_key = self._keys.pop(key_id, None)
            if api_key:
                self._key_hash_index.pop(api_key.key_hash, None)
                self._save()
                return True
            return False

    def update_key(self, key_id: str, **kwargs) -> Optional[APIKey]:
        """更新 API Key 元数据。

        可更新字段：name, rate_limit, daily_limit, metadata
        不可更新：key_id, key_hash, user_id, created_at, plaintext
        """
        api_key = self._keys.get(key_id)
        if api_key is None:
            return None

        with self._lock:
            allowed_fields = {"name", "rate_limit", "daily_limit", "metadata", "role"}
            for field, value in kwargs.items():
                if field in allowed_fields and value is not None:
                    setattr(api_key, field, value)

            self._save()
            return api_key

    def rotate_key(self, key_id: str) -> Optional[tuple]:
        """轮换 API Key（撤销旧密钥，生成新密钥，保留元数据）。

        Returns:
            (new_key_id, new_plaintext_key) - 明文 key 只返回一次
        """
        with self._lock:
            old_key = self._keys.get(key_id)
            if old_key is None:
                return None

            from dataclasses import replace
            new_key_id = f"key_{secrets.token_hex(8)}"
            new_plaintext = f"sk-{secrets.token_hex(32)}"
            new_key = replace(old_key, key_id=new_key_id,
                              key_hash=hashlib.sha256(new_plaintext.encode()).hexdigest(),
                              name=f"{old_key.name} (rotated)", revoked=False,
                              created_at=time.time(), last_used_at=None,
                              metadata={**old_key.metadata, "rotated_from": key_id})
            self._keys[new_key_id] = new_key
            self._key_hash_index[new_key.key_hash] = new_key_id
            was_revoked = old_key.revoked
            old_key.revoked = True
            try:
                self._save()
            except BaseException:
                old_key.revoked = was_revoked
                self._keys.pop(new_key_id, None)
                self._key_hash_index.pop(new_key.key_hash, None)
                raise

            return new_key_id, new_plaintext


# 全局实例
_api_key_manager: Optional[APIKeyManager] = None


def get_api_key_manager() -> APIKeyManager:
    """获取全局 API Key 管理器。"""
    global _api_key_manager
    if _api_key_manager is None:
        _api_key_manager = APIKeyManager()
    return _api_key_manager
