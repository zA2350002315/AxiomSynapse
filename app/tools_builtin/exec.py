"""exec.py — 执行工具（code_exec/powershell/estimate_tokens）。

code_exec：Python 沙箱执行（AST 静态检查 + 超时强杀）；
powershell：本机 PowerShell 命令执行（系统级操作，触发人工审批）；
estimate_tokens：近似 token 估算（stdlib 零依赖）。
"""
from __future__ import annotations

def code_exec(code: str, timeout: int = 30) -> str:
    """在【自定义工作目录】中执行 Python 代码并返回运行结果。

    何时不用：闲聊/简单问答/解释概念不要调用；列目录读文件优先用专用工具；
    查询结构化数据优先 db_query；访问网页优先 http_get。
    工作目录由 SA_WORKDIR 指定（设置面板可改，任意磁盘路径；默认 <项目>/workspace）。
    代码在工作目录内执行：可用 open("x.txt","w") / Path("x").write_text() 读写文件，
    文件会**持久保存**，后续 code_exec 调用可继续读写（跨调用保留）。

    安全：AST 静态检查——危险 import（subprocess/socket/网络库等）、
    os.system/eval/exec/input 等调用、while True 死循环、以及**写文件路径逃逸
    （绝对路径 / .. / 变量路径）一律拒绝**；超时强杀进程树；执行环境不含 API key。
    执行代码属高风险操作，会触发人工审批。
    """
    from app.infra import sandbox
    from synapse_agent.tools import tool_error
    try:
        r = sandbox.run_code(code, timeout=int(timeout))
        # 同 2026-09-04 超时契约化：沙箱超时抛异常走 {error_code:"timeout}，
        # 不返回"[超时]"成功字符串（否则模型看不出失败、引擎空产出计数器也看不见）
        if getattr(r, "is_timeout", False):
            raise TimeoutError(
                f"代码执行超过 {timeout}s 已被终止。"
                f"大范围/递归统计请控制范围或缩小范围，避免超时")
        return r.format()
    except sandbox.SandboxError as exc:
        return tool_error("sandbox_denied", str(exc), retryable=False)
    except TimeoutError:
        raise  # 超时走错误契约 {error_code:"timeout"}（Exception 兜底不得拦截）
    except Exception as exc:  # noqa: BLE001 - 拦截异常转友好文本
        return tool_error("tool_error", f"{type(exc).__name__}: {str(exc)[:300]}", retryable=False)


def estimate_tokens(text: str) -> int:
    """近似 token 估算（stdlib 零依赖）：中文 1 token/字 + 其他 4 字符/token。

    不追求精确（精确需 tiktoken 依赖），用于预算监控的粗筛：低估/高估
    均在同一量级内，足够触发渐进压缩。
    """
    if not text:
        return 0
    cn = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return cn + (len(text) - cn) // 4 + 1


