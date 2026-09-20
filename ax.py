#!/usr/bin/env python3
"""AxiomSynapse CLI - 终端智能体（独立运行，不需要后端）

用法:
    ax "帮我写一个 Python 爬虫"          # 单次对话
    ax                                    # 进入交互模式
    ax --model glm-5.3-flash              # 指定模型
    ax --list-sessions                    # 列出所有会话
    ax --version                          # 查看版本
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from typing import Optional

# 颜色
GREEN = "\033[92m"
BLUE = "\033[94m"
YELLOW = "\033[93m"
RED = "\033[91m"
GRAY = "\033[90m"
BOLD = "\033[1m"
RESET = "\033[0m"

VERSION = "0.1.0"


class AxiomCLI:
    """独立运行的 AxiomSynapse CLI（不需要后端）"""

    def __init__(self, model: Optional[str] = None):
        self.model = model
        self.thread_id = f"cli-{uuid.uuid4().hex[:8]}"
        self.agent = None
        self._initialized = False
        self.cwd = os.getcwd()  # 当前工作目录

    def _init_engine(self):
        """初始化引擎（只做一次）"""
        if self._initialized:
            return

        print(f"{GRAY}[初始化引擎...]{RESET}", file=sys.stderr)

        # 初始化配置和引擎
        import app.bootstrap
        app.bootstrap.init()

        from app.bootstrap import ensure_agent
        err = ensure_agent()
        if err:
            print(f"{RED}引擎初始化失败: {err}{RESET}", file=sys.stderr)
            sys.exit(1)

        from app.bootstrap import AGENT
        self.agent = AGENT
        self._initialized = True
        print(f"{GRAY}[引擎就绪]{RESET}", file=sys.stderr)

    async def _chat(self, message: str) -> str:
        """流式对话"""
        self._init_engine()

        full_reply = ""
        tools_used = []
        step_count = 0

        def on_token(text: str):
            nonlocal full_reply
            full_reply += text
            print(text, end="", flush=True)

        def on_reasoning(text: str):
            if text.strip():
                print(f"{GRAY}[思考] {text}{RESET}", end="", flush=True)

        try:
            result = await self.agent.run(
                self.thread_id,
                message,
                stream=True,
                on_token=on_token,
                on_reasoning=on_reasoning,
                model=self.model,
                mode="code",
            )

            print()  # 换行

            if result.get("tools_used"):
                tools_used = result["tools_used"]
                print(f"{GRAY}  工具: {', '.join(tools_used)}{RESET}")

            if result.get("step_count"):
                step_count = result["step_count"]
                print(f"{GRAY}  步数: {step_count}{RESET}")

            return result.get("reply", full_reply)

        except KeyboardInterrupt:
            print(f"\n{GRAY}[已中断]{RESET}")
            return ""
        except Exception as e:
            print(f"\n{RED}错误: {e}{RESET}")
            return ""

    def chat(self, message: str) -> str:
        """同步包装"""
        return asyncio.run(self._chat(message))

    def _list_threads(self):
        """列出所有会话"""
        self._init_engine()
        try:
            from app.chat_history import list_threads
            threads = list_threads()
            if not threads:
                print(f"{GRAY}暂无会话{RESET}")
                return
            print(f"{BOLD}最近会话:{RESET}")
            for tid, info in list(threads.items())[:20]:
                title = info.get("title", "(未命名)")[:40]
                ts = info.get("ts", 0)
                from datetime import datetime
                time_str = datetime.fromtimestamp(ts).strftime("%m-%d %H:%M") if ts else ""
                marker = f"{GREEN}●{RESET}" if tid == self.thread_id else "  "
                print(f"  {marker} {BLUE}{tid[:16]}{RESET}  {title}  {GRAY}{time_str}{RESET}")
        except Exception as e:
            print(f"{RED}列出会话失败: {e}{RESET}")

    def _stop_current(self):
        """停止当前任务"""
        print(f"{GRAY}[停止当前任务...]{RESET}")
        # TODO: 实现任务取消

    def _show_history(self):
        """查看当前会话历史"""
        self._init_engine()
        try:
            from app.chat_history import load_thread
            data = load_thread(self.thread_id)
            messages = data.get("messages", [])
            if not messages:
                print(f"{GRAY}当前会话无历史{RESET}")
                return
            print(f"{BOLD}会话历史（{len(messages)} 条）:{RESET}")
            for m in messages[-10:]:
                role = m.get("role", "?")
                content = m.get("content", "")
                if isinstance(content, list):
                    content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
                content = str(content)[:80]
                if role == "user":
                    print(f"  {GREEN}你:{RESET} {content}")
                elif role == "assistant":
                    print(f"  {BLUE}AI:{RESET} {content}")
        except Exception as e:
            print(f"{RED}查看历史失败: {e}{RESET}")

    def _clear_thread(self):
        """清空当前会话"""
        self._init_engine()
        try:
            from app.chat_history import delete_thread
            delete_thread(self.thread_id)
            self.thread_id = f"cli-{uuid.uuid4().hex[:8]}"
            print(f"{GRAY}已清空，新会话: {self.thread_id}{RESET}")
        except Exception as e:
            print(f"{RED}清空失败: {e}{RESET}")

    def _exec_shell(self, cmd: str):
        """执行 shell 命令"""
        import subprocess
        try:
            result = subprocess.run(
                cmd, shell=True, cwd=self.cwd,
                capture_output=True, text=True, timeout=30,
            )
            if result.stdout:
                print(result.stdout.rstrip())
            if result.stderr:
                print(f"{RED}{result.stderr.rstrip()}{RESET}")
            if result.returncode != 0:
                print(f"{GRAY}[exit: {result.returncode}]{RESET}")
        except subprocess.TimeoutExpired:
            print(f"{RED}命令超时（30s）{RESET}")
        except Exception as e:
            print(f"{RED}执行失败: {e}{RESET}")

    def _cd(self, path: str):
        """切换目录"""
        target = os.path.expanduser(path)
        if not os.path.isabs(target):
            target = os.path.join(self.cwd, target)
        target = os.path.normpath(target)
        if os.path.isdir(target):
            self.cwd = target
            print(f"{GRAY}工作目录: {self.cwd}{RESET}")
        else:
            print(f"{RED}目录不存在: {target}{RESET}")

    def _ls(self, path: str = "."):
        """列出文件"""
        target = os.path.join(self.cwd, path) if path else self.cwd
        try:
            entries = sorted(os.listdir(target))
            for entry in entries:
                full = os.path.join(target, entry)
                if os.path.isdir(full):
                    print(f"{BLUE}{entry}/{RESET}")
                else:
                    print(f"  {entry}")
        except Exception as e:
            print(f"{RED}列出失败: {e}{RESET}")

    def _show_config(self):
        """显示当前配置"""
        try:
            from app.config_loader import load_config
            config = load_config()
            print(f"{BOLD}当前配置:{RESET}")
            print(f"  模型: {config.get('models', {}).get('default', '?')}")
            print(f"  最大步数: {config.get('runtime', {}).get('max_steps', '?')}")
            print(f"  上下文预算: {config.get('runtime', {}).get('max_context_tokens', '?')} tokens")
            print(f"  HITL 模式: {config.get('hitl', {}).get('mode', '?')}")
            groups = config.get('runtime', {}).get('active_tool_groups', [])
            print(f"  工具组: {', '.join(groups) if groups else '全量'}")
        except Exception as e:
            print(f"{RED}读取配置失败: {e}{RESET}")

    def interactive(self):
        """交互式 REPL"""
        print(f"{BOLD}{GREEN}⚡ AxiomSynapse CLI v{VERSION}{RESET}")
        print(f"{GRAY}会话: {self.thread_id}")
        print(f"输入 /exit 退出，/help 查看帮助{RESET}\n")

        while True:
            try:
                user = input(f"{GREEN}❯{RESET} ").strip()
            except (EOFError, KeyboardInterrupt):
                print(f"\n{GRAY}再见{RESET}")
                break

            if not user:
                continue

            # Shell 命令（! 开头）
            if user.startswith("!"):
                self._exec_shell(user[1:].strip())
                continue

            # cd 命令
            if user.startswith("cd "):
                self._cd(user[3:].strip())
                continue

            # ls 命令
            if user == "ls" or user.startswith("ls "):
                path = user[2:].strip()
                self._ls(path)
                continue

            if user in ("/exit", "/quit"):
                print(f"{GRAY}再见{RESET}")
                break

            if user == "/help":
                print(f"""
{BOLD}命令:{RESET}
  /exit          退出
  /model <name>  切换模型
  /new           新建会话
  /threads       列出所有会话
  /resume <id>   恢复指定会话
  /stop          停止当前任务
  /history       查看当前会话历史
  /clear         清空当前会话
  /config        查看当前配置

