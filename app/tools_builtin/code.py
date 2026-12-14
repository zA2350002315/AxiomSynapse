"""code.py — 统一工作区文件与代码工具（read_file/edit_file/write_file/delete_file/move_file/grep/glob）。

所有相对路径统一按 ``app.infra.sandbox._workdir()`` 解析，彻底消除相对路径分裂。
兼容别名 ``read_file_lines`` / ``grep_code`` / ``glob_files`` / ``create_directory`` 保留供历史程序回放。
"""
from __future__ import annotations

import ast
import difflib
import fnmatch
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


_SKIP_DIRS = {
    "node_modules", ".venv", "venv", "__pycache__", ".git", "dist",
    "build", ".workbuddy", ".cache", "out", "tool_outputs", ".idea", ".vscode",
}


def _read_jail_enabled() -> bool:
    """访客读隔离：SA_READ_JAIL=1 或配置 misc.read_jail 任一开启即生效。"""
    if os.environ.get("SA_READ_JAIL") == "1":
        return True
    try:
        from app.config import get_config
        return bool(get_config().misc.read_jail)
    except Exception:  # noqa: BLE001
        return False


def _resolve_workspace_path(path: str, *, check_read_jail: bool = False) -> Path:
    """将相对路径统一解析到当前工作区 ``sandbox._workdir()``，支持 ``~`` 展开。"""
    from app.infra import sandbox

    wd = sandbox._workdir().resolve()
    raw = Path(str(path or ".")).expanduser()
    resolved = raw.resolve() if raw.is_absolute() else (wd / raw).resolve()
    if check_read_jail and _read_jail_enabled():
        try:
            resolved.relative_to(wd)
        except ValueError as exc:
            raise PermissionError(f"路径越界（访客模式仅允许工作区内访问）: {path}") from exc
    return resolved


def _check_syntax(fp: Path, text: str) -> str:
    """零依赖自动语法校验（.py 用 ast.parse，.json 用 json.loads）。"""
    ext = fp.suffix.lower()
    if ext == ".py":
        try:
            ast.parse(text, filename=str(fp))
            return ""
        except SyntaxError as exc:
            return f"\n[语法警告 .py] 第 {exc.lineno} 行第 {exc.offset} 列：{exc.msg}"
    if ext == ".json":
        try:
            json.loads(text)
            return ""
        except json.JSONDecodeError as exc:
            return f"\n[语法警告 .json] 第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}"
    return ""


def _nearest_snippet(text: str, needle: str) -> str:
    """当 old_text 未命中时，定位最相似的邻近行片段帮助模型一次修正。"""
    lines = text.splitlines()
    first_nonempty = next((ln.strip() for ln in (needle or "").splitlines() if ln.strip()), "")
    if not first_nonempty or not lines:
        return ""
    best_idx, best_ratio = -1, 0.0
    for idx, line in enumerate(lines):
        ratio = difflib.SequenceMatcher(None, first_nonempty, line.strip()).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_idx = idx
    if best_idx < 0 or best_ratio < 0.35:
        return ""
    start = max(0, best_idx - 2)
    end = min(len(lines), best_idx + 4)
    snippet = "\n".join(f"{i + 1:>5}| {lines[i][:200]}" for i in range(start, end))
    return f"\n最接近片段（第 {start + 1}-{end} 行，相似度 {best_ratio:.0%}）：\n{snippet}"


def _format_diff(old_text: str, new_text: str, filename: str, max_lines: int = 60) -> str:
    diff_lines = list(difflib.unified_diff(
        old_text.splitlines(),
        new_text.splitlines(),
        fromfile=f"a/{filename}",
        tofile=f"b/{filename}",
        lineterm="",
        n=2,
    ))
    if not diff_lines:
        return ""
    if len(diff_lines) > max_lines:
        diff_lines = diff_lines[:max_lines] + [f"...（diff 截断，共 {len(diff_lines)} 行）"]
    return "\n" + "\n".join(diff_lines)


