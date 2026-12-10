"""Validate single path components before writing beneath an application directory."""
from pathlib import Path, PureWindowsPath


def child_path(root, *parts):
    base = Path(root).resolve()
    target = base
    for part in parts:
        if (not isinstance(part, str) or not part or part in (".", "..")
                or any(c in part for c in '\\/:*?"<>|\0')
                or part.rstrip(". ") != part or PureWindowsPath(part).is_reserved()):
            raise ValueError("无效的文件名或标识符")
        target = target / part
        if not target.resolve().is_relative_to(base):
            raise ValueError("路径超出存储目录")
    return target
