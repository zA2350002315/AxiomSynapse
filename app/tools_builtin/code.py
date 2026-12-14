"""code.py — 代码工具（grep/read/edit/glob/delete）。

代码定位与编辑专用工具：grep_code 正则检索 → read_file_lines 行号窗口精读 → edit_file 精确替换。
glob_files 按文件名通配查找；delete_file 唯一文件删除通道（沙箱禁止 remove/unlink）。
"""
from __future__ import annotations


def _read_jail_enabled() -> bool:
    """访客读隔离：SA_READ_JAIL=1（既有环境变量契约）或配置 misc.read_jail
    （SA_MISC__READ_JAIL，2026-09-11 接线，原为死配置）任一开启即生效。"""
    import os as _os
    if _os.environ.get("SA_READ_JAIL") == "1":
        return True
    try:
        from app.config import get_config
        return bool(get_config().misc.read_jail)
    except Exception:  # noqa: BLE001 - 配置层异常不影响读工具可用性
        return False


def grep_code(pattern: str, path: str = ".", glob: str = "", ignore_case: bool = False,
              max_results: int = 60) -> str:
    """在项目文件内容中做正则检索（代码定位专用，等价 ripgrep，优先调用本机 rg.exe）。

    pattern: 正则表达式或普通子串；path: 起始目录或单个文件（相对工作区或绝对路径）；
    glob: 可选文件名过滤（如 "*.py"）；ignore_case: 忽略大小写；max_results: 最多返回条数（默认 60，上限 200）。
    返回 "文件:行号: 命中行" 列表——用法：先 grep_code 定位，再用 read_file_lines 行号窗口精读目标行附近内容（limit≤200）。

    双引擎：优先本机 ripgrep（PATH 或 项目 bin/rg.exe，毫秒级）；缺失时纯 Python 扫描兜底。
    自动跳过 node_modules/.venv/.git/__pycache__/web 等目录与超大文件（>2MB）。
    """
    import fnmatch
    import os as _os
    import re as _re
    import shutil as _shutil
    import subprocess as _subprocess
    from pathlib import Path as _Path

    pat = (pattern or "").strip()
    if not pat:
        return "[grep_code] pattern 不能为空"
    max_results = max(1, min(int(max_results or 60), 200))
    root = _Path(__file__).resolve().parents[1]
    base = path if _os.path.isabs(path) else str(root / path)
    base = _os.path.abspath(base)
    if not _os.path.exists(base):
        return f"[grep_code] 路径不存在: {path}"
    # 访客读隔离（SA_READ_JAIL=1 或 misc.read_jail）：读检索仅限工作区内，
    # 防访客读 .env/models.json 等敏感文件
    if _read_jail_enabled():
        _wd = str(_Path(__file__).resolve().parents[1] / "workspace")
        if not (base == _wd or base.startswith(_wd + _os.sep) or base.startswith(_wd + "/")):
            return f"[grep_code] 路径越界（访客模式仅允许工作区内检索）: {path}"
    try:
        rx = _re.compile(pat, _re.IGNORECASE if ignore_case else 0)
    except _re.error as exc:
        return f"[grep_code] 正则非法: {exc}"

    skip_dirs = {"node_modules", ".venv", "venv", "__pycache__", ".git", "dist",
                 "build", ".workbuddy", ".cache", "out", "tool_outputs", ".idea", ".vscode"}
    rg_exe = _shutil.which("rg") or str(root / "bin" / "rg.exe")

    lines: list = []
    engine = "python-fallback"
    if _os.path.isfile(rg_exe):
        cmd = [rg_exe, "-n", "--no-heading", "--max-columns", "200", "-m", "80",
               "--glob", "!node_modules/**", "--glob", "!.git/**", "--glob", "!.venv/**",
               "--glob", "!__pycache__/**", "--glob", "!web/**", "--glob", "!workspace/**"]
        if ignore_case:
            cmd.append("-i")
        if glob:
            cmd += ["--glob", glob]
        cmd += ["-e", pat, base]
        try:
            proc = _subprocess.run(cmd, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=30)
            if proc.returncode in (0, 1):  # 0=有命中 1=无命中；2=出错才走兜底
                engine = "ripgrep"
                lines = [l for l in (proc.stdout or "").splitlines() if l.strip()]
        except Exception:  # noqa: BLE001 - rg 调用失败退 Python 兜底
            pass
    if not lines and engine == "python-fallback":
        for dirpath, dirnames, filenames in _os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for f in filenames:
                if len(lines) >= max_results:
                    break
                if glob and not fnmatch.fnmatch(f, glob):
                    continue
                fp = _os.path.join(dirpath, f)
                try:
                    if _os.path.getsize(fp) > 2_000_000:
                        continue
                    with open(fp, "r", encoding="utf-8", errors="ignore") as fh:
                        for i, line in enumerate(fh, 1):
                            if rx.search(line):
                                lines.append(f"{fp}:{i}: {line.rstrip()[:200]}")
                                if len(lines) >= max_results:
                                    break
                except OSError:
                    continue
    shown = lines[:max_results]
    if not shown:
        return f"[grep_code/{engine}] 无命中：pattern={pattern!r} path={path}"
    head = f"[grep_code/{engine}] 命中 {len(lines)} 条（显示前 {len(shown)} 条）· 定位后请 read_file_lines 行号窗口精读目标行附近内容（limit≤200，一次最多 200 行）："
    more = "\n…（结果截断，请缩小 pattern/path 或调大 max_results）" if len(lines) > len(shown) else ""
    return head + "\n" + "\n".join(shown) + more