def grep(
    pattern: str,
    path: str = ".",
    glob: str = "",
    ignore_case: bool = False,
    context_lines: int = 0,
    files_only: bool = False,
    max_results: int = 60,
) -> str:
    """在工作区或指定路径内做正则检索（优先调用本机 ripgrep，缺失时 Python 兜底）。

    Args:
        pattern: 正则表达式或普通子串。
        path: 起始目录或单个文件（默认当前工作区 "."）。
        glob: 可选文件名过滤（如 "*.py"、"*.tsx"）。
        ignore_case: 是否忽略大小写。
        context_lines: 命中行前后附带的上下文行数（0-5）。
        files_only: True 时仅返回命中文件路径列表。
        max_results: 最多返回条数（默认 60，上限 200）。
    """
    pat = (pattern or "").strip()
    if not pat:
        return "[grep] pattern 不能为空"
    max_results = max(1, min(int(max_results or 60), 200))
    ctx_n = max(0, min(int(context_lines or 0), 5))
    try:
        base_path = _resolve_workspace_path(path, check_read_jail=True)
    except PermissionError as exc:
        return f"[grep] {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"[grep] 非法路径: {exc}"
    if not base_path.exists():
        return f"[grep] 路径不存在: {path}"
    try:
        rx = re.compile(pat, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        return f"[grep] 正则非法: {exc}"

    project_root = Path(__file__).resolve().parents[2]
    rg_exe = shutil.which("rg") or str(project_root / "bin" / "rg.exe")
    base = str(base_path)

    lines: List[str] = []
    engine = "python-fallback"
    if os.path.isfile(rg_exe):
        cmd = [
            rg_exe, "--no-heading", "--max-columns", "200",
            "--glob", "!node_modules/**", "--glob", "!.git/**", "--glob", "!.venv/**",
            "--glob", "!__pycache__/**", "--glob", "!dist/**", "--glob", "!tool_outputs/**",
        ]
        if files_only:
            cmd.append("-l")
        else:
            cmd += ["-n", "-m", "80"]
            if ctx_n > 0:
                cmd += ["-C", str(ctx_n)]
        if ignore_case:
            cmd.append("-i")
        if glob:
            cmd += ["--glob", glob]
        cmd += ["-e", pat, base]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30,
            )
            if proc.returncode in (0, 1):
                engine = "ripgrep"
                lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
        except Exception:  # noqa: BLE001
            pass

    if not lines and engine == "python-fallback":
        def _scan_file(fp: str) -> None:
            if len(lines) >= max_results:
                return
            if glob and not fnmatch.fnmatch(os.path.basename(fp), glob):
                return
            try:
                if os.path.getsize(fp) > 2_000_000:
                    return
                raw_lines = Path(fp).read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                return
            if files_only:
                if any(rx.search(ln) for ln in raw_lines):
                    lines.append(fp)
                return
            matched_idx = [i for i, ln in enumerate(raw_lines) if rx.search(ln)]
            if not matched_idx:
                return
            emitted: set[int] = set()
            for idx in matched_idx:
                lo = max(0, idx - ctx_n)
                hi = min(len(raw_lines), idx + ctx_n + 1)
                for j in range(lo, hi):
                    if j in emitted:
                        continue
                    emitted.add(j)
                    sep = ":" if j == idx else "-"
                    lines.append(f"{fp}{sep}{j + 1}{sep} {raw_lines[j].rstrip()[:200]}")
                    if len(lines) >= max_results:
                        return

        if base_path.is_file():
            _scan_file(base)
        else:
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
                for fname in filenames:
                    if len(lines) >= max_results:
                        break
                    _scan_file(os.path.join(dirpath, fname))

    shown = lines[:max_results]
    if not shown:
        return f"[grep/{engine}] 无命中：pattern={pattern!r} path={path}"
    head = f"[grep/{engine}] 命中 {len(lines)} 条（显示前 {len(shown)} 条）："
    more = "\n…（结果截断，请缩小 pattern/path 或调大 max_results）" if len(lines) > len(shown) else ""
    return head + "\n" + "\n".join(shown) + more


def grep_code(pattern: str, path: str = ".", glob: str = "", ignore_case: bool = False,
              max_results: int = 60) -> str:
    """兼容别名：转发至 grep。"""
    return grep(pattern=pattern, path=path, glob=glob, ignore_case=ignore_case, max_results=max_results)


