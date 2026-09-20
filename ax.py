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

            if user in ("/exit", "/quit"):
                print(f"{GRAY}再见{RESET}")
                break

            if user == "/help":
                print(f"""
{BOLD}命令:{RESET}
  /exit          退出
  /model <name>  切换模型
  /new           新建会话
  /threads       列出会话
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
