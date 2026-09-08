"""WebSocket 事件总线 + 连接管理器。

全局单例 EventBus：服务端任何模块都可以 publish(topic, event)，
WebSocketManager 订阅后推送到所有匹配的 WS 客户端。
支持主题订阅（logs / hitl / agent / sessions / settings / custom）。
"""
import asyncio
import json
import logging
import threading
import time
import uuid
from typing import Any, Dict, Optional, Set

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class EventBus:
    """进程内事件总线：线程安全 publish，异步 subscriber 回调。

    服务端同步代码（如 server._broadcast）可在任意线程调用 publish，
    事件进入队列，由后台线程分发给 subscriber（asyncio 回调通过 run_coroutine_threadsafe）。
    """

    def __init__(self):
        self._subscribers: Dict[str, Set] = {}  # topic -> set of callback
        self._lock = threading.Lock()
        self._queue: "asyncio.Queue" = None  # 延迟初始化，绑定到事件循环
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._started = False

    def init(self, loop: asyncio.AbstractEventLoop):
        """绑定事件循环并启动分发协程（在 FastAPI startup 时调用）。"""
        self._loop = loop
        self._queue = asyncio.Queue()
        if not self._started:
            self._started = True
            asyncio.run_coroutine_threadsafe(self._dispatch_loop(), loop)

    def subscribe(self, topic: str, callback) -> str:
        """订阅主题，返回 subscription_id 用于取消。callback(topic, event)。"""
        sub_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._subscribers.setdefault(topic, set()).add((sub_id, callback))
        return sub_id

    def unsubscribe(self, sub_id: str):
        with self._lock:
            for topic, subs in self._subscribers.items():
                self._subscribers[topic] = {(sid, cb) for sid, cb in subs if sid != sub_id}

    def publish(self, topic: str, event: Dict[str, Any]):
        """发布事件（线程安全，可在任意线程调用）。"""
        if self._loop is None:
            return  # 未初始化（旧 http.server 模式下不报错）
        try:
            asyncio.run_coroutine_threadsafe(self._queue.put((topic, event)), self._loop)
        except Exception as e:
            logger.warning(f"[EventBus] publish failed: topic={topic}, error={e}")

    async def _dispatch_loop(self):
        """后台协程：从队列取事件，分发给订阅者。"""
        while True:
            try:
                topic, event = await self._queue.get()
                with self._lock:
                    subs = list(self._subscribers.get(topic, set()))
                for sub_id, cb in subs:
                    try:
                        if asyncio.iscoroutinefunction(cb):
                            await cb(topic, event)
                        else:
                            cb(topic, event)
                    except Exception as e:
                        logger.warning(f"[EventBus] subscriber callback error: sub_id={sub_id}, topic={topic}, error={e}")
            except Exception as e:
                logger.error(f"[EventBus] dispatch loop error: {e}", exc_info=True)
                await asyncio.sleep(0.1)  # 避免死循环打爆 CPU


# 全局单例
bus = EventBus()


