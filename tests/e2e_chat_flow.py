"""核心聊天流程端到端测试（API 级别，不依赖前端 UI）。

覆盖完整用户流程：
  1. 健康检查 → 服务可用
  2. 获取模型列表 → 至少有一个模型
  3. 创建会话 → 返回 session_id
  4. 发送消息（SSE 流式）→ 收到非空回复
  5. 获取会话列表 → 新会话在列表中
  6. 删除会话 → 会话被移除

依赖：
  - 服务运行在 http://127.0.0.1:8765（未运行则 skip，不阻塞纯后端单测）
  - 需要配置可用的模型 API Key（否则聊天会失败）

运行：
    pytest tests/e2e_chat_flow.py -v          # 单跑聊天流程 e2e
    pytest -q                                  # 全量（含 e2e）
"""
import os
import json
import time
import urllib.request
import urllib.error
from typing import Optional, Dict, Any

import pytest

BASE = os.environ.get("E2E_BASE", "http://127.0.0.1:8765")
TIMEOUT = 30  # 聊天可能需要较长时间


def _server_up() -> bool:
    """检查服务是否在运行。"""
    try:
        with urllib.request.urlopen(f"{BASE}/api/health", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def _api_call(method: str, path: str, body: Optional[Dict] = None,
              timeout: int = TIMEOUT) -> Dict[str, Any]:
    """通用 API 调用，返回解析后的 JSON。"""
    url = f"{BASE}{path}"
    data = json.dumps(body).encode("utf-8") if body else None
    req = urllib.request.Request(url, data=data, method=method)
    if body:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        return parsed.get("data", parsed)


def _parse_sse_stream(url: str, body: Dict, timeout: int = 60) -> str:
    """解析 SSE 流式响应，提取 assistant 消息内容。"""
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "text/event-stream")

    full_text = ""
    start_time = time.time()

    with urllib.request.urlopen(req, timeout=timeout) as resp:
        buffer = ""
        while True:
            if time.time() - start_time > timeout:
                break
            chunk = resp.read(1024)
            if not chunk:
                break
            buffer += chunk.decode("utf-8", errors="replace")
            lines = buffer.split("\n")
            buffer = lines[-1]  # 保留不完整的行
            for line in lines[:-1]:
                line = line.strip()
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        return full_text
                    try:
                        event = json.loads(payload)
                        # 尝试提取文本内容（兼容多种 SSE 格式）
                        if "content" in event:
                            full_text += event["content"]
                        elif "delta" in event and isinstance(event["delta"], str):
                            full_text += event["delta"]
                        elif "text" in event:
                            full_text += event["text"]
                        elif "message" in event and isinstance(event["message"], dict):
                            if "content" in event["message"]:
                                full_text += event["message"]["content"]
                    except (json.JSONDecodeError, KeyError):
                        pass

    return full_text