{BOLD}Shell:{RESET}
  !<command>     执行 shell 命令（如 !git status）
  cd <path>      切换目录
  ls [path]      列出文件
                """)
                continue

            if user.startswith("/model "):
                self.model = user[7:].strip()
                print(f"{GRAY}模型: {self.model}{RESET}")
                continue

            if user == "/new":
                self.thread_id = f"cli-{uuid.uuid4().hex[:8]}"
                print(f"{GRAY}新会话: {self.thread_id}{RESET}")
                continue

            if user == "/threads":
                self._list_threads()
                continue

            if user.startswith("/resume "):
                tid = user[8:].strip()
                self.thread_id = tid
                print(f"{GRAY}已恢复会话: {self.thread_id}{RESET}")
                continue

            if user == "/stop":
                self._stop_current()
                continue

            if user == "/history":
                self._show_history()
                continue

            if user == "/clear":
                self._clear_thread()
                continue

            if user == "/config":
                self._show_config()
                continue

            # 正常对话
            self.chat(user)
            print()


def main():
    parser = argparse.ArgumentParser(
        description="AxiomSynapse CLI - 终端智能体",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  ax "帮我写一个 Python 爬虫"
  ax --model glm-5.3-flash
  ax --version
        """,
    )
    parser.add_argument("message", nargs="?", help="对话内容（不传则进入交互模式）")
    parser.add_argument("--model", "-m", help="指定模型")
    parser.add_argument("--version", "-v", action="store_true", help="查看版本")

    args = parser.parse_args()

    if args.version:
        print(f"AxiomSynapse CLI v{VERSION}")
        return

    cli = AxiomCLI(model=args.model)

    if args.message:
        cli.chat(args.message)
    else:
        cli.interactive()


if __name__ == "__main__":
    main()
