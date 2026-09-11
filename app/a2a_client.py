"""A2A client：向远程 A2A 1.0 agent 发 ``SendMessage``、查 ``GetTask``、拉取 AgentCard。

纯 stdlib（urllib），语言无关，与 ``app/a2a_server`` 协议对称。供主代理的
``a2a_delegate`` 工具调用，也供 ``a2a_registry.discover()`` 拉取卡片。

零外部依赖；``a2a_registry`` 延迟导入避免循环依赖。
"""
from __future__ import annotations

import json
import os
import uuid
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from app.a2a_server import PROTOCOL_VERSION  # 协议版本常量
from app.state_schema import sp

# A2A 出站 Bearer Token（与对端共享同一值）：发 SendMessage 时带 Authorization: Bearer <此值>
A2A_TOKEN = os.environ.get("SA_A2A_TOKEN", "")

DEFAULT_TIMEOUT = 180


def _post_jsonrpc(url: str, method: str, params: Dict, *, timeout: int = DEFAULT_TIMEOUT) -> Dict:
    payload = {"jsonrpc": "2.0", "id": "1", "method": method, "params": params}
    headers = {"Content-Type": "application/json"}
    if A2A_TOKEN:
        headers["Authorization"] = f"Bearer {A2A_TOKEN}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"A2A HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"A2A 网络错误: {exc.reason}") from exc


