"""Exercise the HTTP chat helpers against a real MCP subprocess on another loop."""
import asyncio
import json
import sys
import threading
from types import SimpleNamespace

from app.agent_engine import ToolAgent
from app.api_chat import _chat_json, _chat_sse, handle_program_post
from app.mcp_adapter import MCPToolAdapter
from app.memory_store import MemoryStore
from synapse_agent import BaseLLMAdapter, LLMResult


def test_json_and_sse_use_mcp_owner_loop(tmp_path, monkeypatch):
    import app.bootstrap as bootstrap
    class EchoModel(BaseLLMAdapter):
        def __init__(self):
            self.calls = 0
        async def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls % 2:
                return LLMResult(content="", model="test", tool_calls=[{
                    "id": "echo-call", "type": "function", "function": {
                        "name": "echo", "arguments": json.dumps({"message": f"hello-{self.calls}"})}}])
            return LLMResult(content="MCP OK", model="test")
    owner = asyncio.new_event_loop()
    thread = threading.Thread(target=owner.run_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(bootstrap, "_LOOP", owner)
    model = EchoModel()
    agent = ToolAgent(llm_adapter=model, memory=MemoryStore(tmp_path / "memory.db"),
                      enable_planning=False, enable_verification=False, active_groups=["mock"], echo=False)
    adapter = MCPToolAdapter([sys.executable, "-c",
        "from app.mcp_adapter import mock_stdio_server; mock_stdio_server()"], name="mock")
    call_loops = []
    original_call = adapter.call_tool
    async def call_tool(name, arguments):
        call_loops.append(asyncio.get_running_loop())
        return await original_call(name, arguments)
    monkeypatch.setattr(adapter, "call_tool", call_tool)
    ctx = SimpleNamespace(agent=agent, ensure_agent=lambda: "", running={},
                          svc=SimpleNamespace(replay_manager=None))
    async def setup():
        await agent.add_mcp_adapter(adapter)
        agent._build_graph()
    async def scenario():
        response = await _chat_json(ctx, "mcp-json", "echo", None, None)
        data = json.loads(response.body)
        assert data["ok"] and data["data"]["tools_used"] == ["echo"]
        assert data["data"]["reply"] == "MCP OK"
        events = []
        async for frame in _chat_sse(None, ctx, "mcp-sse", "echo", None, None):
            if frame.startswith(b"data: "):
                events.append(json.loads(frame[6:]))
        done = next(event for event in events if event["type"] == "done")
        assert done["tools_used"] == ["echo"] and done["reply"] == "MCP OK"
        assert not any(event["type"] == "error" for event in events)
        from app.program.schema import ProgramArtifact
        from starlette.requests import Request
        agent._programs["mcp-program"] = ProgramArtifact.model_validate({
            "id": "mcp-program", "version": 1,
            "task": {"description": "echo", "intent": "echo"},
            "nodes": [{"id": "call", "kind": "tool", "tool": "echo", "args": {"message": "program"}},
                      {"id": "answer", "kind": "llm", "prompt": "Summarize"}],
            "edges": [["call", "answer"]], "provenance": {"compiled_by": "manual"}})
        model.calls = 5
        request = Request({"type": "http", "method": "POST", "path": "/api/program",
                           "headers": [], "query_string": b""})
        request._body = json.dumps({"action": "run", "program_id": "mcp-program",
                                    "thread_id": "program", "message": "echo"}).encode()
        response = await handle_program_post(request, ctx=ctx)
        data = json.loads(response.body)
        assert data["ok"] and data["data"]["tools_used"] == ["echo"]
        assert len(call_loops) == 3 and all(loop is owner for loop in call_loops)
    try:
        asyncio.run_coroutine_threadsafe(setup(), owner).result(20)
        asyncio.run(scenario())
    finally:
        asyncio.run_coroutine_threadsafe(agent.close(), owner).result(15)
        owner.call_soon_threadsafe(owner.stop)
        thread.join(2)
        owner.close()