def read_file(path: str, start_line: Optional[int] = None, end_line: Optional[int] = None) -> str:
    """读取文件内容，支持按行号范围分段精读（相对路径基于当前工作区）。

    Args:
        path: 绝对路径或相对当前工作区的路径。
        start_line: 可选起始行号（从 1 开始）；传入时返回带行号片段。
        end_line: 可选结束行号（含，单次上限 400 行）。
    """
    from synapse_agent.tools import tool_error

    try:
        fp = _resolve_workspace_path(path, check_read_jail=True)
    except PermissionError as exc:
        return f"[read_file] {exc}"
    except Exception as exc:  # noqa: BLE001
        return tool_error("invalid_params", f"read_file 非法路径：{exc}")
    if not fp.is_file():
        return f"[read_file] 文件不存在：{fp}"
    try:
        text = fp.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"[read_file] 读取失败：{exc}"

    if start_line is None and end_line is None:
        if len(text) <= 30000:
            return text
        lines = text.splitlines()
        total = len(lines)
        seg = lines[:200]
        body = "\n".join(f"{i + 1:>5}| {s[:240]}" for i, s in enumerate(seg))
        return (f"[read_file] {fp} 共 {total} 行（{len(text)} 字符，默认展示 1-{len(seg)} 行；"
                f"请用 start_line={len(seg) + 1} 续读）：\n{body}")

    lines = text.splitlines()
    total = len(lines)
    s_line = max(1, int(start_line or 1))
    if end_line is not None:
        e_line = max(s_line, min(int(end_line), s_line + 399))
    else:
        e_line = s_line + 199
    seg = lines[s_line - 1: e_line]
    if not seg:
        return f"[read_file] start_line={s_line} 超出文件末尾（共 {total} 行）"
    actual_end = s_line - 1 + len(seg)
    body = "\n".join(f"{s_line + i:>5}| {s[:240]}" for i, s in enumerate(seg))
    more = "" if actual_end >= total else f" 未读完：用 start_line={actual_end + 1} 继续读"
    return f"[read_file] {fp} 共 {total} 行 · 本段 {s_line}-{actual_end}{more}\n{body}"


def read_file_lines(path: str, offset: int = 1, limit: int = 200) -> str:
    """兼容别名：按行号窗口读取文件片段（转发至统一工作区解析）。"""
    off = max(1, int(offset or 1))
    lim = max(1, min(int(limit or 200), 400))
    res = read_file(path, start_line=off, end_line=off + lim - 1)
    return res.replace("[read_file]", "[read_file_lines]", 1)


