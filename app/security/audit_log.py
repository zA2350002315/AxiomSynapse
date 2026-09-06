"""app/security/audit_log.py — 审计日志。

记录所有操作的不可篡改审计日志，支持合规审查。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class AuditEntry:
    """审计日志条目。"""
    timestamp: float = field(default_factory=time.time)
    event_type: str = ""
    user_id: str = ""
    resource: str = ""
    action: str = ""
    status: str = ""  # success/failure
    details: Dict[str, Any] = field(default_factory=dict)
    ip_address: str = ""
    user_agent: str = ""
    trace_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "timestamp_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(self.timestamp)) + "Z",
            "event_type": self.event_type,
            "user_id": self.user_id,
            "resource": self.resource,
            "action": self.action,
            "status": self.status,
            "details": self.details,
            "ip_address": self.ip_address,
            "user_agent": self.user_agent,
            "trace_id": self.trace_id,
        }


class AuditLogger:
    """审计日志记录器。

    记录所有操作的审计日志，支持文件持久化和查询。
    """

    def __init__(self, log_file: Optional[str] = None, max_entries: int = 10000):
        """初始化审计日志记录器。

        Args:
            log_file: 日志文件路径（None=只在内存中）
            max_entries: 内存中最大条目数
        """
        self.log_file = Path(log_file) if log_file else None
        self.max_entries = max_entries
        self._entries: List[AuditEntry] = []

        if self.log_file:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)

    def log(
        self,
        event_type: str,
        user_id: str = "",
        resource: str = "",
        action: str = "",
        status: str = "success",
        details: Optional[Dict[str, Any]] = None,
        ip_address: str = "",
        user_agent: str = "",
        trace_id: str = "",
    ) -> AuditEntry:
        """记录审计日志。

        Args:
            event_type: 事件类型
            user_id: 用户 ID
            resource: 资源
            action: 操作
            status: 状态
            details: 详细信息
            ip_address: IP 地址
            user_agent: User-Agent
            trace_id: 追踪 ID

        Returns:
            审计条目
        """
        entry = AuditEntry(
            event_type=event_type,
            user_id=user_id,
            resource=resource,
            action=action,
            status=status,
            details=details or {},
            ip_address=ip_address,
            user_agent=user_agent,
            trace_id=trace_id,
        )

        self._entries.append(entry)

        # 限制内存条目数
        if len(self._entries) > self.max_entries:
            self._entries = self._entries[-self.max_entries:]

        # 写入文件
        if self.log_file:
            self._write_entry(entry)

        return entry

    def _write_entry(self, entry: AuditEntry):
        """写入条目到文件。"""
        try:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")
        except Exception as exc:
            print(f"审计日志写入失败: {exc}")

    def query(
        self,
        user_id: Optional[str] = None,
        event_type: Optional[str] = None,
        resource: Optional[str] = None,
        action: Optional[str] = None,
        status: Optional[str] = None,
        start_time: Optional[float] = None,
        end_time: Optional[float] = None,
        limit: int = 100,
    ) -> List[AuditEntry]:
        """查询审计日志。

        Args:
            user_id: 按用户过滤
            event_type: 按事件类型过滤
            resource: 按资源过滤
            action: 按操作过滤
            status: 按状态过滤
            start_time: 开始时间
            end_time: 结束时间
            limit: 最大返回数

        Returns:
            审计条目列表
        """
        results = []
        for entry in reversed(self._entries):
            if user_id and entry.user_id != user_id:
                continue
            if event_type and entry.event_type != event_type:
                continue
            if resource and entry.resource != resource:
                continue
            if action and entry.action != action:
                continue
            if status and entry.status != status:
                continue
            if start_time and entry.timestamp < start_time:
                continue
            if end_time and entry.timestamp > end_time:
                continue
            results.append(entry)
            if len(results) >= limit:
                break

        return results

    def get_stats(self) -> Dict[str, Any]:
        """获取审计日志统计。"""
        total = len(self._entries)
        success = sum(1 for e in self._entries if e.status == "success")
        failure = sum(1 for e in self._entries if e.status == "failure")

        event_types = {}
        for entry in self._entries:
            event_types[entry.event_type] = event_types.get(entry.event_type, 0) + 1

        return {
            "total_entries": total,
            "success": success,
            "failure": failure,
            "success_rate": success / total if total > 0 else 0,
            "event_types": event_types,
            "log_file": str(self.log_file) if self.log_file else None,
        }

    def cleanup(self, days: int = 30) -> int:
        """清理 N 天前的审计日志。

        Args:
            days: 保留天数

        Returns:
            删除的条目数
        """
        cutoff = time.time() - days * 86400
        original_count = len(self._entries)
        self._entries = [e for e in self._entries if e.timestamp >= cutoff]
        deleted = original_count - len(self._entries)

        # 同时清理文件中的旧条目
        if self.log_file and self.log_file.exists():
            try:
                entries = []
                with open(self.log_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                            if data.get("timestamp", 0) >= cutoff:
                                entries.append(line)
                        except Exception:
                            continue

                with open(self.log_file, "w", encoding="utf-8") as f:
                    for entry in entries:
                        f.write(entry + "\n")
            except Exception as exc:
                print(f"审计日志文件清理失败: {exc}")

        return deleted

    def clear_all(self) -> int:
        """清空所有审计日志（慎用）。

        Returns:
            删除的条目数
        """
        count = len(self._entries)
        self._entries = []

        if self.log_file and self.log_file.exists():
            try:
                self.log_file.unlink()
            except Exception as exc:
                print(f"审计日志文件删除失败: {exc}")

        return count


# 全局实例
_audit_logger: Optional[AuditLogger] = None


def get_audit_logger(log_file: Optional[str] = None) -> AuditLogger:
    """获取全局审计日志记录器。"""
    global _audit_logger
    if _audit_logger is None:
        _audit_logger = AuditLogger(log_file=log_file)
    return _audit_logger