class WebSocketManager:
    """管理所有 WS 连接，按主题订阅，支持服务端推送和客户端消息。"""

    def __init__(self):
        self._connections: Dict[str, WebSocket] = {}  # conn_id -> websocket
        self._subs: Dict[str, Set[str]] = {}  # conn_id -> set of topics
        self._lock = threading.Lock()
        self._bus_subs: Dict[str, str] = {}  # conn_id -> eventbus subscription_id

    async def connect(self, websocket: WebSocket) -> str:
        await websocket.accept()
        conn_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._connections[conn_id] = websocket
            self._subs[conn_id] = set()
        # 默认订阅 logs 和 agent
        await self._subscribe(conn_id, "logs")
        await self._subscribe(conn_id, "agent")
        # 推送连接确认
        await self._send(conn_id, {"type": "connected", "conn_id": conn_id, "ts": time.time()})
        return conn_id

    def disconnect(self, conn_id: str):
        with self._lock:
            self._connections.pop(conn_id, None)
            topics = self._subs.pop(conn_id, set())
        bus_sub = self._bus_subs.pop(conn_id, None)
        if bus_sub:
            bus.unsubscribe(bus_sub)

    async def _subscribe(self, conn_id: str, topic: str):
        with self._lock:
            if conn_id in self._subs:
                self._subs[conn_id].add(topic)
        # 每个连接用一个 bus 订阅回调，内部按 topic 过滤
        if conn_id not in self._bus_subs:
            sub_id = bus.subscribe("*", self._on_bus_event(conn_id))
            self._bus_subs[conn_id] = sub_id

    async def _unsubscribe(self, conn_id: str, topic: str):
        with self._lock:
            if conn_id in self._subs:
                self._subs[conn_id].discard(topic)

    def _on_bus_event(self, conn_id: str):
        """EventBus 回调：检查该连接是否订阅了 topic，是则推送。"""
        async def callback(topic: str, event: Dict[str, Any]):
            # 只在锁内读取状态，不持有锁做 IO
            with self._lock:
                subscribed = topic in self._subs.get(conn_id, set()) or "*" in self._subs.get(conn_id, set())
                ws = self._connections.get(conn_id)
            if subscribed and ws:
                try:
                    await ws.send_json({"type": topic, "data": event, "ts": time.time()})
                except Exception as e:
                    logger.debug(f"[ws] send failed, disconnecting conn={conn_id}: {e}")
                    self.disconnect(conn_id)
        return callback

    async def _send(self, conn_id: str, message: Dict[str, Any]):
        with self._lock:
            ws = self._connections.get(conn_id)
        if ws:
            try:
                await ws.send_json(message)
            except Exception as e:
                logger.debug(f"[ws] _send failed, disconnecting conn={conn_id}: {e}")
                self.disconnect(conn_id)

    async def broadcast(self, topic: str, event: Dict[str, Any], exclude: Optional[str] = None):
        """主动广播给所有订阅了 topic 的连接（exclude 指定 conn_id 排除，用于多标签页同步回显）。"""
        with self._lock:
            targets = [
                cid for cid, topics in self._subs.items()
                if (topic in topics or "*" in topics) and cid != exclude
            ]
        # 并行发送，避免某个慢连接阻塞其他连接
        message = {"type": topic, "data": event, "ts": time.time()}
        await asyncio.gather(*[self._send(cid, message) for cid in targets], return_exceptions=True)

    async def handle_message(self, conn_id: str, message: Dict[str, Any]):
        """处理客户端发来的消息。

        支持：
        - subscribe/unsubscribe：主题订阅
        - broadcast：多标签页同步广播（服务端转发给其他连接）
        - stop：停止指定 thread 的 agent
        - hitl_decision：HITL 审批决定
        - ping：心跳
        """
        msg_type = message.get("type", "")
        if msg_type == "ping":
            await self._send(conn_id, {"type": "pong", "ts": time.time()})

        elif msg_type == "subscribe":
            topic = message.get("topic", "")
            if topic:
                await self._subscribe(conn_id, topic)
                await self._send(conn_id, {"type": "subscribed", "topic": topic})

        elif msg_type == "unsubscribe":
            topic = message.get("topic", "")
            if topic:
                await self._unsubscribe(conn_id, topic)
                await self._send(conn_id, {"type": "unsubscribed", "topic": topic})

        elif msg_type == "broadcast":
            # 多标签页同步：客户端发事件，服务端转发给其他连接
            topic = message.get("topic", "custom")
            event = message.get("data", {})
            await self.broadcast(topic, event, exclude=conn_id)

        elif msg_type == "stop":
            thread_id = message.get("thread_id", "")
            if thread_id:
                self._stop_agent(thread_id)
                await self._send(conn_id, {"type": "stopped", "thread_id": thread_id})

        elif msg_type == "hitl_decision":
            thread_id = message.get("thread_id", "")
            decision = message.get("decision", "approve")
            note = message.get("note", "")
            if thread_id:
                self._hitl_decision(thread_id, decision, note)
                await self._send(conn_id, {"type": "hitl_submitted", "thread_id": thread_id, "decision": decision})

    @staticmethod
    def _stop_agent(thread_id: str):
        """停止指定 thread 的 agent（调用 server.py 的全局状态）。"""
        try:
            from app.bootstrap import _RUNNING
            fut = _RUNNING.get(thread_id)
            if fut:
                fut.cancel()
        except Exception as e:
            logger.warning(f"[ws] _stop_agent failed: thread={thread_id}, error={e}")

    @staticmethod
    def _hitl_decision(thread_id: str, decision: str, note: str):
        """HITL 审批决定（调用现有 resume 逻辑）。"""
        try:
            from app.bootstrap import _LOOP
            from app.api_chat import handle_resume
            # 构造一个最小 adapter 来调用 handle_resume
            # 直接走事件循环执行 resume
            body = {"thread_id": thread_id, "decision": decision, "note": note}
            # handle_resume 需要 h 参数，用一个最小 mock
            import asyncio

            class _MiniH:
                def __init__(self):
                    self.request_id = uuid.uuid4().hex[:16]
                    from app.bootstrap import _SVC
                    self.svc = _SVC
                def _json(self, code, data):
                    pass
                def _success(self, data=None, **extra):
                    pass
                def _error(self, code, msg, code2="", details=None):
                    pass

            h = _MiniH()
            # handle_resume 是同步函数，内部用 run_async 桥接
            handle_resume(h, body)
        except Exception as exc:
            print(f"[ws] hitl_decision failed: {exc}", flush=True)

    @property
    def connection_count(self) -> int:
        with self._lock:
            return len(self._connections)


# 全局单例
ws_manager = WebSocketManager()
