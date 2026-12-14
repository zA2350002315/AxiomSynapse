"""自研代码沙箱：在【自定义工作目录】中执行 Python，AST 级安全检查。"""
from __future__ import annotations

import ast
from contextvars import ContextVar
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

BLOCKED_IMPORTS = {
    "subprocess", "socket", "ctypes", "multiprocessing", "importlib",
    "pickle", "shelve", "telnetlib", "ftplib", "smtplib", "imaplib",
    "poplib", "requests", "urllib", "http", "aiohttp", "paramiko",
    "shutil",  # rmtree/copy/move 全部涉及写，禁
}

BLOCKED_CALLS = {
    "system", "popen", "kill", "killpg", "execl", "execv", "execve", "spawn",
    "eval", "exec", "compile", "__import__", "input", "fork", "remove",
    "unlink", "chmod", "chown", "rmtree", "glob",  # glob 禁（防扫描全盘信息收集）
    "getattr", "setattr", "delattr", "vars", "globals", "locals", "dir",
    "breakpoint", "help", "mro", "Popen", "import_module", "load_module",
    "chdir", "fchdir",
}

DANGER_ATTRS = {
    "__subclasses__", "__mro__", "__bases__", "__base__", "__globals__",
    "__builtins__", "__dict__", "__code__", "__reduce__", "__reduce_ex__",
    "__traceback__", "__func__", "__self__", "__closure__", "func_globals",
    "gi_frame", "cr_frame", "f_globals", "f_locals", "f_code", "tb_frame",
    "im_class", "im_func", "im_self",
}

WRITE_CALLS = {
    "open": 0, "mkdir": 0, "makedirs": 0, "rmdir": 0, "rename": 0,
    "replace": 0, "copy": 0, "move": 0, "write_text": -1, "write_bytes": -1,
    "writelines": -1, "unlink": -1, "remove": -1,
}

READ_CALLS = {"read_text", "read_bytes", "read", "readline", "readlines", "iterdir", "listdir", "stat", "exists", "is_file", "is_dir", "rglob", "glob"}

@dataclass
class RunResult:
    exit_code: int = 0
    output: str = ""
    error: str = ""
    is_timeout: bool = False

    def format(self) -> str:
        parts = []
        if self.output:
            parts.append(self.output.rstrip())
        if self.is_timeout:
            parts.append("[超时] 代码执行超过时限已被终止")
        if self.error:
            parts.append(f"[错误] {self.error[:500]}")
        return "exit={}\n{}".format(self.exit_code, "\n".join(parts) or "(无输出)")

class SandboxError(Exception):
    """静态检查拒绝执行。"""

_TASK_WORKDIR: ContextVar[Optional[Path]] = ContextVar("task_workdir", default=None)

def _workdir() -> Path:
    """当前工作目录：SA_WORKDIR（设置面板/.env 可配，任意磁盘路径）；默认 <项目>/workspace。"""
    task_dir = _TASK_WORKDIR.get()
    if task_dir is not None:
        return task_dir
    wd = (os.environ.get("SA_WORKDIR") or "").strip()
    if not wd:
        wd = str(Path(__file__).resolve().parents[2] / "workspace")
    p = Path(wd).expanduser()
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return p

