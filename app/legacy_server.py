"""AxiomSynapse 遗留 HTTP 服务器实现（DEPRECATED）。

标准库 HTTP 服务器实现，仅用于兼容性。新代码应使用 fastapi_server.py。
包含：Handler 类、handler 函数、路由表、QuietServer 类。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import queue
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Optional
import socket

from app.agent_engine import ToolAgent
from app.mcp_servers import load_env
from app.hitl_config import load_hitl, save_hitl
from app.settings_store import load_runtime_settings, save_runtime_settings, DEFAULT_TOOL_GROUPS
from app.a2a_server import build_agent_card, dispatch, message_send
from app.a2a_registry import A2ARegistry
from app import api_chat, api_models, api_skills, api_a2a, api_files, api_system, api_sessions, api_artifacts, api_mcp, api_market
from app.artifacts import ARTIFACTS_ROOT
from app.log_ring import (

    _SERVER_START_TIME, _LOG_RING, _RING_LOCK, _RING_LINE_MAX,
    _LOG_SUBSCRIBERS, _LOG_SEQ,
    _LEVEL_ERR, _LEVEL_WARN, _LEVEL_OK,
    _TAG_RE, _STEP_RE, _DUR_RE, _TOOLDUR_RE, _IN_RE, _OUT_RE,
    _HIT_RE, _RATE_RE, _TOOLSLEN_RE, _HISTLEN_RE, _TAG_CATEGORY, _LOG_SECRET,
    _parse_log_fields, _infer_level, _broadcast, _ring_append, _mask_log, _TeeStream,
)
import logging

logger = logging.getLogger(__name__)
from app.integration import init_all_integrations, record_chat_request

# 从 bootstrap.py 导入全局状态和函数
from app.bootstrap import (
    HOST, PORT, _SELF_IPS, WEB_DIR, DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL,
    SA_A2A_TOKEN, FALLBACK_PROMPT,
    _LOOP, _IO_WORKERS, _RUNNING, _REQUEST_CACHE, _REQUEST_CACHE_MAX,
    _RT_SETTINGS, AGENT, WORKERS, AGENT_STARTED, AGENT_START_ERROR, _AGENT_LOCK,
    _STATIC_CTYPE, _SVC,
    build_fallback_prompt, _get_request_id, _get_cached_request, _cache_request,
    run_async, _ClientGone, _sse_frame, _static_ctype,
    ensure_agent, call_deepseek,
)
from app.workers_mgr import load_workers, save_workers


class Handler(BaseHTTPRequestHandler):
    request_id: str = ""

    def _init_request(self):
        """请求初始化：生成 request_id，用于全链路追踪。"""
        import uuid
        self.request_id = uuid.uuid4().hex[:16]

    def _success(self, data=None, **extra):
        """统一成功响应：{ok: true, data, request_id, ...extra}"""
        resp = {"ok": True, "request_id": self.request_id}
        if data is not None:
            resp["data"] = data
        resp.update(extra)
        self._json(200, resp)

    def _error(self, code: int, message: str, error_code: str = "UNKNOWN_ERROR", details: dict = None):
        """统一错误响应：{ok: false, error, error_code, message, request_id, details?}"""
        resp = {
            "ok": False,
            "error": message,
            "error_code": error_code,
            "message": message,
            "request_id": self.request_id,
        }
        if details:
            resp["details"] = details
        self._json(code, resp)

    def log_message(self, fmt, *args):  # 精简访问日志
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8", no_cache: bool = False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if self.request_id:
            self.send_header("X-Request-ID", self.request_id)
        if no_cache:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: dict):
        # 兜底：响应对象若含不可 JSON 序列化字段，json.dumps 会抛错，
        # 而 _send 已在抛错前发出 200 头 → 客户端收到 0 字节空响应（难诊断）。
        # 此处先 try，失败则降级成 500 错误包并打日志，绝不发空 body。
        try:
            payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            logger.info(f"[server] _json 序列化失败（已降级 500）: {type(exc).__name__}: {exc} | "
                  f"data_repr={repr(data)[:300]}", flush=True)
            payload = json.dumps(
                {"error": "响应序列化失败（已降级）",
                 "detail": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False).encode("utf-8")
            code = 500
        self._send(code, payload)

    def _read_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"bad request: {exc}") from exc

    # ---------- 鉴权 ----------
    def _check_a2a_bearer(self) -> bool:
        """A2A RPC 端点鉴权：未配置 SA_A2A_TOKEN 则放行（本地开发兼容），配置了则必须匹配。"""
        tok = SA_A2A_TOKEN
        if not tok:
            return True
        return self.headers.get("Authorization", "") == f"Bearer {tok}"

    def _is_local(self) -> bool:
        """伙伴目录为管理面，仅放行本机来源（127.0.0.1 / ::1 / 绑定的 HOST / 本机真实网卡 IP）。
        绑定 0.0.0.0（全网卡）时，从本机真实 IP 自访问也视为本机，避免被当外部 401 挡住。"""
        ip = self.client_address[0]
        if ip in ("127.0.0.1", "::1", HOST):
            return True
        if HOST in ("0.0.0.0", ""):
            return ip in _SELF_IPS
        return False

    def _web_ok(self) -> bool:
        """Web/API 面鉴权（0.0.0.0 对外时的第二道闸）：
        本机来源免鉴权（前端用 127.0.0.1 打开设置照常用）；
        外部来源必须带 Bearer <SA_A2A_TOKEN>，否则 401。
        A2A 发现卡片 /.well-known 例外（保持公开，供生态发现）。"""
        if self._is_local():
            return True
        return self._check_a2a_bearer()

    # ---- 工作目录（SA_WORKDIR）：设置面板可改任意磁盘路径，即时生效 + 落盘 .env ----
    @staticmethod
    def _current_workdir() -> str:
        from app import sandbox
        return str(sandbox._workdir())

    def _set_workdir(self, raw: str) -> Optional[str]:
        """校验并设置工作目录：任意绝对路径（自动创建）；空值恢复默认 <项目>/workspace。

        同步更新 MCP_FILESYSTEM_ALLOW_LIST 并运行时重启 filesystem MCP adapter，
        确保文件工具与沙箱使用同一工作目录（此前只改 sandbox，MCP 仍在旧目录）。
        """
        from app import sandbox
        raw = raw.strip().strip('"').strip("'")
        # 乱码修复：检测 UTF-8 被误读为 GBK 的典型 mojibake（如 鏂板缓=新建），
        # 自动转回正确 UTF-8 字符串（历史遗留脏数据兜底）。
        try:
            raw = raw.encode("gbk", errors="strict").decode("utf-8", errors="strict")
        except (UnicodeEncodeError, UnicodeDecodeError, ValueError):
            pass  # 不是 mojibake，保持原样
        if not raw:
            raw = ""  # 空 → 默认
        os.environ["SA_WORKDIR"] = raw  # 先清空/设置，sandbox._workdir() 才能读到新值
        try:
            p = sandbox._workdir() if not raw else Path(raw).expanduser()
            p.mkdir(parents=True, exist_ok=True)
            workdir_str = str(p)
        except (OSError, ValueError) as exc:
            return f"工作目录不可用：{exc}"

        # 同步 MCP filesystem allow_list：合并已有目录 + 新工作目录，去重
        existing_dirs = [d.strip() for d in os.environ.get("MCP_FILESYSTEM_ALLOW_LIST", "").split(";") if d.strip()]
        if workdir_str not in existing_dirs:
            existing_dirs.append(workdir_str)
        new_allow = ";".join(existing_dirs)
        os.environ["MCP_FILESYSTEM_ALLOW_LIST"] = new_allow

        # 落盘 .env
        try:
            self._persist_env_key("SA_WORKDIR", raw)
            self._persist_env_key("MCP_FILESYSTEM_ALLOW_LIST", new_allow)
        except OSError as exc:
            return f"已即时生效但写入 .env 失败：{exc}"

        # 运行时重启 filesystem MCP adapter（移除旧的 → 用新 allow_list 重建）
        try:
            from app.bootstrap import run_async, AGENT
            from app.mcp_servers import build_adapters, _mcp_cmd
            from app.mcp_adapter import MCPToolAdapter
            # 移除旧 adapter
            try:
                run_async(AGENT.remove_mcp_adapter("filesystem"))
            except Exception:
                pass  # 可能未注册（filesystem 被禁用时），忽略
            # 用新 env 重建 filesystem adapter
            env = {**os.environ}
            dirs = [d.strip() for d in env.get("MCP_FILESYSTEM_ALLOW_LIST", "").split(";") if d.strip()]
            existing = [d for d in dirs if Path(d).is_dir()]
            if existing:
                new_adapter = MCPToolAdapter(
                    _mcp_cmd("@modelcontextprotocol/server-filesystem", existing),
                    name="filesystem",
                )
                names = run_async(AGENT.add_mcp_adapter(new_adapter))
                logger.info(f"[workdir] filesystem MCP 已重启，注册 {len(names)} 个工具，allow_list={existing}")
        except Exception as exc:
            return f"工作目录已更新，但 filesystem MCP 重启失败（需重启服务）：{exc}"
        return None

    @staticmethod
    def _persist_env_key(key: str, value: str) -> None:
        """把 KEY=value 写入 .env（存在则替换该行，保持其它内容）。"""
        from app.mcp_servers import ENV_PATH
        lines: List[str] = []
        if ENV_PATH.exists():
            lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
        idx = next((i for i, l in enumerate(lines)
                    if l.strip().startswith(key + "=")), None)
        new_line = f"{key}={value}"
        if idx is not None:
            lines[idx] = new_line
        else:
            lines.append(new_line)
        ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ---- SSE 流式辅助（深度依赖 handler 连接，保留在 Handler）----
    def _sse_log(self, data: dict) -> None:
        """写一条 SSE data 帧并立即 flush（长连接实时）。"""
        self.wfile.write(("data: " + json.dumps(data, ensure_ascii=False) + "\n\n").encode("utf-8"))
        self.wfile.flush()


    def _sse_cached_result(self, result: dict):
        """把缓存结果作为 SSE 流发送（幂等性命中时用，不重复执行）。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(payload: dict) -> None:
            try:
                self.wfile.write(_sse_frame(payload))
                self.wfile.flush()
            except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
                pass  # 客户端断开，忽略

        # 直接发送最终结果（不逐字流式，因为已经缓存了完整结果）
        if result.get("reply"):
            emit({"type": "token", "content": result["reply"]})
        emit({"type": "done",
              "reply": result.get("reply"),
              "tools_used": result.get("tools_used", []),
              "tool_calls": result.get("tool_calls", []),
              "images": result.get("images", []),
              "step_count": result.get("step_count"),
              "degraded": result.get("degraded"),
              "memories_used": result.get("memories_used", 0),
              "thinking_logs": result.get("thinking_logs", []),
              "skills_used": result.get("skills_used", []),
              "engine_warns": result.get("engine_warns", []),
              "plan": result.get("plan", []),
              "a2a_delegations": result.get("a2a_delegations", []),
              "cached": True})  # 标记这是缓存结果

    def _sse_chat(self, thread_id: str, user_msg: str, model: str, request_id: str = None):
        """SSE 流式聊天：token 增量实时下发；事件类型 token / pending / done / error。

        on_token 在引擎工作线程执行，不能直接写 wfile —— 用 queue 桥接到本
        handler 线程消费后写响应，保证线程安全与顺序。
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        # 一次性 SSE 流：done/error 后关闭连接（否则前端 reader.read() 永久挂起）
        self.send_header("Connection", "close")
        self.end_headers()

        # 心跳间隔：空闲期（长工具调用 / 模型思考 / 规划）不写任何字节会被中间网络
        # 设备按空闲超时切断。SSE 规范中 ":" 开头的行为注释，客户端忽略；前端
        # sse.ts 只处理 "data:" 行，天然兼容，无需改动前端。
        _HEARTBEAT_S = 10.0
        last_write = time.monotonic()

        _client_gone = False

        def emit(payload: dict) -> None:
            nonlocal last_write, _client_gone
            if _client_gone:
                return  # 已断连：静默丢弃，引擎继续后台跑完
            try:
                self.wfile.write(_sse_frame(payload))
                self.wfile.flush()
                last_write = time.monotonic()
            except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
                # 客户端断开（刷新/关标签页）：不取消引擎，让它继续跑完并缓存结果。
                # 用户刷新后重发同 request_id 可命中缓存拿到完整回复（2026-09-08 修复）。
                _client_gone = True

        err = ensure_agent()
        if err:
            emit({"type": "error", "error": err})
            return

        q: "queue.Queue" = queue.Queue()

        def on_token(text: str) -> None:
            # 空串 = 轮次重置标记：llm_node 每次生成前发一个，前端清空本轮累积——
            # 否则多轮 LLM（工具轮先导文本/质量门重写/反思修订）的增量全部叠进
            # 同一气泡，最终 reply 变成"N 次开头复读"的拼接串（2026-09-02 实测事故）。
            if text == "":
                q.put(("token_reset", ""))
            else:
                q.put(("token", text))

        def on_reasoning(text: str) -> None:
            # 实时思考通道（2026-09-06）：reasoning delta 独立帧下发，前端逐字展开
            # 深度思考折叠块。空串 = 思考段重置（新一轮 LLM 的 reasoning 独立成段）。
            if text == "":
                q.put(("reasoning_reset", ""))
            else:
                q.put(("reasoning", text))

        # 轨迹真·实时：随 SSE 流增量下发 tracer 事件（前端轮询降级为兜底通道）。
        # 快照必须在 run 启动前打——否则 run_start 可能在调度与快照之间溜掉。
        sent_keys: set = set()
        for e in AGENT.tracer.events():
            if e.get("thread_id") == thread_id:
                sent_keys.add((e.get("event"), e.get("ts")))

        def drain_trace() -> None:
            fresh = [
                e for e in AGENT.tracer.events()
                if e.get("thread_id") == thread_id
                and (e.get("event"), e.get("ts")) not in sent_keys
            ]
            if not fresh:
                return
            for e in fresh:
                sent_keys.add((e.get("event"), e.get("ts")))
            emit({"type": "trace", "events": fresh})

        fut = None  # 断连/_ClientGone 分支可能引用，先占位
        # 幂等性：缓存 future，让重复请求能等待
        if request_id:
            import concurrent.futures
            _sse_fut = concurrent.futures.Future()
            _cache_request(thread_id, request_id, {"future": _sse_fut})
        try:
            fut = asyncio.run_coroutine_threadsafe(
                AGENT.run(thread_id, user_msg, stream=True,
                          on_token=on_token, on_reasoning=on_reasoning, model=model), _LOOP
            )
            _RUNNING[thread_id] = fut  # 注册到终止开关表
            # 硬超时：流式 LLM 半开连接（服务端停止发数据）会让 for-chunk 永久
            # 阻塞，httpx read timeout 在 litellm 同步流式路径下不可靠。超过最大
            # 运行时长后取消 future 并报错，避免前端无限转圈、后端线程泄漏。
            _MAX_RUN_S = float(os.environ.get("SA_SSE_MAX_RUN", "600"))
            _run_started = time.monotonic()
            try:
                # 边执行边消费 token 队列；token 在本线程写 wfile。
                # 每 ≤150ms 顺路增量下发一批轨迹事件（节点起止实时可达前端）
                last_drain = time.monotonic()
                while not fut.done():
                    if time.monotonic() - _run_started > _MAX_RUN_S:
                        fut.cancel()
                        emit({"type": "error", "error": f"引擎运行超时（>{_MAX_RUN_S:.0f}s），已终止。可能原因：LLM 流式连接挂起、工具调用无响应。"})
                        return
                    if time.monotonic() - last_drain > 0.15:
                        drain_trace()
                        last_drain = time.monotonic()
                    try:
                        kind, text = q.get(timeout=0.2)
                    except queue.Empty:
                        # 空闲心跳：本轮无 token 可发时，超过阈值补一行 SSE 注释，
                        # 保持字节流动，避免被中间设备的空闲超时切断长任务流。
                        if not _client_gone and time.monotonic() - last_write > _HEARTBEAT_S:
                            try:
                                self.wfile.write(b": ping\n\n")
                                self.wfile.flush()
                                last_write = time.monotonic()
                            except (ConnectionAbortedError, BrokenPipeError,
                                    ConnectionResetError):
                                _client_gone = True
                        continue
                    if kind == "token":
                        emit({"type": "token", "content": text})
                    elif kind == "token_reset":
                        emit({"type": "token_reset"})
                    elif kind == "reasoning":
                        emit({"type": "reasoning", "content": text})
                    elif kind == "reasoning_reset":
                        emit({"type": "reasoning_reset"})
                drain_trace()  # 收尾补发（含 run_end），再发 done/pending
                # 兜底：引擎契约要求返回 dict；None 会让下面 result.get 抛 NoneType
                # （2026-09-04 事故：_finalize 被误截断返回 None，前端先看到流式答案再被错误覆盖）
                result = fut.result(timeout=1.0) or {}
                # 幂等性：缓存最终结果
                if request_id:
                    _sse_fut.set_result(result)
                    _cache_request(thread_id, request_id, {"result": result})
            finally:
                _RUNNING.pop(thread_id, None)
            if result.get("pending"):
                emit({"type": "pending", "tool_call": result.get("tool_call") or {}, "task": result.get("task")})
                # WebSocket 推送 HITL 审批请求（所有标签页都能弹审批框）
                try:
                    from app.ws_manager import bus
                    bus.publish("hitl", {"thread_id": thread_id, "tool_call": result.get("tool_call") or {}, "task": result.get("task"), "ts": time.time()})
                except Exception:
                    pass
            else:
                # 会话回放：SSE 流式路径也记录（之前只有非流式 api_chat.py 记录）
                try:
                    from app.integration import record_chat_request
                    if self.svc.replay_manager:
                        record_chat_request(self.svc.replay_manager, thread_id, user_msg,
                                            assistant_output=result.get("reply", ""))
                except Exception:
                    pass
                emit({"type": "done",
                      "reply": result.get("reply"),  # 权威最终回复（流式累积只是展示）
                      "tools_used": result.get("tools_used", []),
                      "tool_calls": result.get("tool_calls", []),  # 逐次调用明细（工具成功率统计）
                      "images": result.get("images", []),  # 本轮工具落盘的图片 URL（前端画廊）
                      "step_count": result.get("step_count"),
                      "degraded": result.get("degraded"),
                      "memories_used": result.get("memories_used", 0),
                      "thinking_logs": result.get("thinking_logs", []),  # 模型深度思考过程（前端折叠展示）
                      "skills_used": result.get("skills_used", []),  # 机制徽标：技能命中
                      "engine_warns": result.get("engine_warns", []),  # 机制徽标：引擎提醒
                      "plan": result.get("plan", []),  # T5 计划卡片（planner 产物 + 完成勾）
                      "a2a_delegations": result.get("a2a_delegations", [])})  # A2A 远程协作对话（前端内联展开）
        except _ClientGone:
            # 防御性兜底：正常路径 emit 已不抛此异常。若意外抛出，不取消引擎，
            # 等其跑完后结果自动缓存（同 request_id 重发可恢复）。
            pass
        except (concurrent.futures.CancelledError, asyncio.CancelledError):
            # 用户点击"停止"：取消当前运行，连接正常结束（done + stopped 标记）
            emit({"type": "done", "stopped": True})
            # 幂等性：设置 future 结果
            if request_id and not _sse_fut.done():
                _sse_fut.set_result({"reply": "", "stopped": True})
                _cache_request(thread_id, request_id, {"result": {"reply": "", "stopped": True, "cached": True}})
        except Exception as exc:  # noqa: BLE001
            # 全栈落盘：只发 str(exc) 曾让根因无法定位（2026-09-04）
            _tb = traceback.format_exc()
            logger.info(f"[sse-error:{thread_id[-8:]}] {type(exc).__name__}: {exc}\n{_tb}")
            emit({"type": "error", "error": str(exc)})
            # 幂等性：设置 future 异常，避免等待的重复请求永远挂起
            if request_id and not _sse_fut.done():
                _sse_fut.set_exception(exc)
                _cache_request(thread_id, request_id, {"result": {"reply": "", "error": str(exc), "cached": True}})

    def _sse_a2a(self, body: dict, executor) -> None:
        """A2A 1.0 SendMessage 的 SSE 流式响应（Task 状态帧实时下发）。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        rpc_id = body.get("id", "1")
        params = body.get("params") or {}

        def emit(payload: dict) -> None:
            self.wfile.write(_sse_frame(payload))
            self.wfile.flush()

        message_send(params, executor=executor, on_event=emit, id_=rpc_id)

    def _sse_subscribe(self, body: dict) -> None:
        """SubscribeToTask 的 SSE 长订阅：推送 task 状态变化帧，终态或超时结束。

        轮询实现（不动任务状态流）：每 0.5s 读一次任务快照，状态变化推一帧
        ``data: {"type":"task","task":{...}}``（与 SendMessage SSE 帧格式一致），
        终态（completed/failed/canceled/rejected）推终帧后断开；无变化超时（120s）也断开。
        """
        from app.a2a_server import read_task

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        rpc_id = body.get("id", "1")
        params = body.get("params") or {}
        task_id = params.get("id") or params.get("taskId")

        def emit(payload: dict) -> None:
            try:
                self.wfile.write(_sse_frame(payload))
                self.wfile.flush()
            except Exception:  # noqa: BLE001 - 客户端断开
                raise

        if not task_id:
            emit({"jsonrpc": "2.0", "id": rpc_id,
                  "error": {"code": -32602, "message": "缺少 task id"}})
            return
        task = read_task(task_id)
        if task is None:
            emit({"jsonrpc": "2.0", "id": rpc_id,
                  "error": {"code": -32001, "message": f"task {task_id} 不存在"}})
            return

        terminal = {"completed", "failed", "canceled", "rejected"}
        last_state = None
        deadline = time.monotonic() + 120.0
        while True:
            task = read_task(task_id)
            if task is None:
                break
            state = task.get("status", {}).get("state")
            if state != last_state:
                emit({"type": "task", "task": task})
                last_state = state
            if state in terminal:
                break
            if time.monotonic() > deadline:
                break
            # 条件变量等待变更（0.5s 为安全上限）：变更即时唤醒，替代 sleep 盲等
            from app.a2a_server import wait_task_change
            wait_task_change(0.5)

    @staticmethod
    def _flatten_msg(m: dict) -> str:
        """消息 content：纯字符串 或 OpenAI 风格数组 [{type:text},{type:attachment,file}] → 文本。"""
        c = m.get("content")
        if isinstance(c, str):
            return c
        if isinstance(c, list):
            from app import file_ingest
            parts = []
            for item in c:
                if not isinstance(item, dict):
                    continue
                t = item.get("type")
                if t == "text":
                    parts.append(str(item.get("text", "")))
                elif t == "attachment":
                    att = item.get("file") or {}
                    if att:
                        parts.append(file_ingest.attachment_to_prompt(att))
            return "\n".join(parts)
        return ""

    # ---- 静态前端 + SPA 回退 ----
    def _serve_static(self, path: str):
        """静态文件 + SPA 回退（仅客户端路由回退 index.html）。"""
        if path in ("/", "/index.html"):
            file = WEB_DIR / "index.html"
        else:
            file = (WEB_DIR / path.lstrip("/")).resolve()
            if WEB_DIR.resolve() not in file.parents and file != WEB_DIR.resolve():
                self._json(403, {"error": "forbidden"})
                return
            if not file.is_file():
                # SPA 回退：仅当不是 API、不是 /generated 资源、不是 /.well-known，
                # 且末段不含扩展名（即客户端路由，如 /settings、/s/xxx）时才回退 index.html，
                # 避免误吞静态资源与接口，也保留目录穿越防护。
                last_seg = path.rstrip("/").split("/")[-1]
                if (
                    not path.startswith("/api/")
                    and not path.startswith("/generated")
                    and not path.startswith("/.well-known")
                    and "." not in last_seg
                ):
                    file = WEB_DIR / "index.html"
                else:
                    self._json(404, {"error": "not found"})
                    return
        self._send(200, file.read_bytes(), _static_ctype(file), no_cache=True)

    # ---------- 统一路由注册表分发 ----------
    def do_GET(self):
        self._init_request()
        path = self.path.split("?")[0]
        # Web/API 面鉴权：本机免 token；外部需 Bearer <SA_A2A_TOKEN>（/.well-known 发现卡片例外）
        if not self._web_ok() and path not in ("/.well-known/agent-card.json", "/.well-known/agent.json"):
            self._json(401, {"error": "缺少或错误的 Web Token", "hint": "非本机访问需 Authorization: Bearer <SA_A2A_TOKEN>"})
            return
        fn = _GET_ROUTES.get(path)
        if fn is not None:
            fn(self)
            return
        for prefix, fn in _GET_PREFIX:
            if path.startswith(prefix):
                fn(self, path[len(prefix):])
                return
        self._serve_static(path)

    def do_POST(self):
        self._init_request()
        path = self.path.split("?")[0]
        # Web/API 面鉴权：本机免 token；外部需 Bearer <SA_A2A_TOKEN>（A2A RPC 端点自身也再校验一次）
        if not self._web_ok():
            self._json(401, {"error": "缺少或错误的 Web Token", "hint": "非本机访问需 Authorization: Bearer <SA_A2A_TOKEN>"})
            return
        # 检查路径是否在白名单中，或者匹配任何前缀路由
        is_allowed = path in _POST_ALLOWED
        if not is_allowed:
            for prefix, _ in _POST_PREFIX:
                if path.startswith(prefix):
                    is_allowed = True
                    break
        if not is_allowed:
            self._json(404, {"error": "not found"})
            return
        if path == "/api/upload":
            api_files.handle_upload(self)
            return
        # multipart/form-data 请求不解析 JSON body，直接传 None
        ctype = self.headers.get("Content-Type", "")
        is_multipart = "multipart/form-data" in ctype
        if is_multipart:
            body = None
        else:
            try:
                body = self._read_body()
            except ValueError as exc:
                if path in ("/", "/a2a"):
                    # 契约①：A2A RPC 端点的非法 JSON → JSON-RPC parse error envelope（-32700）
                    self._json(200, {"jsonrpc": "2.0", "id": None,
                                     "error": {"code": -32700, "message": f"JSON 解析失败：{exc}"}})
                else:
                    self._json(400, {"error": str(exc)})
                return

        fn = _POST_ROUTES.get(path)
        if fn is not None:
            fn(self, body)
            return
        for prefix, fn in _POST_PREFIX:
            if path.startswith(prefix):
                fn(self, body, path[len(prefix):])
                return
        # 兜底：未知 POST 路径（含原 /api/rules）→ 子 Agent 保存（与原 do_POST 的 else 分支一致）
        api_models.handle_worker_save(self, body)

    def do_DELETE(self):
        self._init_request()
        path = self.path.split("?")[0]
        # Web/API 面鉴权：本机免 token；外部需 Bearer <SA_A2A_TOKEN>
        if not self._web_ok():
            self._json(401, {"error": "缺少或错误的 Web Token", "hint": "非本机访问需 Authorization: Bearer <SA_A2A_TOKEN>"})
            return
        fn = _DELETE_ROUTES.get(path)
        if fn is not None:
            fn(self)
            return
        for prefix, fn in _DELETE_PREFIX:
            if path.startswith(prefix):
                fn(self, path[len(prefix):])
                return
        if path == "/api/workers":
            api_models.handle_worker_delete(self)
            return
        self._json(404, {"error": "not found"})