def fetch_agent_card(card_url: str, token: str = "") -> Dict:
    """拉取远程 AgentCard（GET）。card_url 可为 ``/.well-known/agent-card.json`` 或 ``/a2a``。

    ``token``：对端开启鉴权时携带 ``Authorization: Bearer <token>``。此前本函数
    一个 header 都不发，对端一旦要求鉴权，**发现阶段**（握手第一步）直接 401，
    连任务都发不出去。
    """
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    req = urllib.request.Request(card_url, method="GET", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(f"拉取 AgentCard 失败: {exc.reason}") from exc


def _normalize_result(result: Dict) -> Dict:
    """兼容不同 A2A 实现的响应包裹风格。

    - 标准 A2A 1.0：``result.{status, artifacts, id, contextId}`` 平铺在顶层；
    - Hermes 等实现：``result.task.{status, artifacts, id, ...}`` 多包一层 ``task``。
    统一展开为顶层结构，下游（delegate_to_agent / tasks_get 调用方）无感。
    """
    if isinstance(result.get("task"), dict):
        out = dict(result)
        out.update(result["task"])  # 展开 status/artifacts/id/contextId 到顶层
        out.pop("task", None)
        return out
    return result


def message_send(target_url: str, text: str, *, context_id: str = "", timeout: int = DEFAULT_TIMEOUT) -> Dict:
    """发送一条 A2A 1.0 文本任务（SendMessage），返回 Task（含 status + artifacts）。非流式（合并响应）。"""
    params: Dict[str, Any] = {
        "message": {
            "role": "ROLE_USER",
            "messageId": "m-" + uuid.uuid4().hex[:12],
            "parts": [{"text": text}],
        },
        "blocking": True,
    }
    if context_id:
        params["contextId"] = context_id
    resp = _post_jsonrpc(target_url, "SendMessage", params, timeout=timeout)
    if "error" in resp:
        raise RuntimeError(f"A2A error {resp['error']}")
    return _normalize_result(resp.get("result", {}))


def tasks_get(target_url: str, task_id: str) -> Dict:
    resp = _post_jsonrpc(target_url, "GetTask", {"id": task_id})
    if "error" in resp:
        raise RuntimeError(f"A2A error {resp['error']}")
    return _normalize_result(resp.get("result", {}))


def _resolve_target_url(agent_ref: str) -> str:
    """agent_ref 可为完整 URL，或 a2a_registry 中的 agent id（自动解析为根路径 / 端点）。

    A2A 1.0 的 RPC 入口在 POST /（根路径）；AgentCard 地址（``/.well-known/agent-card.json``）
    或遗留的 ``/a2a`` 后缀统一规整为 ``/``。
    """

    def _to_root(url: str) -> str:
        if url.endswith("/.well-known/agent-card.json"):
            return url[: -len("/.well-known/agent-card.json")] + "/"
        if url.endswith("/a2a"):
            return url[: -len("/a2a")] + "/"
        return url.rstrip("/") + "/"

    if agent_ref.startswith("http"):
        return _to_root(agent_ref)
    from app.a2a_registry import A2ARegistry  # 延迟导入，避免循环依赖

    entry = A2ARegistry().get(agent_ref)
    if not entry:
        raise RuntimeError(f"未在 a2a_registry 找到 agent '{agent_ref}'，请先注册对方卡片 URL")
    return _to_root(entry["card_url"])


def _extract_artifact_text(task: Dict) -> str:
    """从 A2A Task 中提取最终文本（兼容 1.0 纯 text 成员 / 0.3 type / 遗留 kind）。"""
    for art in task.get("artifacts", []):
        for part in art.get("parts", []):
            if part.get("text"):
                return part["text"]
    status_msg = task.get("status", {}).get("message", {})
    for part in status_msg.get("parts", []):
        if part.get("text"):
            return part["text"]
    return ""


def _delegate_raw(agent_ref: str, task_text: str, *, timeout: int = DEFAULT_TIMEOUT) -> Dict:
    """委派并取回结构化结果：``{text, peer, thread_id, transcript}``。

    ``transcript`` 为对端透传的远程 Agent 会话转录（list[dict]，可能为空/None）；
    ``thread_id`` 为对端执行线程 id。失败也返回字典（带 ``error`` 标记）。
    """
    try:
        target_url = _resolve_target_url(agent_ref)
        task = message_send(target_url, task_text, timeout=timeout)
    except Exception as exc:
        return {"text": f"[a2a] 调用 '{agent_ref}' 失败：{exc}", "error": True}
    text = _extract_artifact_text(task)
    if not text:
        text = f"[a2a] '{agent_ref}' 返回（无文本产物）：state={task.get('status', {}).get('state')}"
    return {
        "text": text,
        "peer": agent_ref,
        "thread_id": task.get("agentThreadId"),
        "transcript": task.get("agentTranscript"),
    }


def delegate_to_agent(agent_ref: str, task_text: str, *, timeout: int = DEFAULT_TIMEOUT) -> str:
    """主代理 ``a2a_delegate`` 工具入口：从 registry 解析目标 → SendMessage → 返回最终文本。

    ``agent_ref``：registry id（如 ``colleague-ai``）或完整 URL。
    向后兼容字符串接口（旧调用方无需改动）。
    """
    return _delegate_raw(agent_ref, task_text, timeout=timeout)["text"]


def delegate_and_record(agent_ref: str, task_text: str, *, timeout: int = DEFAULT_TIMEOUT) -> str:
    """委派并在本进程写共享转录存储，返回带 ``[a2a-dlg:<id>]`` 标记的文本。

    供 MCP 子进程（``a2a_delegate``）与主进程（``parallel_delegate`` 的 A2A 分支）共用：
    标记由 ``graph_runtime._exec_one`` 提取，转录挂到消息后在 UI 内联展示。
    若对端未回传转录（旧版 / 非同构对端），仅返回纯文本、不写存储、无标记。
    """
    raw = _delegate_raw(agent_ref, task_text, timeout=timeout)
    reply = raw.get("text", "")
    transcript = raw.get("transcript")
    if transcript:
        try:
            from app.a2a_delegations_store import record_delegation
            did = record_delegation(
                peer=raw.get("peer") or agent_ref,
                agent_ref=agent_ref,
                task=task_text,
                transcript=transcript,
                reply=reply,
            )
            return f"{reply}\n[a2a-dlg:{did}]"
        except Exception:  # noqa: BLE001 - 写存储失败则退回纯文本，不阻断委派
            pass
    return reply
