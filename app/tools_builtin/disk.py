"""disk.py — 只读磁盘垃圾扫描（L0），主 Agent 内建工具。

为什么需要它：清理类需求的第一步是"报出真实大小"，但让 LLM 现写 PowerShell
递归统计既慢又容易因权限报错而直接放弃。这里用标准库确定性扫描常见垃圾位置，
带总时限、跳过无权限目录与重解析点，返回结构化结果。**只扫描、不删除**——
清理是另一个需用户确认的步骤；回收站/个人目录默认只报告、不建议自动删。
"""
from __future__ import annotations

import json
import os
import shutil
import time
from typing import Dict, List, Optional

from app.services.structured import ToolContext

# 单次扫描总时限（秒）：到点即收尾，避免遍历超大目录把工具拖到超时
_DEADLINE_S = 20.0
# 单目录递归的最大条目数（保护）
_HARD_CAP_ENTRIES = 200000


def _dir_size(path: str, deadline: float, counter: List[int]) -> int:
    """递归求目录字节数。跳过无权限项/符号链接/重解析点，到 deadline 即停。"""
    total = 0
    stack = [path]
    while stack:
        if (time.monotonic() >= deadline) or (counter[0] >= _HARD_CAP_ENTRIES):
            break
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    counter[0] += 1
                    try:
                        if e.is_symlink() or e.is_junction():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            # 重解析点（junction/挂载点）不递归，防环与跨盘
                            if getattr(e, "is_junction", lambda: False)():
                                continue
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except (OSError, PermissionError):
                        continue
        except (OSError, PermissionError):
            continue
    return total


def _env(*names: str) -> Optional[str]:
    for n in names:
        v = os.environ.get(n)
        if v:
            return v
    return None


def _human(n: int) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if f < 1024 or unit == "TB":
            return f"{f:.1f}{unit}" if unit != "B" else f"{int(f)}B"
        f /= 1024
    return f"{f:.1f}TB"


# 扫描清单：(类别, 路径, 风险级, 是否默认可安全清理)
def _targets(drive: str) -> List[Dict[str, object]]:
    local = _env("LOCALAPPDATA") or ""
    appdata = _env("APPDATA") or ""
    userprof = _env("USERPROFILE") or ""
    windir = _env("WINDIR") or (drive + "\\Windows")
    targets: List[Dict[str, object]] = [
        {"category": "用户临时文件", "path": os.path.join(local, "Temp"),
         "risk": "L1", "safe": True},
        {"category": "系统临时文件", "path": os.path.join(windir, "Temp"),
         "risk": "L1", "safe": True},
        {"category": "Windows 更新下载缓存",
         "path": os.path.join(windir, "SoftwareDistribution", "Download"),
         "risk": "L1", "safe": True},
        {"category": "缩略图缓存",
         "path": os.path.join(local, "Microsoft", "Windows", "Explorer"),
         "risk": "L1", "safe": True},
        {"category": "Edge 浏览器缓存",
         "path": os.path.join(local, "Microsoft", "Edge", "User Data", "Default", "Cache"),
         "risk": "L1", "safe": True},
        {"category": "Chrome 浏览器缓存",
         "path": os.path.join(local, "Google", "Chrome", "User Data", "Default", "Cache"),
         "risk": "L1", "safe": True},
        {"category": "pip 缓存", "path": os.path.join(local, "pip", "Cache"),
         "risk": "L1", "safe": True},
        {"category": "npm 缓存",
         "path": _env("APPDATA") and os.path.join(appdata, "npm-cache"),
         "risk": "L1", "safe": True},
        # 回收站：不可逆（用户的后悔药），只报告、默认不建议自动清
        {"category": "回收站", "path": os.path.join(drive, "$Recycle.Bin"),
         "risk": "不可逆", "safe": False},
        # Windows.old：回退旧系统唯一途径，只报告
        {"category": "旧系统备份 Windows.old", "path": os.path.join(drive, "Windows.old"),
         "risk": "不可逆", "safe": False},
    ]
    return [t for t in targets if t.get("path") and userprof]


def scan_disk_junk(ctx: ToolContext, drive: str = "C:", scan_recycle: bool = False) -> str:
    """只读扫描常见垃圾目录并统计真实大小（L0，不删除任何文件）。

    Args:
        drive: 盘符，默认 "C:"。
        scan_recycle: 是否连回收站/Windows.old 一并统计大小（默认也统计其大小，
            但会标注"不可逆、默认不自动清理"）。
    Returns:
        JSON 文本：各目录类别/路径/大小/风险级 + 合计 + 磁盘总容量/可用空间。
    """
    drive = (drive or "C:").rstrip("\\/")
    if not drive.endswith(":"):
        drive += ":"
    root = drive + "\\"

    try:
        du = shutil.disk_usage(root)
        disk = {"total": du.total, "used": du.used, "free": du.free,
                "total_h": _human(du.total), "free_h": _human(du.free)}
    except OSError as e:
        return json.dumps({"ok": False, "error": f"无法访问 {root}: {e}"},
                          ensure_ascii=False)

    start = time.monotonic()
    deadline = start + _DEADLINE_S
    counter = [0]
    findings: List[Dict[str, object]] = []
    cleanable_total = 0
    timed_out = False

    for t in _targets(drive):
        p = str(t["path"])
        irreversible = t["risk"] == "不可逆"
        if irreversible and not scan_recycle:
            # 默认仍给大小（用户想知道占多少），但标记不自动清
            pass
        if not os.path.exists(p):
            continue
        size = _dir_size(p, deadline, counter)
        item = {
            "category": t["category"], "path": p,
            "size": size, "size_h": _human(size),
            "risk": t["risk"], "safe_to_auto_clean": bool(t["safe"]),
        }
        findings.append(item)
        if t["safe"]:
            cleanable_total += size
        if time.monotonic() >= deadline:
            timed_out = True
            break

    findings.sort(key=lambda x: int(x["size"]), reverse=True)
    payload = {
        "ok": True,
        "drive": drive,
        "disk": disk,
        "findings": findings,
        "cleanable_total": cleanable_total,
        "cleanable_total_h": _human(cleanable_total),
        "note": "本结果为只读扫描，未删除任何文件；清理需用户逐项确认。"
                "回收站/Windows.old 不可逆，默认不自动清理。",
        "timed_out": timed_out,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