# ============================================================================
# 统一路由注册表（method + path -> handler），端点行为与原 if/elif 分发完全一致
# handler 签名：GET/DELETE -> fn(h)；GET/DELETE 前缀 -> fn(h, name)
#              POST -> fn(h, body)；POST 前缀 -> fn(h, body, name)
# ============================================================================

def handle_runtime_logs(handler):
    """GET /api/logs —— 运行时引擎日志环形缓冲（最近 2000 条）。

    查询参数：
      ?level=error|warn|ok|info  按级别过滤
      ?q=keyword                  关键词搜索
      ?limit=N                    返回条数（默认 500，最大 2000）
      ?since=seq                  只返回 seq > since 的增量（前端轮询兜底）
    """
    import urllib.parse as _up
    qs = _up.parse_qs(handler.path.split("?", 1)[1]) if "?" in handler.path else {}
    level = (qs.get("level", [""])[0] or "").lower()
    keyword = (qs.get("q", [""])[0] or "").lower()
    limit = min(int(qs.get("limit", ["500"])[0]), 2000)
    since = int(qs.get("since", ["0"])[0])

    with _RING_LOCK:
        entries = list(_LOG_RING)

    filtered = []
    for ts, text, lvl, seq, fields in entries:
        if seq <= since:
            continue
        if level and lvl != level:
            continue
        if keyword and keyword not in text.lower():
            continue
        filtered.append({"ts": ts, "text": text, "level": lvl, "seq": seq, "f": fields})

    # 取最近 limit 条（保持时间正序）
    if len(filtered) > limit:
        filtered = filtered[-limit:]

    max_seq = entries[-1][3] if entries else 0
    handler._success({"logs": filtered, "total": len(entries), "max_seq": max_seq})