def read_file_lines(path: str, offset: int = 1, limit: int = 200) -> str:
    """按行号窗口读取文件片段（配合 grep_code 定位后精读，避免整读大文件）。

    path: 文件路径（相对工作区或绝对路径）；offset: 起始行号（从 1 起）；limit: 行数（1-200，默认 200）。
    返回带行号的片段 + 文件总行数；未读完时提示用 offset 续读。
    默认 200 行（2026-09-05 调整，原 50）：代码阅读轮次减半；引擎对 read_file_lines
    豁免离线化（同 read_tool_output），本工具输出不会落盘 tool_outputs/ 再回读。
    """
    import os as _os
    from pathlib import Path as _Path

    p = path if _os.path.isabs(path) else str(_Path(__file__).resolve().parents[1] / path)
    fp = _Path(_os.path.abspath(p))
    if not fp.is_file():
        return f"[read_file_lines] 文件不存在: {path}"
    # 访客读隔离（SA_READ_JAIL=1 或 misc.read_jail）：仅允许读工作区内文件，
    # 防访客读 .env 等敏感文件
    if _read_jail_enabled():
        _wd = str(_Path(__file__).resolve().parents[1] / "workspace")
        if not (str(fp) == _wd or str(fp).startswith(_wd + _os.sep)):
            return f"[read_file_lines] 路径越界（访客模式仅允许工作区内读取）: {path}"
    off = max(1, int(offset or 1))
    lim = max(1, min(int(limit or 50), 200))
    try:
        lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception as exc:  # noqa: BLE001
        return f"[read_file_lines] 读取失败: {exc}"
    total = len(lines)
    seg = lines[off - 1: off - 1 + lim]
    if not seg:
        return f"[read_file_lines] offset={off} 超出文件末尾（共 {total} 行）"
    end = off - 1 + len(seg)
    body = "\n".join(f"{off + i:>5}| {s[:240]}" for i, s in enumerate(seg))
    more = "" if end >= total else f" 未读完：用 offset={end + 1} 继续读"
    return f"[read_file_lines] {fp} 共 {total} 行 · 本段 {off}-{end}{more}\n{body}"


