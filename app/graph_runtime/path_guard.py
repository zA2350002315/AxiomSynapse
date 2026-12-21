"""graph_runtime/path_guard.py — 工具边界路径契约。"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

_WIN_ABS_RE = re.compile(r'^[A-Za-z]:[\\/]')

_PATH_ARG_SUFFIXES = ("path", "paths", "file", "filename", "filepath",
                      "directory", "folder", "dir")
_INPUT_VERBS = ("run", "validate", "read", "load", "open", "fetch", "get",
                "upload", "check", "convert", "analyze", "execute", "play",
                "render", "query", "search", "list")

def _workspace_base() -> Path:
    try:
        from app.infra.sandbox import _workdir
        return _workdir().resolve()
    except Exception:  # noqa: BLE001
        return Path.cwd().resolve()

def normalize_path_args(action: str, args: Dict[str, Any]) -> Optional[str]:
    """归一化路径参数 → (按当前工作区 _workdir() 绝对化，原地修改 args)；返回拒绝理由（None=放行）。"""
    is_input = any(v in action.lower() for v in _INPUT_VERBS)
    base = _workspace_base()
    for k, v in list(args.items()):
        kl = str(k).lower()
        if not any(kl == s or kl.endswith("_" + s) for s in _PATH_ARG_SUFFIXES):
            continue
        items = v if isinstance(v, list) else [v]
        out = []
        for x in items:
            s = str(x or "").strip()
            if (not s or "://" in s or os.path.isabs(s) or s.startswith("~") or _WIN_ABS_RE.match(s)):
                out.append(x)
                continue
            abs_p = str((base / s).resolve())
            out.append(abs_p)
            if is_input and not os.path.exists(abs_p):
                args[k] = out if isinstance(v, list) else out[0]  # 拒绝时也回写绝对路径（错误信息可复制）
                return (f"文件不存在：{abs_p}。注意三套文件视角：code_exec 沙箱内写出的"
                        "文件对外部工具不可见——请先用 write 工具把文件写到真实文件系统"
                        "（建议绝对路径），再调用本工具。")
        args[k] = out if isinstance(v, list) else out[0]
    return None