def edit_file(
    path: str,
    old_text: str = "",
    new_text: str = "",
    edits: Optional[List[Dict[str, str]]] = None,
    occurrence: int = 0,
) -> str:
    """原子精确编辑文件：支持单处替换或 ``edits`` 多块原子替换，附 unified diff 与 .py/.json 自动语法校验。

    Args:
        path: 文件路径（相对当前工作区或绝对路径）。
        old_text: 单处替换的原文（逐字符匹配，含缩进与换行）。
        new_text: 单处替换的新文本。
        edits: 可选多块原子编辑列表，每项为 ``{"old_text": "...", "new_text": "..."}``；任一块失败整批回滚。
        occurrence: 单处替换命中多处时指定第几处（0=必须唯一命中）。
    """
    from app.memory import file_snapshot

    try:
        fp = _resolve_workspace_path(path)
    except Exception as exc:  # noqa: BLE001
        return f"[edit_file] 非法路径: {exc}"
    if not fp.is_file():
        return f"[edit_file] 文件不存在: {path}"
    try:
        original = fp.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        return f"[edit_file] 读取失败: {exc}"

    blocks: List[Dict[str, Any]] = []
    if edits is not None:
        if not isinstance(edits, list) or not edits:
            return "[edit_file] edits 必须为非空列表"
        for item in edits:
            if not isinstance(item, dict) or "old_text" not in item or "new_text" not in item:
                return "[edit_file] edits 每项必须包含 old_text 与 new_text"
            blocks.append({
                "old_text": str(item.get("old_text") or ""),
                "new_text": str(item.get("new_text") or ""),
                "occurrence": int(item.get("occurrence", 0) or 0),
            })
    else:
        if (old_text or "") == (new_text or ""):
            return "[edit_file] old_text 与 new_text 相同，无需修改"
        blocks.append({
            "old_text": old_text or "",
            "new_text": new_text or "",
            "occurrence": max(0, int(occurrence or 0)),
        })

    # 原子预演：所有编辑块全部校验通过后才写盘
    buf = original
    applied_lines: List[int] = []
    for b_idx, blk in enumerate(blocks, 1):
        ot, nt, occ = blk["old_text"], blk["new_text"], blk["occurrence"]
        if not ot:
            return f"[edit_file] 第 {b_idx} 块 old_text 不能为空（未写入任何更改）"
        n = buf.count(ot)
        if n == 0:
            hint = _nearest_snippet(buf, ot)
            return (f"[edit_file] 第 {b_idx} 块 old_text 未命中（未写入任何更改，须与文件逐字符匹配）。"
                    f"请先 read_file 查看目标行{hint}")
        if occ == 0 and n > 1:
            hits, pos = [], 0
            while len(hits) < 5:
                idx = buf.find(ot, pos)
                if idx == -1:
                    break
                hits.append(buf.count("\n", 0, idx) + 1)
                pos = idx + len(ot)
            return (f"[edit_file] 第 {b_idx} 块 old_text 命中 {n} 处（行号 {hits}…），非唯一（未写入任何更改）。"
                    f"请扩大上下文或指定 occurrence")
        idx, pos = -1, 0
        for _ in range(occ if occ > 0 else 1):
            idx = buf.find(ot, pos)
            if idx == -1:
                break
            pos = idx + len(ot)
        if idx == -1:
            return f"[edit_file] 第 {b_idx} 块的第 {occ} 处命中不存在（共 {n} 处，未写入任何更改）"
        line_no = buf.count("\n", 0, idx) + 1
        applied_lines.append(line_no)
        buf = buf[:idx] + nt + buf[idx + len(ot):]

    file_snapshot.snapshot_target(fp, "edit")
    try:
        fp.write_text(buf, encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        return f"[edit_file] 写回失败: {exc}"

    diff_txt = _format_diff(original, buf, fp.name)
    syntax_warn = _check_syntax(fp, buf)
    summary = (
        f"[edit_file] 已原子应用 {len(blocks)} 处编辑（第 {applied_lines} 行起）：{fp}"
        if len(blocks) > 1
        else f"[edit_file] 已替换（第 {applied_lines[0]} 行起）：{fp}"
    )
    return summary + diff_txt + syntax_warn


def glob(pattern: str, path: str = ".") -> str:
    """按文件名通配模式查找工作区文件（如 ``**/*.py``、``frontend/src/**/*.tsx``）。

    Args:
        pattern: glob 模式（相对 path，支持 ``**`` 跨目录）。
        path: 起始目录（默认当前工作区 "."）。
    """
    pat = (pattern or "").strip()
    if not pat:
        return "[glob] pattern 不能为空"
    try:
        base = _resolve_workspace_path(path, check_read_jail=True)
    except PermissionError as exc:
        return f"[glob] {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"[glob] 非法路径: {exc}"
    if not base.exists():
        return f"[glob] 路径不存在: {path}"
    hits: List[Path] = []
    try:
        for f in base.glob(pat):
            if not f.is_file():
                continue
            if set(f.parts) & _SKIP_DIRS:
                continue
            hits.append(f)
            if len(hits) >= 400:
                break
    except Exception as exc:  # noqa: BLE001
        return f"[glob] 查找失败: {exc}"
    if not hits:
        return f"[glob] 无命中: {pattern}"
    hits.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    out = [f"{time.strftime('%m-%d %H:%M', time.localtime(f.stat().st_mtime))}  {f}"
           for f in hits[:100]]
    return f"[glob] 命中 {len(hits)} 个（按修改时间倒序，显示前 {len(out)}）:\n" + "\n".join(out)


def glob_files(pattern: str, path: str = ".") -> str:
    """兼容别名：转发至 glob。"""
    return glob(pattern=pattern, path=path).replace("[glob]", "[glob_files]", 1)


def delete_file(path: str, recursive: bool = False, dry_run: bool = False) -> str:
    """删除文件或目录（相对路径基于当前工作区；删除前自动快照）。

    Args:
        path: 绝对路径或相对当前工作区的路径。
        recursive: 删除非空目录时置 True。
        dry_run: True 时仅预览将删除内容，不执行。
    """
    from app.memory import file_snapshot
    from synapse_agent.tools import tool_error

    try:
        p = _resolve_workspace_path(path)
    except Exception as exc:  # noqa: BLE001
        return tool_error("invalid_params", f"delete_file 非法路径：{exc}")
    if not p.exists():
        return f"[delete_file] 目标已不存在（幂等成功，无需操作）：{p}"
    if dry_run:
        if p.is_dir():
            n = sum(1 for _ in p.rglob("*") if _.is_file())
            return f"[delete_file] dry_run：将递归删除目录 {p}（含 {n} 个文件），未执行"
        size = p.stat().st_size if p.is_file() else 0
        return f"[delete_file] dry_run：将删除文件 {p}（{size} 字节），未执行"
    if p.is_dir():
        if not recursive:
            return f"[delete_file] {p} 是目录，删除需置 recursive=true（会递归删除整个目录树，慎用）"
        file_snapshot.snapshot_target(p, "delete")
        try:
            for f in sorted(p.rglob("*"), reverse=True):
                if f.is_dir():
                    f.rmdir()
                else:
                    f.unlink()
            p.rmdir()
            return f"[delete_file] 已删除目录：{p}"
        except OSError as exc:
            return f"[delete_file] 目录删除失败（可能被占用）：{exc}"
    file_snapshot.snapshot_target(p, "delete")
    try:
        p.unlink()
        return f"[delete_file] 已删除：{p}"
    except OSError as exc:
        return f"[delete_file] 删除失败（文件可能被占用）：{exc}"


def write_file(path: str, content: str) -> str:
    """写入文件（创建或覆盖，父目录自动创建，写入前自动快照，并执行 .py/.json 语法校验）。

    Args:
        path: 绝对路径或相对当前工作区的路径。
        content: 要写入的文本内容。
    """
    from app.memory import file_snapshot
    from synapse_agent.tools import tool_error

    try:
        p = _resolve_workspace_path(path)
    except Exception as exc:  # noqa: BLE001
        return tool_error("invalid_params", f"write_file 非法路径：{exc}")
    file_snapshot.snapshot_target(p, "write")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        syntax_warn = _check_syntax(p, content)
        return f"[write_file] 已写入 {p}（{len(content)} 字符）{syntax_warn}"
    except OSError as exc:
        return f"[write_file] 写入失败：{exc}"


def move_file(source: str, destination: str) -> str:
    """移动或重命名文件/目录（相对路径基于当前工作区）。

    Args:
        source: 源路径。
        destination: 目标路径。
    """
    from app.memory import file_snapshot
    from synapse_agent.tools import tool_error

    try:
        src = _resolve_workspace_path(source)
        dst = _resolve_workspace_path(destination)
    except Exception as exc:  # noqa: BLE001
        return tool_error("invalid_params", f"move_file 非法路径：{exc}")
    if not src.exists():
        return f"[move_file] 源不存在：{src}"
    file_snapshot.snapshot_target(src, "move")
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            if dst.is_dir() and src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)
                shutil.rmtree(src)
            else:
                shutil.copy2(src, dst)
                src.unlink()
        else:
            shutil.move(str(src), str(dst))
        return f"[move_file] 已移动：{src} → {dst}"
    except OSError as exc:
        return f"[move_file] 移动失败：{exc}"


def create_directory(path: str) -> str:
    """兼容工具：创建目录（含父目录，幂等）。"""
    from synapse_agent.tools import tool_error

    try:
        p = _resolve_workspace_path(path)
    except Exception as exc:  # noqa: BLE001
        return tool_error("invalid_params", f"create_directory 非法路径：{exc}")
    try:
        p.mkdir(parents=True, exist_ok=True)
        return f"[create_directory] 已确保目录存在：{p}"
    except OSError as exc:
        return f"[create_directory] 创建失败：{exc}"