def powershell(command: str, timeout: int = 60) -> str:
    """执行本地 PowerShell 命令（Windows）并返回输出。

    场景：进程/服务管理、注册表、磁盘与批量文件操作等 code_exec（Python 沙箱）
    不便处理的本机系统级操作。以**非交互**模式运行（-NoProfile -NonInteractive），
    超时杀进程树，输出截断 6000 字符。

    用法要点：默认 timeout=60s；**预计耗时的命令（大目录遍历/远程请求/安装）
    请显式传更大的 timeout（上限 600s，可用 SA_POWERSHELL_MAX_TIMEOUT 调整）**。
    超时会返回错误契约 + 超时前已产生的部分输出；大范围递归统计请控制深度和范围。

    **常见耗时陷阱（不要反复重试）**：
    - `Clear-RecycleBin -Force`：回收站文件极多时会卡分钟级甚至挂起。
      跳过此操作（用户手动清空更快），或用 `(New-Object -ComObject Shell.Application).NameSpace(0xA).Items()` 逐条删。
    - `rd /s /q <大目录>` / `Remove-Item -Recurse -Force`：含海量小文件的目录删除极慢。
      优先用 robocopy 镜像法（`robocopy empty_dir target_dir /MIR`），或只删已知的大缓存子目录。
    - 递归统计目录大小（`Get-ChildItem -Recurse | Measure-Object`）：在 C:\ 或用户目录下会跑几分钟。
      只对明确的目标目录统计，且加 `-Depth` 限制；系统盘整体用量用 `Get-PSDrive C` 即可。
    - 磁盘清理优先做快操作：`%TEMP%`、`pip cache purge`、`npm cache clean --force`、
      Windows Update 缓存（`Stop-Service wuauserv; Remove-Item C:\Windows\SoftwareDistribution\Download\*`）。

    安全：PowerShell 是**任意本机命令执行**（无 AST 过滤），比 code_exec 更强大，
    故 default 模式触发人工审批（同 delete_file 策略）；仅注册主 Agent，不给子代理。
    """
    import os
    import subprocess
    import base64
    import shutil

    from app.infra.sandbox import _kill_tree, _workdir  # 复用进程树强杀与当前工作目录

    # 2026-09-04 编码修复（社区方案落地时实测两轮调优，最终比方案更简）：
    #   - 传参：subprocess 走 CreateProcessW 宽字符 API，**中文命令文本天然安全**，
    #     无需 -EncodedCommand（实测 EncodedCommand 反而会让 5.1 输出 CLIXML 序列化流）
    #   - 解码：5.1 默认 GBK 输出 → utf-8 失败兜底 gbk（实测中文完美还原）；
    #     pwsh 7 原生 UTF-8 → utf-8 直接过
    #   - 错误流（stderr 合并）可能出 CLIXML 序列化（UTF-16LE）→ UTF-16 探测 + 剥壳
    exe = shutil.which("pwsh") or shutil.which("powershell") \
        or r"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.EXE"
    argv = [exe, "-NoProfile", "-NonInteractive", "-NoLogo", "-Command", command]

    import os as _os
    _max_timeout = int(_os.environ.get("SA_POWERSHELL_MAX_TIMEOUT", "600"))
    timeout = max(1, min(int(timeout), _max_timeout))
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(_workdir()),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,  # 防交互式命令等待输入挂起（采纳社区方案）
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            # 2026-09-04 两段修复：
            # ① 超时抛异常走错误契约 {error_code:"timeout"}（"[超时]"成功字符串
            #    会让模型看不出失败、空产出计数器也看不见）
            # ② **超时不丢弃已产生的部分输出**——跑到一半的数据随错误带回，
            #    模型可据此缩小范围重试，而不是全损重跑（等 120s 颗粒无收）。
            partial = b""
            try:
                partial, _ = proc.communicate(timeout=5)
            except Exception:  # noqa: BLE001 - 进程树已杀，读不到缓冲就算了
                partial = b""
            ptext = (partial or b"").decode("utf-8", "replace").strip()
            if len(ptext) > 1500:
                ptext = ptext[:1500] + f"\n...[部分输出截断，共 {len(ptext)} 字符]"
            msg = f"命令超过 {timeout}s 已被终止（进程树已清理）。"
            if ptext:
                msg += f"\n[超时前已产生的部分输出]\n{ptext}\n[/部分输出]"
            msg += "\n建议：拆成小任务分步执行（每步结果先落盘再继续），"
            msg += "大范围/递归统计请控制深度和范围"
            raise TimeoutError(msg)
        # 智能解码（2026-09-04）：① 输出含大量 NUL → CLIXML/UTF-16LE 序列化流
        # ② 否则 utf-8 优先（pwsh7/纯 ASCII）③ 失败兜底 gbk（5.1 中文系统）
        raw = out or b""
        if raw.count(b"\x00") > max(1, len(raw) // 4):
            text = raw.decode("utf-16-le", errors="replace")
        else:
            try:
                text = raw.decode("utf-8").strip()
            except UnicodeDecodeError:
                text = raw.decode("gbk", errors="replace").strip()
        if "#< CLIXML" in text or "<Objs " in text:
            # 5.1 错误流的 CLIXML 序列化——剥壳取纯文本
            import re as _re
            text = _re.sub(r'<S S="Error">(.*?)</S>', r"\1", text, flags=_re.S)
            text = _re.sub(r"<[^>]+>", "", text)
            text = text.replace("_x000D__x000A_", "\n").replace("_x000D_", "").strip()
            text = _re.sub(r"\n{3,}", "\n\n", text)
        if len(text) > 6000:
            text = text[:6000] + f"\n...[输出截断，共 {len(text)} 字符]"
        prefix = "" if proc.returncode == 0 else f"[exit={proc.returncode}]\n"
        return (prefix + text) or "(无输出)"
    except TimeoutError:
        # ⚠ TimeoutError 是 OSError 子类，必须先于 OSError 透传——
        # 否则超时被误分类成 launch_error，且以成功字符串返回（护栏失明）
        raise
    except OSError as exc:
        from synapse_agent.tools import tool_error
        return tool_error("launch_error", f"无法启动 PowerShell：{exc}", retryable=False)