@pytest.mark.skipif(not _server_up(), reason=f"服务未运行（{BASE}），跳过聊天流程 e2e")
class TestChatFlow:
    """核心聊天流程端到端测试。"""

    session_id: Optional[str] = None

    def test_01_health_check(self):
        """1. 健康检查：服务可用，状态为 ok/running。"""
        data = _api_call("GET", "/api/health", timeout=5)
        assert data.get("status") in ("ok", "running", "healthy"), \
            f"健康检查状态异常: {data.get('status')}"
        assert "uptime_sec" in data or "uptime" in data, "缺少运行时间字段"

    def test_02_model_list(self):
        """2. 模型列表：至少有一个可用模型。"""
        data = _api_call("GET", "/api/models", timeout=10)
        models = data.get("models", [])
        assert len(models) > 0, "模型列表为空"
        # 保存第一个模型供后续使用
        self.__class__.model = models[0]
        print(f"  使用模型: {models[0]}")

    def test_03_create_session(self):
        """3. 创建会话：保存指定 id 的会话。"""
        import uuid
        session_id = f"e2e-test-{uuid.uuid4().hex[:8]}"
        _api_call("POST", "/api/sessions", {
            "id": session_id,
            "title": "E2E 测试会话",
            "messages": [],
            "ts": int(time.time()),
        }, timeout=10)
        self.__class__.session_id = session_id
        print(f"  创建会话: {session_id}")

    def test_04_send_message(self):
        """4. 发送消息：SSE 流式返回非空回复。"""
        assert self.session_id, "session_id 未初始化（测试 03 可能失败）"

        # 尝试 SSE 流式聊天
        try:
            reply = _parse_sse_stream(f"{BASE}/api/chat", {
                "messages": [{"role": "user", "content": "你好，请用一句话介绍你自己"}],
                "thread_id": self.session_id,
                "stream": True,
            }, timeout=60)
        except Exception as e:
            # SSE 失败时，尝试非流式
            print(f"  SSE 流式失败，尝试非流式: {e}")
            data = _api_call("POST", "/api/chat", {
                "messages": [{"role": "user", "content": "你好，请用一句话介绍你自己"}],
                "thread_id": self.session_id,
                "stream": False,
            }, timeout=60)
            reply = data.get("reply", "") or data.get("content", "") or str(data)

        assert len(reply.strip()) > 0, "AI 回复为空"
        assert reply.strip() != "0", "AI 回复为异常值 '0'"
        print(f"  AI 回复长度: {len(reply)} 字符")
        print(f"  AI 回复预览: {reply[:100]}...")

    def test_05_session_in_list(self):
        """5. 会话列表：新创建的会话在列表中。"""
        assert self.session_id, "session_id 未初始化"

        data = _api_call("GET", "/api/sessions", timeout=10)
        sessions = data.get("threads") or data.get("sessions") or []
        # 会话列表元素可能是字符串（id）或字典
        session_ids = []
        for s in sessions:
            if isinstance(s, str):
                session_ids.append(s)
            elif isinstance(s, dict):
                session_ids.append(s.get("id") or s.get("session_id") or s.get("thread_id"))
        assert self.session_id in session_ids, \
            f"会话 {self.session_id} 不在列表中，列表中有 {len(sessions)} 个会话"
        print(f"  会话列表中共有 {len(sessions)} 个会话")

    def test_06_delete_session(self):
        """6. 删除会话：会话被成功移除。"""
        assert self.session_id, "session_id 未初始化"

        # 删除会话
        try:
            _api_call("DELETE", f"/api/sessions/{self.session_id}", timeout=10)
        except urllib.error.HTTPError as e:
            # 有些实现用 POST 删除
            if e.code == 405:
                _api_call("POST", f"/api/sessions/{self.session_id}/delete", timeout=10)
            else:
                raise

        # 验证会话已被删除
        data = _api_call("GET", "/api/sessions", timeout=10)
        sessions = data.get("threads") or data.get("sessions") or []
        session_ids = []
        for s in sessions:
            if isinstance(s, str):
                session_ids.append(s)
            elif isinstance(s, dict):
                session_ids.append(s.get("id") or s.get("session_id") or s.get("thread_id"))
        assert self.session_id not in session_ids, \
            f"会话 {self.session_id} 删除后仍在列表中"
        print(f"  会话 {self.session_id} 已删除")


@pytest.mark.skipif(not _server_up(), reason=f"服务未运行（{BASE}），跳过 e2e")
def test_settings_roundtrip():
    """设置往返：修改设置 → 保存 → 重新读取验证。"""
    # 读取当前设置
    original = _api_call("GET", "/api/settings", timeout=10)
    original_max_steps = original.get("max_steps")

    try:
        # 修改设置
        new_max_steps = (original_max_steps or 20) + 5
        _api_call("POST", "/api/settings", {"max_steps": new_max_steps}, timeout=10)

        # 重新读取验证
        updated = _api_call("GET", "/api/settings", timeout=10)
        assert updated.get("max_steps") == new_max_steps, \
            f"设置保存失败，期望 {new_max_steps}，实际 {updated.get('max_steps')}"
        print(f"  设置往返成功: max_steps {original_max_steps} -> {new_max_steps}")
    finally:
        # 还原原始设置
        if original_max_steps is not None:
            _api_call("POST", "/api/settings", {"max_steps": original_max_steps}, timeout=10)
