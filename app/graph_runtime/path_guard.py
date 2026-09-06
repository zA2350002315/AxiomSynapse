"""graph_runtime/path_guard.py — 工具边界路径契约。

模型有多套文件视角（code_exec 沙箱 / write 真实 FS / MCP 进程 CWD），
工具边界没有统一裁决 → 相对路径/沙箱内文件落到外部工具眼里 = 文件不存在死胡同。

契约：凡参数键是路径语义（*_path/paths/file/filename/dir/folder...），一律归一化到
引擎真实文件系统的绝对路径；输入类动词的工具（run/read/load/upload/...）还做
存在性前置检查并给可行动错误；输出类动词（write/save/create/export/...）豁免。
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional

# Windows 风格绝对路径（C:/ 或 C:\），跨平台识别——Linux 上 os.path.isabs 不认 C: 盘
_WIN_ABS_RE = re.compile(r'^[A-Za-z]:[\\/]')

_PATH_ARG_SUFFIXES = ("path", "paths", "file", "filename", "filepath",
                      "directory", "folder", "dir")
_INPUT_VERBS = ("run", "validate", "read", "load", "open", "fetch", "get",
                "upload", "check", "convert", "analyze", "execute", "play",
                "render", "query", "search", "list")


def normalize_path_args(action: str, args: Dict[str, Any]) -> Optional[str]:
    """归一化路径参数 → (绝对化后的 args 原地修改)；返回拒绝理由（None=放行）。"""
    is_input = any(v in action.lower() for v in _INPUT_VERBS)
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
            abs_p = os.path.abspath(s)  # 引擎 cwd == MCP 进程 cwd，解析语义不变
            out.append(abs_p)
            if is_input and not os.path.exists(abs_p):
                args[k] = out if isinstance(v, list) else out[0]  # 拒绝时也回写绝对路径（错误信息可复制）
                return ("文件不存在：{abs_p}。注意三套文件视角：code_exec 沙箱内写出的"
                        "文件对外部工具不可见——请先用 write 工具把文件写到真实文件系统"
                        "（建议绝对路径），再调用本工具。")
        args[k] = out if isinstance(v, list) else out[0]
    return None