def handle_health_stats(handler):
    """GET /api/health —— 运行健康聚合统计（从日志环 + 系统状态计算）。

    返回：服务状态、模型、日志级别分布、最近错误、慢请求 Top、工具/LLM 统计。
    前端健康面板默认展示此数据，原始日志走 /api/logs。
    """
    import time as _time
    from collections import Counter

    with _RING_LOCK:
        entries = list(_LOG_RING)

    now = _time.time()
    # 只统计最近 1 小时的日志（2000 条环可能跨更久，但按时间窗更准）
    recent = [e for e in entries if now - e[0] < 3600]
    if not recent:
        recent = entries[-200:] if entries else []

    # 1) 级别分布
    level_counts = Counter(e[2] for e in recent)

    # 2) 最近错误（最近 5 条 error/warn）
    recent_errors = []
    for ts, text, lvl, seq, fields in reversed(recent):
        if lvl in ("error", "warn"):
            recent_errors.append({"ts": ts, "text": text[:200], "level": lvl})
            if len(recent_errors) >= 5:
                break

    # 3) 慢请求（[slow] 标记的请求）
    slow_reqs = []
    import re as _re
    _slow_re = _re.compile(r"\[slow\]\s+(\S+)\s+(\d+)ms")
    for ts, text, lvl, seq, fields in reversed(recent):
        m = _slow_re.search(text)
        if m:
            slow_reqs.append({"ts": ts, "path": m.group(1), "ms": int(m.group(2))})
            if len(slow_reqs) >= 5:
                break

    # 4) 工具调用统计（从 fields 提取）
    tool_calls = 0
    tool_fails = 0
    tool_durs = []
    for ts, text, lvl, seq, fields in recent:
        if fields and fields.get("tag") == "tool":
            tool_calls += 1
            if fields.get("ok") is False:
                tool_fails += 1
            if fields.get("dur_ms"):
                tool_durs.append(fields["dur_ms"])

    # 5) LLM 统计
    llm_calls = 0
    total_tokens = 0
    cache_hits = 0
    for ts, text, lvl, seq, fields in recent:
        if fields and fields.get("tag") == "llm":
            llm_calls += 1
            if fields.get("total_tokens"):
                total_tokens += fields["total_tokens"]
            if fields.get("hit_tokens"):
                cache_hits += fields["hit_tokens"]

    # 6) 当前模型（从 settings 文件读，不依赖 agent 实例）
    current_model = "default"
    try:
        from app.models_config import load_models
        mc = load_models()
        current_model = mc.get("default_model", "default")
    except Exception:
        pass

    handler._success({
        "status": "ok",
        "uptime_sec": int(now - _SERVER_START_TIME) if "_SERVER_START_TIME" in globals() else None,
        "current_model": current_model,
        "log_counts": {
            "error": level_counts.get("error", 0),
            "warn": level_counts.get("warn", 0),
            "ok": level_counts.get("ok", 0),
            "info": level_counts.get("info", 0),
            "total": len(recent),
        },
        "recent_errors": recent_errors,
        "slow_requests": slow_reqs,
        "tool_stats": {
            "calls": tool_calls,
            "failures": tool_fails,
            "failure_rate": round(tool_fails / tool_calls * 100, 1) if tool_calls else 0,
            "avg_dur_ms": round(sum(tool_durs) / len(tool_durs)) if tool_durs else 0,
        },
        "llm_stats": {
            "calls": llm_calls,
            "total_tokens": total_tokens,
            "cache_hit_rate": round(cache_hits / total_tokens * 100, 1) if total_tokens else 0,
        },
    })


