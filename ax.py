#!/usr/bin/env python3
"""AxiomSynapse CLI - 终端智能体客户端

用法:
    ax "帮我写一个 Python 爬虫"          # 单次对话
    ax                                    # 进入交互模式
    ax --resume <thread_id>               # 恢复会话
    ax --model glm-5.3-flash               # 指定模型
    ax --list-sessions                    # 列出所有会话
    ax --stop <thread_id>                 # 停止运行中的任务
    ax --server http://127.0.0.1:8765     # 指定后端地址
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
import urllib.error
from typing import Optional

# 颜色
GREEN = "\033[92m"
BLUE = "\033[94m"
YELLOW = "\033[93m"
RED = "\033[91m"
GRAY = "\033[90m"
BOLD = "\033[1m"
RESET = "\033[0m"


class AxiomCLI:
    def __init__(self, server: str = "http://127.0.0.1:8765"):
        self.server = server.rstrip("/")
        self.thread_id: str = ""
        self.model: Optional[str] = None

    def _api(self, path: str, body: dict | None = None) -> dict:
        """普通 API 调用"""
        url = f"{self.server}{path}"
        data = json.dumps(body).encode() if body else None
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"} if data else {},
            method="POST" if body else "GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.URLError as e:
            print(f"{RED}连接失败: {e}{RESET}")
            sys.exit(1)

    def _sse_chat(self, message: str) -> str:
        """SSE 流式对话"""
        url = f"{self.server}/api/chat"
        body = {
            "messages": [{"role": "user", "content": message}],
            "thread_id": self.thread_id,
            "model": self.model,
            "mode": "code",
        }
        data = json.dumps(body).encode()
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            method="POST",
        )

        full_reply = ""
        reasoning = ""
        tools = []
        step = 0

        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                buffer = b""
                for chunk in iter(lambda: resp.read(1), b""):
                    buffer += chunk
                    while b"\n\n" in buffer:
                        raw, buffer = buffer.split(b"\n\n", 1)
                        text = raw.decode().strip()
                        if not text or not text.startswith("data: "):
                            continue
                        payload = text[6:]
                        try:
                            evt = json.loads(payload)
                        except json.JSONDecodeError:
                            continue

                        etype = evt.get("type")

                        if etype == "token":
                            content = evt.get("content", "")
                            full_reply += content
                            print(content, end="", flush=True)

                        elif etype == "reasoning":
                            content = evt.get("content", "")
                            reasoning += content
                            if content.strip():
                                print(f"{GRAY}[思考] {content}{RESET}", end="", flush=True)

                        elif etype == "reasoning_reset":
                            reasoning = ""

                        elif etype == "trace":
                            events = evt.get("events", [])
                            for ev in events:
                                if ev.get("event") == "tool_call":
                                    tool = ev.get("tool", "")
                                    args = ev.get("args", {})
                                    arg_str = json.dumps(args, ensure_ascii=False)[:80]
                                    print(f"\n{YELLOW}🔧 {tool}({arg_str}){RESET}")
                                    tools.append(tool)
                                    step += 1

                        elif etype == "done":
                            print()
                            if evt.get("tools_used"):
                                print(f"{GRAY}  工具: {', '.join(evt['tools_used'])} | "
                                      f"步数: {evt.get('step_count', '?')}{RESET}")
                            if evt.get("duration_s"):
                                print(f"{GRAY}  耗时: {evt['duration_s']}s{RESET}")
                            return evt.get("reply", full_reply)

                        elif etype == "error":
                            print(f"\n{RED}错误: {evt.get('error')}{RESET}")
                            return ""

                        elif etype == "pending":
                            print(f"\n{YELLOW}⚠ 等待审批...{RESET}")

        except urllib.error.URLError as e:
            print(f"\n{RED}连接失败: {e}{RESET}")
            return ""
        except KeyboardInterrupt:
            print(f"\n{GRAY}[已中断]{RESET}")
            self._stop()
            return ""

        return full_reply

    def _stop(self):
        """停止运行中的任务"""
        if self.thread_id:
            self._api("/api/stop", {"thread_id": self.thread_id})

    def list_sessions(self):
        """列出所有会话"""
        result = self._api("/api/sessions")
        sessions = result.get("sessions", [])
        if not sessions:
            print(f"{GRAY}暂无会话{RESET}")
            return
        print(f"{BOLD}最近会话:{RESET}")
        for s in sessions[:20]:
            tid = s.get("thread_id", "?")
            title = s.get("title", "(未命名)")[:40]
            updated = s.get("updated_at", "")[:16]
            print(f"  {BLUE}{tid[:12]}{RESET}  {title}  {GRAY}{updated}{RESET}")

    def interactive(self):
        """交互式 REPL"""
        # 生成线程 ID
        if not self.thread_id:
            import uuid
            self.thread_id = f"cli-{uuid.uuid4().hex[:8]}"

        print(f"{BOLD}{GREEN}⚡ AxiomSynapse CLI{RESET}")
        print(f"{GRAY}后端: {self.server}")
        print(f"会话: {self.thread_id}")
        print(f"输入 /exit 退出，/help 查看帮助{RESET}\n")

        while True:
            try:
                user = input(f"{GREEN}❯{RESET} ").strip()
            except (EOFError, KeyboardInterrupt):
                print(f"\n{GRAY}再见{RESET}")
                break

            if not user:
                continue

            if user == "/exit" or user == "/quit":
                print(f"{GRAY}再见{RESET}")
                break

            if user == "/help":
                print(f"""
{BOLD}命令:{RESET}
  /exit          退出
  /model <name>  切换模型
  /threads       列出会话
  /new           新建会话
  /stop          停止当前任务
                """)
                continue

            if user.startswith("/model "):
                self.model = user[7:].strip()
                print(f"{GRAY}模型: {self.model}{RESET}")
                continue

            if user == "/new":
                import uuid
                self.thread_id = f"cli-{uuid.uuid4().hex[:8]}"
                print(f"{GRAY}新会话: {self.thread_id}{RESET}")
                continue

            if user == "/stop":
                self._stop()
                print(f"{GRAY}已停止{RESET}")
                continue

            if user == "/threads":
                self.list_sessions()
                continue

            # 正常对话
            self._sse_chat(user)
            print()


def main():
    parser = argparse.ArgumentParser(
        description="AxiomSynapse CLI - 终端智能体",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  ax "帮我写一个 Python 爬虫"
  ax --model glm-5.3-flash
  ax --resume abc123
  ax --list-sessions
        """,
    )
    parser.add_argument("message", nargs="?", help="对话内容（不传则进入交互模式）")
    parser.add_argument("--server", default=os.environ.get("AXIOM_SERVER", "http://127.0.0.1:8765"),
                        help="后端地址（默认 http://127.0.0.1:8765）")
    parser.add_argument("--model", "-m", help="指定模型")
    parser.add_argument("--resume", "-r", help="恢复会话 ID")
    parser.add_argument("--list-sessions", "-l", action="store_true", help="列出所有会话")
    parser.add_argument("--stop", "-s", help="停止运行中的会话")

    args = parser.parse_args()

    cli = AxiomCLI(server=args.server)

    if args.list_sessions:
        cli.list_sessions()
        return

    if args.stop:
        cli.thread_id = args.stop
        cli._stop()
        print(f"{GRAY}已停止 {args.stop}{RESET}")
        return

    if args.resume:
        cli.thread_id = args.resume

    if args.model:
        cli.model = args.model

    if args.message:
        # 单次对话
        if not cli.thread_id:
            import uuid
            cli.thread_id = f"cli-{uuid.uuid4().hex[:8]}"
        cli._sse_chat(args.message)
    else:
        # 交互模式
        cli.interactive()


if __name__ == "__main__":
    main()
