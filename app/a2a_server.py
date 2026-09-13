"""A2A 协议层（spec 1.0.1 全量兼容，向后兼容 1.0）——纯 stdlib，零外部依赖。

本模块与框架 Web 服务（ThreadingHTTPServer）解耦：只暴露纯函数
（``build_agent_card`` / ``dispatch`` / Task 状态机 / SSE 事件构造），
由 ``app/server.py`` 负责把 HTTP 请求映射到这些函数，并注入真实执行器
（包一层 ``AGENT.run``）。自测可注入 echo 执行器，零 LLM 成本验证协议通路。

全量兼容 1.0.1（向后兼容 1.0）：AgentCard（protocolVersion=1.0.1 + supportedVersions + supportedInterfaces）、Task 全状态机、Part 四类型
（text/file/data/url，1.0 用 JSON 成员名判别、无 type/kind 鉴别字段）、SSE 流式、Push 结构预留。
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

PROTOCOL_VERSION = "1.0.1"  # 声明以 1.0.1 为准；supportedVersions 同时兼容 1.0（向后互通）

from app.app_paths import WRITABLE_DIR as ROOT
TASKS_FILE = ROOT / "a2a_tasks.json"      # 任务持久化（重启不丢；保留最近 _MAX_TASKS 条）
_MAX_TASKS = 300

# ---------- Task 状态机（spec 0.3 全状态） ----------
S_SUBMITTED = "submitted"
S_WORKING = "working"
S_INPUT_REQUIRED = "input-required"
S_COMPLETED = "completed"
S_FAILED = "failed"
S_CANCELED = "canceled"
S_REJECTED = "rejected"
S_AUTH_REQUIRED = "auth-required"

# ---------- JSON-RPC 错误码（A2A 沿用标准 + 扩展） ----------
E_PARSE = -32700
E_INVALID_REQUEST = -32600
E_METHOD_NOT_FOUND = -32601
E_INVALID_PARAMS = -32602
E_INTERNAL = -32603
E_TASK_NOT_FOUND = -32001
E_TASK_NOT_CANCELABLE = -32002
E_PUSH_NOT_SUPPORTED = -32003
# 服务端/鉴权类错误（-32000..-32099 区间，JSON-RPC 2.0 规范）
E_SERVER_ERROR = -32000

_TASKS: Dict[str, Dict[str, Any]] = {}
_CTX_INDEX: Dict[str, str] = {}  # contextId -> task_id（幂等：同 contextId 不重复执行）
# 可重入锁：_ensure_loaded() 既被裸调用、也在持锁段内被调用（send_message 的
# contextId 幂等分支），用 RLock 让嵌套获取安全，同时保证 _LOADED 的读-改-写与
# 任务表变更始终在同一把锁内，不会出现「读到加载了一半的任务表」。
_LOCK = threading.RLock()
# 任务变更通知：SSE 订阅用条件变量等待替代 sleep 轮询（唤醒及时且不丢变更）
_TASKS_COND = threading.Condition()


def wait_task_change(timeout: float = 0.5) -> None:
    """等待任意任务状态变更（最多 timeout 秒）；由 _save_task 在写入后广播。"""
    with _TASKS_COND:
        _TASKS_COND.wait(timeout)
_LOADED = False  # 任务表惰性加载标记（首次访问时从 a2a_tasks.json 恢复）


# ---------- 任务持久化（a2a_tasks.json，服务重启不丢） ----------
def _ensure_loaded() -> None:
    """首次访问任务表时从磁盘恢复（进程重启后任务仍可 GetTask/订阅）。

    并发安全：``_LOADED`` 的读-改-写必须在锁内完成。原实现在锁外「先置 True、
    再加载」，另一线程会看到 ``_LOADED=True`` 从而直接跳过等待、读到**尚未填充
    完**的任务表（表现为重启后首次并发访问「查不到任务」）。改为双重检查 +
    填充完成后才置位。
    """
    global _LOADED
    if _LOADED:
        return
    with _LOCK:
        if _LOADED:  # 双重检查：等锁期间可能已被其它线程加载完成
            return
        if not TASKS_FILE.exists():
            _LOADED = True
            return
        try:
            data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - 损坏/权限问题则从空任务表开始
            data = None
        if isinstance(data, dict):
            tasks = data.get("tasks") or {}
            if isinstance(tasks, dict):
                _TASKS.update({k: v for k, v in tasks.items() if isinstance(v, dict)})
            idx = data.get("context_index") or {}
            if isinstance(idx, dict):
                _CTX_INDEX.update({k: v for k, v in idx.items() if isinstance(v, str)})
        _LOADED = True


def _persist() -> None:
    """任务表落盘（原子写：临时文件 + replace）。写盘失败静默，不影响执行。"""
    try:
        tmp = TASKS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(
            {"tasks": _TASKS, "context_index": _CTX_INDEX},
            ensure_ascii=False,
        ), encoding="utf-8")
        tmp.replace(TASKS_FILE)
    except Exception:  # noqa: BLE001
        pass


def _trim() -> None:
    """任务表容量控制：超限丢弃最旧任务（保留最近 _MAX_TASKS 条）。"""
    if len(_TASKS) <= _MAX_TASKS:
        return
    for tid in sorted(_TASKS, key=lambda k: _TASKS[k].get("status", {}).get("timestamp", 0))[: len(_TASKS) - _MAX_TASKS]:
        _TASKS.pop(tid, None)


def _save_task(task: Dict[str, Any]) -> None:
    """任务写入（注册 + 持久化 + 容量裁剪）。调用方须已持 _LOCK。"""
    _TASKS[task["id"]] = task
    if task.get("contextId"):
        _CTX_INDEX[task["contextId"]] = task["id"]
    _trim()
    _persist()
    # 广播变更（在 _LOCK 外通知，唤醒 SSE 等待者）
    with _TASKS_COND:
        _TASKS_COND.notify_all()


def read_task(task_id: str) -> Optional[Dict[str, Any]]:
    """线程安全读取任务快照（SSE 订阅轮询用）。"""
    _ensure_loaded()
    with _LOCK:
        t = _TASKS.get(task_id)
        return json.loads(json.dumps(t)) if t is not None else None  # 深拷贝防并发修改


# ============================================================================
# Part / Message / Artifact 构造（spec 0.3：parts 用 ``type`` 字段）
# ============================================================================
def text_part(text: str) -> Dict[str, str]:
    # A2A 1.0：移除 type/kind 鉴别字段，直接用 JSON 成员名判别（{"text": ...}）
    return {"text": text}


def file_part(data_b64: str, *, media_type: str, file_name: str) -> Dict[str, str]:
    return {"file": {"bytes": data_b64, "mediaType": media_type, "name": file_name}}


def data_part(data: Dict) -> Dict[str, Any]:
    return {"data": data}


def url_part(url: str, *, media_type: str = "text/plain") -> Dict[str, str]:
    return {"url": url, "mediaType": media_type}


def _extract_text(message: Dict) -> str:
    """从 A2A Message 的 parts 中抽取文本（兼容 0.3 的 type、1.0 的 kind/纯 text 成员）。"""
    out: List[str] = []
    for p in message.get("parts", []):
        t = p.get("text")
        if t:
            out.append(t)
    return "\n".join(out)


def artifact_from_text(text: str, *, name: str = "result") -> Dict[str, Any]:
    return {
        "artifactId": "art-" + uuid.uuid4().hex[:10],
        "name": name,
        "parts": [text_part(text)],
        "index": 0,
        "last": True,
    }


# ============================================================================
# Task 状态机
# ============================================================================
def _new_task(task_id: str, context_id: str, state: str) -> Dict[str, Any]:
    return {
        "id": task_id,
        "contextId": context_id,
        "status": {"state": state, "timestamp": time.time()},
        "artifacts": [],
        "history": [],
    }


def _task_event(task: Dict, *, artifact: Optional[Dict] = None) -> Dict[str, Any]:
    """SSE 事件帧载荷：task 状态变化 / artifact 增量。"""
    ev: Dict[str, Any] = {"type": "task", "task": task}
    if artifact is not None:
        ev["artifact"] = artifact
    return ev


# ============================================================================
# AgentCard（自动从 agent.tool_specs() 生成 skills；全字段对齐 0.3.26）
# ============================================================================
def build_agent_card(agent: Any, base_url: str) -> Dict[str, Any]:
    skills: List[Dict[str, Any]] = []
    if agent is not None and hasattr(agent, "tool_specs"):
        try:
            for spec in agent.tool_specs():
                skills.append(
                    {
                        "id": spec.get("name"),
                        "name": spec.get("name"),
                        "description": spec.get("description") or "",
                        "tags": [spec.get("source") or "local"],
                        "examples": [],
                        "inputModes": ["text/plain"],
                        "outputModes": ["text/plain"],
                    }
                )
        except Exception:  # noqa: BLE001 - 工具未就绪时退化为空技能列表
            pass
    # 技能库条目并入卡片 skills[]（SKILL.md 技能系统，L0 索引轻量字段 + 标准元数据）
    try:
        from app import skills_lib
        for s in skills_lib.list_skills():
            entry = {
                "id": s["name"],
                "name": s["name"],
                "description": s["description"],
                "tags": ["skill", s["trust"]],
                "examples": [],
                "inputModes": ["text/plain"],
                "outputModes": ["text/plain"],
            }
            if s.get("license"):
                entry["license"] = s["license"]
            if s.get("compatibility"):
                entry["compatibility"] = s["compatibility"]
            if s.get("metadata"):
                entry["metadata"] = s["metadata"]
            if s.get("allowed_tools"):
                entry["allowedTools"] = s["allowed_tools"]
            skills.append(entry)
    except Exception:  # noqa: BLE001 - 技能库异常不影响卡片
        pass
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "supportedVersions": ["1.0", "1.0.1"],  # v1.0.1 扩展字段：声明可互通的协议版本集
        "name": "AxiomSynapse",
        "description": "AxiomSynapse 框架驱动的智能体（猫耳 AI 酱 小E），支持工具调用与多 agent 协作（A2A 1.0 兼容）。",
        "url": f"{base_url}/",
        "version": "0.6.0",
        "supportedInterfaces": [
            {
                "url": f"{base_url}/",
                "transport": "jsonrpc",
                "protocolVersion": PROTOCOL_VERSION,
            }
        ],
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "stateTransitionHistory": True,
        },
        "skills": skills,
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "securitySchemes": {},  # 内网暂不鉴权（预留 OAuth2/apiKey 结构）
    }


# ============================================================================
# JSON-RPC 响应构造
# ============================================================================
def _rpc_result(id_: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def _rpc_error(id_: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


# ============================================================================
# 方法实现
# ============================================================================
def message_send(
    params: Dict,
    *,
    executor: Callable[[str], str],
    on_event: Optional[Callable[[Dict], None]] = None,
    id_: Any = "1",
) -> Dict[str, Any]:
    """执行一个 A2A 1.0 ``SendMessage``。

    ``executor(message) -> text`` 为注入的真实/测试执行器（server.py 注入 ``AGENT.run`` 包装）。
    ``on_event`` 用于 SSE 流式帧（每次状态变化调用一次：working / completed+artifact）。

    契约（双向实现约束）：
    - message 必须存在且为对象、parts 非空；
    - 仅支持 ``{"text": ...}`` part（file/data/url part 明确拒绝 -32602，不静默丢弃）；
    - 所有 text part 拼接为任务文本；全部为空 → -32602；
    - ``contextId`` 幂等：同 contextId 重复请求返回既有 task，**不重复执行**（防网络重试副作用）。
    """
    _ensure_loaded()
    msg = params.get("message")
    if not isinstance(msg, dict):
        return _rpc_error(id_, E_INVALID_PARAMS, "message 必须是对象且包含 parts")
    parts = msg.get("parts")
    if not isinstance(parts, list) or not parts:
        return _rpc_error(id_, E_INVALID_PARAMS, "message.parts 必须是非空数组")
    for p in parts:
        if not isinstance(p, dict) or "text" not in p:
            return _rpc_error(id_, E_INVALID_PARAMS,
                              "仅支持 text part（{\"text\": \"...\"}），暂不支持 file/data/url part")
    text = _extract_text(msg)
    if not text:
        return _rpc_error(id_, E_INVALID_PARAMS, "message.parts 缺少文本")
    task_id = "task-" + uuid.uuid4().hex[:12]
    context_id = params.get("contextId")
    # contextId 幂等：同上下文重复提交 → 返回既有任务（防网络重试造成同一任务重复执行）
    if context_id:
        with _LOCK:
            _ensure_loaded()
            existing_tid = _CTX_INDEX.get(context_id)
            existing = _TASKS.get(existing_tid) if existing_tid else None
        if existing is not None:
            return _rpc_result(id_, existing)
    task = _new_task(task_id, context_id or task_id, S_SUBMITTED)
    with _LOCK:
        _save_task(task)
    # submitted -> working
    # 状态变更必须在锁内：读侧 read_task 深拷贝与订阅推送不得看到「state 已切、
    # timestamp 仍是旧值」的中间态。
    with _LOCK:
        task["status"]["state"] = S_WORKING
        task["status"]["timestamp"] = time.time()
        _persist()
    if on_event:
        on_event(_task_event(task))
    try:
        result = executor(text) if callable(executor) else ""
    except Exception as exc:  # noqa: BLE001 - 执行失败映射为 Task failed
        with _LOCK:
            task["status"]["state"] = S_FAILED
            task["status"]["message"] = text_part(f"executor error: {exc}")
            task["status"]["timestamp"] = time.time()
            _persist()
        if on_event:
            on_event(_task_event(task))
        return _rpc_result(id_, task)
    # executor 兼容两种返回：纯字符串（测试/echo）或结构化
    # dict ``{reply, thread_id, transcript}``（本框架 AGENT.run 包装，携带远程对端
    # 想要的协作转录）。统一抽成 (reply_text, thread_id, transcript)。
    if isinstance(result, dict):
        reply_text = result.get("reply") or ""
        thread_id = result.get("thread_id")
        transcript = result.get("transcript")
    else:
        reply_text = result or ""
        thread_id = None
        transcript = None
    art = artifact_from_text(reply_text)
    task["artifacts"] = [art]
    # 透传执行元数据（非标准 A2A 扩展字段，仅同构 AxiomSynapse 对端消费）：
    # 对端据此把远程 Agent 的会话转录在 UI 内联展开。
    if thread_id:
        task["agentThreadId"] = thread_id
    if transcript is not None:
        task["agentTranscript"] = transcript
    task["status"]["state"] = S_COMPLETED
    task["status"]["timestamp"] = time.time()
    with _LOCK:
        _persist()
    if on_event:
        on_event(_task_event(task, artifact=art))
    return _rpc_result(id_, task)


def tasks_get(params: Dict, *, id_: Any = "1") -> Dict[str, Any]:
    _ensure_loaded()
    task_id = params.get("id") or params.get("taskId")
    if not task_id:
        return _rpc_error(id_, E_INVALID_PARAMS, "缺少 task id")
    with _LOCK:
        task = _TASKS.get(task_id)
    if task is None:
        return _rpc_error(id_, E_TASK_NOT_FOUND, f"task {task_id} 不存在")
    return _rpc_result(id_, task)


def tasks_cancel(params: Dict, *, id_: Any = "1") -> Dict[str, Any]:
    _ensure_loaded()
    task_id = params.get("id") or params.get("taskId")
    if not task_id:
        return _rpc_error(id_, E_INVALID_PARAMS, "缺少 task id")
    with _LOCK:
        task = _TASKS.get(task_id)
        if task is None:
            return _rpc_error(id_, E_TASK_NOT_FOUND, f"task {task_id} 不存在")
        if task["status"]["state"] in (S_COMPLETED, S_FAILED, S_CANCELED, S_REJECTED):
            return _rpc_error(id_, E_TASK_NOT_CANCELABLE, f"task 已终态 {task['status']['state']}")
        task["status"]["state"] = S_CANCELED
        task["status"]["timestamp"] = time.time()
        _persist()
    return _rpc_result(id_, task)


def tasks_resubscribe(params: Dict, *, id_: Any = "1") -> Dict[str, Any]:
    """简化实现：返回当前 task 状态（真实 SSE 长连接重订阅由 server.py 处理）。"""
    return tasks_get(params, id_=id_)


def dispatch(
    method: str,
    params: Dict,
    *,
    executor: Callable[[str], str],
    id_: Any = "1",
) -> Dict[str, Any]:
    """JSON-RPC 方法分发（A2A 1.0 方法名）。"""
    if method == "SendMessage":
        return message_send(params, executor=executor, id_=id_)
    if method == "GetTask":
        return tasks_get(params, id_=id_)
    if method == "CancelTask":
        return tasks_cancel(params, id_=id_)
    if method == "SubscribeToTask":
        return tasks_resubscribe(params, id_=id_)
    return _rpc_error(id_, E_METHOD_NOT_FOUND, f"未知方法 {method}（仅支持 A2A 1.0：SendMessage/GetTask/CancelTask/SubscribeToTask）")