def serve_artifacts_static(handler, relpath: str):
    """GET /artifacts/<...> —— 静态服务统一产物目录（供 <img src> 预览、未来内嵌预览）。
    仅限 ARTIFACTS_ROOT 子树，带目录穿越防护。"""
    cand = (ARTIFACTS_ROOT / relpath.lstrip("/")).resolve()
    root = ARTIFACTS_ROOT.resolve()
    if cand != root and root not in cand.parents:
        handler._json(403, {"error": "forbidden"})
        return
    if not cand.is_file():
        handler._json(404, {"error": "not found"})
        return
    handler._send(200, cand.read_bytes(), _static_ctype(cand), no_cache=True)


_GET_ROUTES = {
    "/api/health": api_system.handle_health,
    "/api/skills": api_skills.handle_skills_list,
    "/api/plugins": api_skills.handle_plugins_list,
    "/api/mcp": api_mcp.handle_mcp_list,
    "/api/market": api_market.handle_market_list,
    "/api/tasks": api_system.handle_tasks,
    "/api/tools": api_chat.handle_tools,
    "/api/models": api_models.handle_models,
    "/api/models-config": api_models.handle_models_config_get,
    "/api/automations": api_models.handle_automations,
    "/api/settings": api_models.handle_settings_get,
    "/api/workers": api_models.handle_workers_get,
    "/api/image-config": api_models.handle_image_config_get,
    "/api/browse": api_files.handle_browse,
    "/api/trace": api_chat.handle_trace,
    "/api/memory/brief": api_system.handle_memory_brief,
    "/api/memory/scenes": api_system.handle_memory_scenes,
    "/api/artifacts": api_artifacts.handle_list,
    "/api/artifacts/categories": api_artifacts.handle_categories,
    "/api/program": api_chat.handle_program,   # Agent 即编译器：程序注册表 + 路由状态/预览
    "/api/memories": api_system.handle_memories_get,
    "/api/search": api_system.handle_search,
    "/api/feedback": api_system.handle_feedback_get,
    "/api/memory/links": api_system.handle_memory_links_get,
    "/api/sessions": api_sessions.handle_sessions_list,
    "/api/a2a": api_a2a.handle_a2a_directory_get,
    "/api/a2a/inbox": api_a2a.handle_a2a_inbox_get,
    # RAG 检索管理
    "/api/rag/documents": api_chat.handle_rag_documents,
    "/api/rag/search": api_chat.handle_rag_search,
    # 多智能体编排
    "/api/orchestration/agents": api_chat.handle_orchestration_agents,
    "/api/orchestration/modes": api_chat.handle_orchestration_modes,
    "/api/orchestration/history": api_chat.handle_orchestration_history_list,
    # 可观测性 - 会话回放
    "/api/replays": api_system.handle_replays,
    # 评估框架
    "/api/eval/datasets": api_system.handle_eval_datasets,
    "/api/eval/reports": api_system.handle_eval_reports,
    # 性能监控
    "/api/logs": handle_runtime_logs,
    "/api/health": handle_health_stats,
    "/api/performance": api_system.handle_performance_status,
    "/api/context/stats": api_system.handle_context_stats,
    "/api/tool-locks": api_system.handle_tool_locks,
    # 安全合规
    "/api/security/rbac": api_system.handle_security_rbac,
    "/api/durable/tasks": api_system.handle_durable_list_tasks,
    "/api/security/api-keys": api_system.handle_security_api_keys,
    "/api/security/audit": api_system.handle_security_audit,
    # 错误处理
    "/api/errors/categories": api_system.handle_error_categories,
    "/api/errors/codes": api_system.handle_error_codes,
    # 插件管理
    "/api/plugins/manager": api_skills.handle_plugin_manager_list,
    "/.well-known/agent-card.json": api_a2a.handle_agent_card,
    "/.well-known/agent.json": api_a2a.handle_agent_card,  # A2A v1.0.1 canonical 发现路径（与旧路径并存，兼容老 SDK）
    "/a2a": api_a2a.handle_a2a_method_not_allowed,
}
_GET_PREFIX = [
    ("/api/durable/tasks/", api_system.handle_durable_prefix_get),
    ("/api/skills/", api_skills.handle_skill_detail),
    ("/api/artifacts/file/", api_artifacts.handle_file),
    ("/artifacts/", serve_artifacts_static),
    ("/api/replays/", api_system.handle_replay_detail),
    ("/api/rag/documents/", api_chat.handle_rag_doc_prefix_get),
    ("/api/eval/reports/", api_system.handle_eval_report_detail),
    ("/api/orchestration/history/", api_chat.handle_orchestration_history_prefix_get),
]

