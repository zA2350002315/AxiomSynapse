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
import getpass
import json
import os
import sys
import time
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


def _create_admin() -> int:
    """Create an administrator directly in the local auth database."""
    if not sys.stdin.isatty():
        print("创建管理员需要交互式终端。", file=sys.stderr)
        return 2
    username = input("管理员用户名: ").strip()
    password = getpass.getpass("管理员密码（至少 12 个字符）: ")
    confirm = getpass.getpass("再次输入密码: ")
    if not 3 <= len(username) <= 50:
        print("用户名长度须为 3–50 个字符。", file=sys.stderr)
        return 2
    if len(password) < 12 or len(password.encode("utf-8")) > 72:
        print("密码须至少 12 个字符且不超过 bcrypt 的 72 字节上限。", file=sys.stderr)
        return 2
    if password != confirm:
        print("两次输入的密码不一致。", file=sys.stderr)
        return 2
    try:
        from app.security.auth import get_auth_manager
        user = get_auth_manager().create_user(username, password, role="admin")
    except ValueError as exc:
        print(f"管理员创建失败：{exc}", file=sys.stderr)
        return 1
    print(f"管理员已创建：{user.username}（{user.user_id}）")
    return 0


class AxiomCLI:
    """独立运行的 AxiomSynapse CLI（不需要后端）"""

    def __init__(self, model: Optional[str] = None, thread_id: Optional[str] = None):
        self.model = model
        self.thread_id = thread_id or f"cli-{uuid.uuid4().hex[:8]}"
        self.agent = None
        self._initialized = False
        self.last_error = False
        self.last_interrupted = False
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

    def _chat(self, message: str) -> str:
        """流式对话"""
        self.last_error = False
        self.last_interrupted = False
        self._init_engine()
        from app.bootstrap import run_async

        full_reply = ""

        def on_token(text: str):
            nonlocal full_reply
            full_reply += text
            print(text, end="", flush=True)

        def on_reasoning(text: str):
            if text.strip():
                print(f"{GRAY}[思考] {text}{RESET}", end="", flush=True)

        try:
            result = run_async(self.agent.run(
                self.thread_id,
                message,
                stream=True,
                on_token=on_token,
                on_reasoning=on_reasoning,
                model=self.model,
                mode="code",
            ))
            self._save_thread_history()

            while result.get("pending"):
                print(f"\n{YELLOW}需要审批：{result.get('task', '工具调用')}{RESET}")
                print(json.dumps(result.get("tool_call") or {}, ensure_ascii=False, indent=2))
                try:
                    answer = input("批准执行？[y/N] ").strip().lower() if sys.stdin.isatty() else ""
                except (EOFError, KeyboardInterrupt):
                    answer = ""
                decision = "approve" if answer in ("y", "yes") else "reject"
                result = run_async(self.agent.resume(
                    self.thread_id,
                    decision=decision,
                    note=None if decision == "approve" else "CLI 用户拒绝或未在交互终端确认",
                    approval_id=result.get("approval_id"),
                ))
                self._save_thread_history()

            if result.get("error"):
                self.last_error = True
                print(f"\n{RED}错误: {result['error']}{RESET}", file=sys.stderr)
                return ""

            print()  # 换行

            if result.get("tools_used"):
                print(f"{GRAY}  工具: {', '.join(result['tools_used'])}{RESET}")

            if result.get("step_count"):
                print(f"{GRAY}  步数: {result['step_count']}{RESET}")

            reply = result.get("reply", full_reply)
            if reply and not full_reply:
                print(reply)
            return reply

        except KeyboardInterrupt:
            self.last_interrupted = True
            print(f"\n{YELLOW}[任务已中止]{RESET}", file=sys.stderr)
            self._wait_for_session_saves()
            self._save_thread_history()
            return ""
        except Exception as e:
            self.last_error = True
            self._wait_for_session_saves()
            self._save_thread_history()
            print(f"\n{RED}错误: {e}{RESET}", file=sys.stderr)
            return ""

    def chat(self, message: str) -> str:
        """同步包装"""
        return self._chat(message)

    def _save_thread_history(self):
        if self.agent is None:
            return
        try:
            from app.chat_history import get_thread, save_thread

            state = self.agent.sessions.get(self.thread_id)
            if state is None:
                return
            messages = [
                {"role": message["role"], "content": message.get("content", "")}
                for message in state.messages
                if isinstance(message, dict)
                and message.get("role") in ("user", "assistant")
                and message.get("content")
            ]
            if not messages:
                return
            existing = get_thread(self.thread_id) or {}
            title = existing.get("title")
            if not title or title == "新会话":
                first_user = next((m["content"] for m in messages if m["role"] == "user"), "新会话")
                if isinstance(first_user, list):
                    first_user = "".join(
                        part.get("text", "") for part in first_user if isinstance(part, dict)
                    )
                title = str(first_user).replace("\n", " ")[:40] or "新会话"
            timestamp = max(time.time_ns() // 1_000_000, int(existing.get("ts") or 0) + 1)
            saved = save_thread(
                self.thread_id, title, timestamp, messages
            )
            if saved.get("status") != "saved":
                print(f"{YELLOW}会话历史未保存: {saved.get('status')}{RESET}", file=sys.stderr)
        except Exception as e:
            print(f"{YELLOW}会话历史保存失败: {e}{RESET}", file=sys.stderr)

    def _wait_for_session_saves(self):
        if self.agent is None:
            return
        import asyncio

        from app.bootstrap import run_async

        async def wait_for_saves():
            saves = tuple(self.agent._session_saves.get(self.thread_id, ()))
            if saves:
                await asyncio.gather(*saves, return_exceptions=True)

        try:
            run_async(wait_for_saves(), timeout=5)
        except Exception:
            pass

    def _list_threads(self):
        """列出所有会话"""
        try:
            from app.chat_history import list_threads
            threads = list_threads()
            if not threads:
                print(f"{GRAY}暂无会话{RESET}")
                return True
            print(f"{BOLD}最近会话:{RESET}")
            recent = sorted(threads.items(), key=lambda item: item[1].get("ts", 0), reverse=True)
            for tid, info in recent[:20]:
                title = info.get("title", "(未命名)").replace("\n", " ")[:40]
                ts = info.get("ts", 0)
                from datetime import datetime
                timestamp = ts / 1000 if ts > 100_000_000_000 else ts
                time_str = datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M") if ts else ""
                marker = f"{GREEN}●{RESET}" if tid == self.thread_id else "  "
                print(f"  {marker} {BLUE}{tid}{RESET}  {title}  {GRAY}{time_str}{RESET}")
            return True
        except Exception as e:
            print(f"{RED}列出会话失败: {e}{RESET}")
            return False

    def _show_history(self):
        """查看当前会话历史"""
        try:
            from app.chat_history import get_thread
            data = get_thread(self.thread_id) or {}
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
        try:
            import app.bootstrap
            from app.chat_history import delete_thread

            app.bootstrap.init()
            if app.bootstrap.AGENT is not None:
                app.bootstrap.run_async(app.bootstrap.AGENT.clear_session(self.thread_id))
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
Ctrl+C during a task cancels it; approval prompts default to reject.
{BOLD}命令:{RESET}
  /exit          退出
  /model <name>  切换模型
  /new           新建会话
  /threads       列出所有会话
  /resume <id>   恢复指定会话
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
                from app.chat_history import get_thread
                if not get_thread(tid):
                    print(f"{RED}会话不存在: {tid}{RESET}")
                    continue
                self.thread_id = tid
                print(f"{GRAY}已恢复会话: {self.thread_id}{RESET}")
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
  ax --session cli-12345678 "继续上次的任务"
  ax --list-sessions
  ax --create-admin
  ax --version
        """,
    )
    parser.add_argument("message", nargs="?", help="对话内容（不传则进入交互模式）")
    parser.add_argument("--model", "-m", help="指定模型")
    parser.add_argument("--session", "--thread-id", dest="thread_id", help="继续指定会话")
    parser.add_argument("--list-sessions", action="store_true", help="列出最近会话并退出")
    parser.add_argument("--create-admin", action="store_true", help="在本机交互式创建管理员")
    parser.add_argument("--version", "-v", action="store_true", help="查看版本")

    args = parser.parse_args()

    if args.version:
        print(f"AxiomSynapse CLI v{VERSION}")
        return 0

    if args.create_admin:
        if args.message is not None or args.thread_id or args.model or args.list_sessions:
            parser.error("--create-admin 不能与对话、会话或模型参数同时使用")
        return _create_admin()

    if args.list_sessions and (args.message is not None or args.thread_id):
        parser.error("--list-sessions 不能与消息或 --session 同时使用")

    if args.thread_id:
        from app.chat_history import get_thread
        if not get_thread(args.thread_id):
            parser.error(f"会话不存在: {args.thread_id}")

    cli = AxiomCLI(model=args.model, thread_id=args.thread_id)

    if args.list_sessions:
        return 0 if cli._list_threads() else 1

    if args.message is not None:
        print(f"{GRAY}会话: {cli.thread_id}{RESET}", file=sys.stderr)
        cli.chat(args.message)
        if cli.last_interrupted:
            return 130
        return 1 if cli.last_error else 0
    else:
        try:
            cli.interactive()
        except KeyboardInterrupt:
            print(f"\n{GRAY}再见{RESET}")
            return 130
        return 0


if __name__ == "__main__":
    sys.exit(main())