def edit_file(path: str, old_text: str, new_text: str, occurrence: int = 0) -> str:
    """精确替换文件内容（Edit 语义：只改动命中片段，不做整文件重写）。

    path: 文件路径；old_text: 要替换的原文（必须与文件内容逐字符匹配，含缩进/换行）；
    new_text: 替换后的文本；occurrence: 命中多处时替换第几处（0=必须唯一命中才执行）。
    安全：写类工具（默认触发人工审批）。返回替换位置摘要。
    """
    import os as _os
    from pathlib import Path as _Path

    p = path if _os.path.isabs(path) else str(_Path(__file__).resolve().parents[1] / path)
    fp = _Path(_os.path.abspath(p))
    if not fp.is_file():
        return f"[edit_file] 文件不存在: {path}"
    old_text = old_text or ""
    if old_text == (new_text or ""):
        return "[edit_file] old_text 与 new_text 相同，无需修改"
    try:
        text = fp.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        return f"[edit_file] 读取失败: {exc}"
    n = text.count(old_text)
    if n == 0:
        return ("[edit_file] old_text 未命中（须与文件内容逐字符匹配，含缩进/换行）。"
                "请先 read_file_lines 查看目标片段的精确文本")
    occ = max(0, int(occurrence or 0))
    if occ == 0 and n > 1:
        hits, start = [], 0
        while len(hits) < 5:
            idx = text.find(old_text, start)
            if idx == -1:
                break
            hits.append(text.count("\n", 0, idx) + 1)
            start = idx + len(old_text)
        return (f"[edit_file] old_text 命中 {n} 处（行号 {hits}…），非唯一。"
                "请扩大 old_text 上下文使其唯一，或指定 occurrence=第几处")
    idx, start = -1, 0
    for _ in range(occ if occ > 0 else 1):
        idx = text.find(old_text, start)
        if idx == -1:
            break
        start = idx + len(old_text)
    if idx == -1:
        return f"[edit_file] 第 {occ} 处命中不存在（共 {n} 处）"
    new_full = text[:idx] + new_text + text[idx + len(old_text):]
    from app.memory import file_snapshot
    file_snapshot.snapshot_target(fp, "edit")
    try:
        fp.write_text(new_full, encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        return f"[edit_file] 写回失败: {exc}"
    line_no = new_full.count("\n", 0, idx) + 1
    return f"[edit_file] 已替换（{n} 处命中中的第 {occ or 1} 处，第 {line_no} 行起），文件已写回"


def glob_files(pattern: str, path: str = ".") -> str:
    """按文件名通配模式查找文件（如 "frontend/src/**/*.ts"、"tests/test_*.py"）。

    pattern: glob 模式（相对 path；** 跨目录）；path: 起始目录（相对工作区或绝对路径）。
    返回命中文件列表（自动跳过 node_modules/.git/.venv 等，按修改时间倒序，上限 100 条）。
    """
    import os as _os
    import time as _time
    from pathlib import Path as _Path

    pat = (pattern or "").strip()
    if not pat:
        return "[glob_files] pattern 不能为空"
    root = _Path(__file__).resolve().parents[1]
    base = _Path(path) if _os.path.isabs(path) else root / path
    if not base.exists():
        return f"[glob_files] 路径不存在: {path}"
    skip = {"node_modules", ".venv", "venv", "__pycache__", ".git", "dist",
            "build", ".workbuddy", ".cache", "out", "tool_outputs"}
    hits = []
    try:
        for f in base.glob(pat):
            if not f.is_file():
                continue
            if set(f.parts) & skip:
                continue
            hits.append(f)
            if len(hits) >= 400:
                break
    except Exception as exc:  # noqa: BLE001
        return f"[glob_files] 查找失败: {exc}"
    if not hits:
        return f"[glob_files] 无命中: {pattern}"
    hits.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    out = [f"{_time.strftime('%m-%d %H:%M', _time.localtime(f.stat().st_mtime))}  {f}"
           for f in hits[:100]]
    return f"[glob_files] 命中 {len(hits)} 个（按修改时间倒序，显示前 {len(out)}）:\n" + "\n".join(out)

def delete_file(path: str, recursive: bool = False, dry_run: bool = False) -> str:
    """删除文件或目录。path: 绝对路径，或相对【当前工作目录】的路径；recursive: 删除非空目录时置 true（递归删除整个目录树）；dry_run: true 时只报告将删除的内容，不执行。

    安全：删除属敏感操作，会触发人工审批——只有用户批准后才真正删除；
    目录非空且未置 recursive 时会提示而非误删。目标不存在视为删除成功（幂等）。
    本工具是唯一的文件删除通道（code_exec 沙箱禁止 remove/unlink，
    filesystem MCP 官方新版已移除删除工具）。
    """
    from app.infra import sandbox
    from pathlib import Path
    from synapse_agent.tools import tool_error

    try:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = sandbox._workdir() / p
        p = p.resolve()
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
        from app.memory import file_snapshot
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
    from app.memory import file_snapshot
    file_snapshot.snapshot_target(p, "delete")
    try:
        p.unlink()
        return f"[delete_file] 已删除：{p}"
    except OSError as exc:
        return f"[delete_file] 删除失败（文件可能被占用）：{exc}"


def write_file(path: str, content: str) -> str:
    """写入文件（创建或覆盖）。path: 绝对路径，或相对【当前工作目录】的路径；content: 要写入的文本内容。

    安全：写操作属敏感操作，会触发人工审批。父目录不存在时自动创建。
    替代 filesystem MCP 的 write_file（消除 Node.js 子进程启动超时）。
    """
    from app.infra import sandbox
    from pathlib import Path
    from synapse_agent.tools import tool_error

    try:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = sandbox._workdir() / p
        p = p.resolve()
    except Exception as exc:  # noqa: BLE001
        return tool_error("invalid_params", f"write_file 非法路径：{exc}")
    from app.memory import file_snapshot
    file_snapshot.snapshot_target(p, "write")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"[write_file] 已写入 {p}（{len(content)} 字符）"
    except OSError as exc:
        return f"[write_file] 写入失败：{exc}"


def move_file(source: str, destination: str) -> str:
    """移动或重命名文件/目录。source: 源路径；destination: 目标路径（含新文件名）。

    安全：移动属敏感操作，会触发人工审批。目标已存在时覆盖（文件）或合并（目录）。
    替代 filesystem MCP 的 move_file。
    """
    from app.infra import sandbox
    from pathlib import Path
    import shutil
    from synapse_agent.tools import tool_error

    def _resolve(p: str) -> Path:
        rp = Path(p).expanduser()
        if not rp.is_absolute():
            rp = sandbox._workdir() / rp
        return rp.resolve()

    try:
        src = _resolve(source)
        dst = _resolve(destination)
    except Exception as exc:  # noqa: BLE001
        return tool_error("invalid_params", f"move_file 非法路径：{exc}")
    if not src.exists():
        return f"[move_file] 源不存在：{src}"
    from app.memory import file_snapshot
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
    """创建目录（含父目录）。path: 绝对路径，或相对【当前工作目录】的路径。

    替代 filesystem MCP 的 create_directory。已存在视为成功（幂等）。
    """
    from app.infra import sandbox
    from pathlib import Path
    from synapse_agent.tools import tool_error

    try:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = sandbox._workdir() / p
        p = p.resolve()
    except Exception as exc:  # noqa: BLE001
        return tool_error("invalid_params", f"create_directory 非法路径：{exc}")
    try:
        p.mkdir(parents=True, exist_ok=True)
        return f"[create_directory] 已确保目录存在：{p}"
    except OSError as exc:
        return f"[create_directory] 创建失败：{exc}"


def read_file(path: str) -> str:
    """读取整个文件内容。path: 绝对路径，或相对【当前工作目录】的路径。

    大文件建议用 read_file_lines（offset/limit 分页）。替代 filesystem MCP 的 read_file。
    """
    from app.infra import sandbox
    from pathlib import Path
    from synapse_agent.tools import tool_error

    try:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = sandbox._workdir() / p
        p = p.resolve()
    except Exception as exc:  # noqa: BLE001
        return tool_error("invalid_params", f"read_file 非法路径：{exc}")
    if not p.is_file():
        return f"[read_file] 文件不存在：{p}"
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
        if len(text) > 30000:
            return f"[read_file] {p}（{len(text)} 字符，前 30000）：\n{text[:30000]}\n…（文件过大，请用 read_file_lines 分页读取）"
        return text
    except OSError as exc:
        return f"[read_file] 读取失败：{exc}"