_POST_ROUTES = {
    "/api/chat": api_chat.handle_chat,
    "/api/resume": api_chat.handle_resume,
    "/api/rollback": api_chat.handle_rollback,
    "/api/stop": api_chat.handle_stop,
    "/api/groups": api_chat.handle_groups,
    "/api/golden/draft": api_chat.handle_golden_draft,
    "/api/golden/draft-action": api_chat.handle_golden_draft_action,
    "/api/memory/brief": api_system.handle_memory_brief_post,
    "/api/memory/brief/regen": api_system.handle_memory_brief_regen,
    "/api/settings": api_models.handle_settings_post,
    "/api/memories": api_system.handle_memories_post,
    "/api/feedback": api_system.handle_feedback_post,
    "/api/memory/synthesize": api_system.handle_synthesize_post,
    "/api/memory/retract": api_system.handle_memory_retract,
    "/api/memory/reinstate": api_system.handle_memory_reinstate,
    "/api/memory/link": api_system.handle_memory_link,
    "/api/memory/rebuild-links": api_system.handle_memory_rebuild_links,
    "/api/sessions": api_sessions.handle_session_save,
    "/api/models-config": api_models.handle_models_config_post,
    "/api/models/discover": api_models.handle_models_discover,
    "/api/models/test": api_models.handle_models_test,
    "/api/image-config": api_models.handle_image_config_post,
    "/api/automations": api_models.handle_automations_post,
    "/api/workers": api_models.handle_worker_save,
    "/api/browse": api_files.handle_browse_post,
    "/api/a2a": api_a2a.handle_a2a_directory_post,
    "/a2a": api_a2a.handle_a2a_rpc,
    "/api/skills": api_skills.handle_skill_create,
    "/api/skills/import": api_skills.handle_skill_import,
    "/api/plugins": api_skills.handle_plugin_import,
    "/api/mcp": api_mcp.handle_mcp_add,
    "/api/mcp/toggle": api_mcp.handle_mcp_toggle,
    "/api/program": api_chat.handle_program_post,   # Agent 即编译器：register/set_routing/route/run
    "/api/market/install": api_market.handle_market_install,
    # RAG 添加文档
    "/api/rag/documents": api_chat.handle_rag_add,
    "/api/rag/upload": api_chat.handle_rag_upload,
    # 多智能体编排运行
    "/api/orchestration/run": api_chat.handle_orchestration_run,
    # 评估运行
    "/api/eval/run": api_system.handle_eval_run,
    "/api/eval/datasets": api_system.handle_eval_dataset_create,
    # 插件管理
    "/api/plugins/manager/enable": api_skills.handle_plugin_manager_enable,
    "/api/plugins/manager/disable": api_skills.handle_plugin_manager_disable,
    "/api/plugins/manager/uninstall": api_skills.handle_plugin_manager_uninstall,
    "/api/plugins/manager/install": api_skills.handle_plugin_manager_install,
    "/api/plugins/manager/update": api_skills.handle_plugin_manager_update,
    "/api/security/audit/cleanup": api_system.handle_security_audit_cleanup,
    # Schema
    "/api/schema/validate": api_system.handle_schema_validate,
    "/api/schema/typescript": api_system.handle_schema_typescript,
    # 错误处理
    "/api/errors/classify": api_system.handle_error_classify,
    # API 密钥管理
    "/api/security/api-keys": api_system.handle_security_api_key_create,
    # Durable Execution
    "/api/durable/tasks": api_system.handle_durable_create_task,
    "/api/durable/recover": api_system.handle_durable_recover,
}
_POST_PREFIX = [
    ("/api/skills/", api_skills.handle_skill_update),
    ("/api/a2a/inbox/", api_a2a.handle_a2a_inbox_post),
    ("/api/rag/documents/", api_chat.handle_rag_doc_prefix_post),
    ("/api/security/api-keys/", api_system.handle_security_api_key_prefix_post),
    ("/api/durable/tasks/", api_system.handle_durable_prefix_post),
]