def _check_imports(tree: ast.AST) -> Optional[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                if top in BLOCKED_IMPORTS:
                    return f"禁止 import {top}（危险模块）"
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if top in BLOCKED_IMPORTS:
                return f"禁止 import {top}（危险模块）"
    return None

def _call_name(node: ast.Call) -> Optional[str]:
    f = node.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return None

def _path_from_call(node: ast.Call, kind: int) -> Optional[ast.AST]:
    """取写操作的目标路径 AST 节点。kind>=0 为 args 下标；-1 表示 Path 方法（self）。"""
    if kind >= 0:
        if len(node.args) > kind:
            return node.args[kind]
        return None
    v = node.func.value  # type: ignore[attr-defined]
    if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id == "Path":
        return v.args[0] if v.args else None
    return None

def _check_path(arg: ast.AST, lineno: int) -> Optional[str]:
    """写路径必须是工作目录内的常量相对路径（绝对路径 / .. 逃逸 / 变量路径 → 拒绝）。"""
    if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
        return f"第 {lineno} 行：写操作的路径必须是常量相对路径（不能用变量/表达式拼路径）"
    p = arg.value.replace("\\", "/")
    if p.startswith(("/", "~")):
        return f"第 {lineno} 行：写操作禁止使用绝对路径「{arg.value}」（请用工作目录内相对路径）"
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        return f"第 {lineno} 行：写操作路径「{arg.value}」包含 .. 逃逸（仅限工作目录内）"
    if len(p) >= 2 and p[1] == ":":
        return f"第 {lineno} 行：写操作禁止使用盘符绝对路径「{arg.value}」"
    return None

def _open_mode(node: ast.Call) -> str:
    """取 open() 的 mode 实参：字面量直接取值；不可静态判定（变量/表达式）一律"""
    if len(node.args) > 1:
        a = node.args[1]
        if isinstance(a, ast.Constant):
            return str(a.value)
        return "w"
    for kw in node.keywords:
        if kw.arg == "mode":
            if isinstance(kw.value, ast.Constant):
                return str(kw.value.value)
            return "w"
    return "r"

def _check_calls(tree: ast.AST) -> Optional[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in DANGER_ATTRS:
            return f"第 {getattr(node, 'lineno', '?')} 行：禁止访问危险属性「{node.attr}」（Python 对象逃逸）"
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name in BLOCKED_CALLS:
                return f"第 {getattr(node, 'lineno', '?')} 行：禁止调用 {name}()"
            if name == "type" and len(node.args) >= 3:
                return f"第 {getattr(node, 'lineno', '?')} 行：禁止 type() 三参数动态建类"
            if name in WRITE_CALLS:
                arg = _path_from_call(node, WRITE_CALLS[name])
                if name == "open":
                    mode = _open_mode(node)
                    if any(c in mode for c in "wax+"):
                        if arg is None:
                            return f"第 {getattr(node, 'lineno', '?')} 行：open 写模式缺少路径参数"
                        err = _check_path(arg, getattr(node, "lineno", 0))
                        if err:
                            return err
                elif arg is not None:
                    err = _check_path(arg, getattr(node, "lineno", 0))
                    if err:
                        return err
        elif isinstance(node, ast.While):
            test = node.test
            if (isinstance(test, ast.Constant) and test.value is True) or \
               (isinstance(test, ast.Compare) and isinstance(test.left, ast.Constant) and test.left.value == 1):
                return f"第 {getattr(node, 'lineno', '?')} 行：检测到 while True 死循环"
    return None

def scan(code: str) -> Optional[str]:
    """AST 静态检查；返回拒绝原因，None 表示放行。"""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return f"代码语法错误：{exc.msg}（第 {exc.lineno} 行）"
    err = _check_imports(tree) or _check_calls(tree)
    return err

_ENV_PASSTHROUGH = (
    "LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOME", "HOMEDRIVE", "HOMEPATH",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "ALLUSERSPROFILE",
    "PUBLIC", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP",
    "USERNAME", "USERDOMAIN", "COMPUTERNAME", "OS",
    "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
)

def _min_env(workdir: Path) -> dict:
    """最小环境变量：不含 API key 等敏感项；注入 WORKDIR 供代码读取。"""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", "C:\\Windows"),
        "PYTHONIOENCODING": "utf-8",
        "WORKDIR": str(workdir),
    }
    for _k in _ENV_PASSTHROUGH:
        _v = os.environ.get(_k)
        if _v:
            env.setdefault(_k, _v)
    if os.name == "nt":
        env.setdefault("TEMP", os.environ.get("TEMP", str(workdir)))
        env.setdefault("TMP", os.environ.get("TMP", str(workdir)))
    return env

def _kill_tree(proc: subprocess.Popen) -> None:
    """杀掉整棵进程树（含已脱离父子关系的孙进程）。"""
    try:
        import psutil

        parent = psutil.Process(proc.pid)
        children = parent.children(recursive=True)  # 含脱离原父子关系的孙进程
        procs = children + [parent]
        for p in procs:
            try:
                p.kill()
            except psutil.NoSuchProcess:
                pass
            except psutil.AccessDenied:
                pass
        _, alive = psutil.wait_procs(procs, timeout=5)
        for p in alive:  # 极少数 kill 后仍存活的（权限问题），再补一刀
            try:
                p.terminate()
            except Exception:  # noqa: BLE001
                pass
        return
    except ImportError:
        pass  # psutil 未安装 → 回退系统命令
    except psutil.Error:  # noqa: F821 - 进程已死等正常情况 → 走回退
        pass
    except Exception:  # noqa: BLE001 - psutil 其他异常 → 回退系统命令
        pass
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=10)
        else:
            os.killpg(os.getpgid(proc.pid), 9)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass

def _run_argv(argv: List[str], cwd: Path, timeout: int) -> RunResult:
    """subprocess 执行 argv（工作目录内、最小 env、超时杀进程树）。run_code/run_file 共用。"""
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=_min_env(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
            start_new_session=(os.name != "nt"),  # POSIX: 独立进程组，killpg 只杀沙箱子树
        )
    except OSError as exc:
        return RunResult(exit_code=1, error=f"沙箱启动失败：{exc}")
    try:
        out, _ = proc.communicate(timeout=max(1, min(int(timeout), 120)))
        return RunResult(exit_code=proc.returncode,
                         output=(out or b"").decode("utf-8", "replace"))
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        return RunResult(exit_code=1, is_timeout=True,
                         error=f"执行超过 {timeout}s 已被终止")

def run_command(argv: List[str], workdir: Optional[Path] = None,
                timeout: int = 15) -> RunResult:
    """执行**预拆分**的命令 argv（不走 shell）。"""
    if not argv:
        return RunResult(exit_code=2, error="空命令")
    wd = workdir or _workdir()
    try:
        wd.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return _run_argv([str(a) for a in argv], wd, timeout)

def run_code(code: str, workdir: Optional[Path] = None, timeout: int = 15) -> RunResult:
    """在工作目录中执行 Python 代码（AST 检查 + 超时杀进程树）。"""
    err = scan(code)
    if err:
        raise SandboxError(err)
    wd = workdir or _workdir()
    try:
        wd.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return _run_argv([sys.executable, "-c", code], wd, timeout)

def run_file(path: Path, args: str = "", workdir: Optional[Path] = None,
             timeout: int = 15) -> RunResult:
    """执行脚本文件（技能 scripts/ 等）：读内容 → AST 静态检查 → subprocess 执行。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return RunResult(exit_code=1, error=f"脚本读取失败：{exc}")
    err = scan(text)
    if err:
        return RunResult(exit_code=1, error=f"[沙箱拦截] {err}")
    arg_list = shlex.split(args) if args else []
    cwd = workdir or path.parent
    try:
        cwd.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return _run_argv([sys.executable, str(path), *arg_list], cwd, timeout)