_DELETE_ROUTES = {
    "/api/a2a": api_a2a.handle_a2a_delete,
    "/api/tasks": api_system.handle_tasks_delete,
    "/api/plugins": api_skills.handle_plugin_delete,
    "/api/mcp": api_mcp.handle_mcp_delete,
    "/api/market": api_market.handle_market_delete,
    "/api/image-config": api_models.handle_image_config_delete,
    "/api/automations": api_models.handle_automations_delete,
    "/api/models-config": api_models.handle_models_config_delete,
    "/api/memories": api_system.handle_memories_delete,
}
_DELETE_PREFIX = [
    ("/api/skills/", api_skills.handle_skill_delete),
    ("/api/sessions/", api_sessions.handle_session_delete),
    ("/api/artifacts/", api_artifacts.handle_delete),
    ("/api/a2a/inbox/", api_a2a.handle_a2a_inbox_delete),
    ("/api/rag/documents/", api_chat.handle_rag_doc_prefix_delete),
    ("/api/security/api-keys/", api_system.handle_security_api_key_delete),
    ("/api/durable/tasks/", api_system.handle_durable_prefix_delete),
    ("/api/orchestration/history/", api_chat.handle_orchestration_history_prefix_delete),
    ("/api/eval/reports/", api_system.handle_eval_reports_prefix_delete),
    ("/api/eval/datasets/", api_system.handle_eval_datasets_prefix_delete),
    ("/api/replays/", api_system.handle_replay_prefix_delete),
]

_POST_ALLOWED = {
    "/api/chat", "/api/resume", "/api/groups", "/api/golden/draft", "/api/golden/draft-action", "/api/memory/brief", "/api/memory/brief/regen", "/api/workers", "/api/settings",
    "/api/automations",
    "/api/memories", "/api/stop", "/api/models-config", "/api/image-config",
    "/api/profile", "/api/memory/synthesize",
    "/api/memory/retract", "/api/memory/reinstate", "/api/memory/link",
    "/api/memory/rebuild-links",
    "/api/models/discover",
    "/api/models/test",
    "/api/sessions", "/api/a2a", "/api/skills", "/api/upload", "/api/browse", "/api/rollback",
    "/api/plugins", "/", "/a2a",
    "/api/mcp", "/api/mcp/toggle",
    "/api/program",   # Agent 即编译器：register/set_routing/route/run（POST 门控白名单）
    "/api/market/install",
    "/api/feedback",
    # 新模块 POST 接口
    "/api/rag/documents",       # RAG 添加文档
    "/api/rag/upload",          # RAG 文件上传
    "/api/orchestration/run",   # 多智能体编排运行
    "/api/eval/run",            # 评估运行
    "/api/eval/datasets",       # 创建评估数据集
    "/api/plugins/manager/enable",     # 插件启用
    "/api/plugins/manager/disable",    # 插件禁用
    "/api/plugins/manager/uninstall",  # 插件卸载
    "/api/schema/validate",            # Schema 校验
    "/api/schema/typescript",          # TypeScript 类型生成
    "/api/errors/classify",            # 错误分类
    "/api/security/api-keys",          # 创建 API 密钥
    "/api/durable/tasks",               # 创建后台任务
    "/api/plugins/manager/install",     # 安装插件
    "/api/plugins/manager/update",      # 更新插件
    "/api/security/audit/cleanup",      # 清理审计日志
    "/api/durable/recover",             # 恢复未完成任务
}


class QuietServer(ThreadingHTTPServer):
    """静默客户端主动断连（不污染日志环）：刷新页面 / 取消请求 / SSE 断开时，
    handler 线程等请求行会收到连接中断——这是客户端行为不是服务端错误。"""

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, BrokenPipeError, ConnectionResetError)):
            return  # 连接中断：客户端已离开，无需 traceback
        super().handle_error(request, client_address)


if __name__ == "__main__":
    print(f"✦ AxiomSynapse Console → http://{HOST}:{PORT}")
    from app.models_config import configured_default_base_url, configured_default_model
    from app.scheduler import AutomationScheduler

    # 模型与其 base_url 都取自 models.json（DEEPSEEK_BASE_URL 现仅用于 /api/chat 降级直连，
    # 与默认模型无关，不宜再显示在横幅上，否则会出现「openrouter 模型 + deepseek 地址」的误导）
    model_line = configured_default_model() or "(未配置 default_model，需在模型配置页设置)"
    base_line = configured_default_base_url() or "-"
    print(f"  model = {model_line} · base = {base_line}")
    print("  Agent 引擎懒启动：首次 /api/chat 时连接 MCP Servers…")
    # 定时任务调度器（对齐 WorkBuddy automation）：守护线程扫描到期任务，
    # 经 run_async 桥接主事件循环执行 AGENT.run（引擎懒启动未完成前自动等待）
    AutomationScheduler(
        get_agent=lambda: AGENT if AGENT_STARTED else None,
        run_async_fn=run_async,
    ).start()
    server = QuietServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
