import asyncio
from app.agent_engine import ToolAgent
from app.memory_store import MemoryStore
from synapse_agent import BaseLLMAdapter
from synapse_agent.core import NonRetryableError
from synapse_agent.core import LLMError


def test_permanent_provider_failure_is_not_retried_by_graph_node(tmp_path):
    class Failure(BaseLLMAdapter):
        model = "failure"
        calls = 0
        async def chat(self, messages, **kwargs):
            self.calls += 1
            raise NonRetryableError("LLM HTTP 401: invalid api key")
    adapter = Failure()
    agent = ToolAgent(api_key="x",echo=False,memory=MemoryStore(str(tmp_path/'memory.db')),llm_adapter=adapter,active_groups=[],enable_planning=False)
    agent._build_graph()
    result = asyncio.run(agent.run("permanent-error","你好"))
    assert adapter.calls == 1
    assert "API Key" in result.get("reply", "")


def test_exhausted_connection_retries_do_not_restart_at_node_layer(tmp_path, monkeypatch):
    async def no_sleep(_):
        pass
    monkeypatch.setattr("synapse_agent.llm.asyncio.sleep", no_sleep)
    class Failure(BaseLLMAdapter):
        model = "failure"
        calls = 0
        async def chat(self, messages, **kwargs):
            self.calls += 1
            raise LLMError("LLM HTTP 500: Connection error")
    adapter = Failure()
    agent = ToolAgent(api_key="x", echo=False, memory=MemoryStore(str(tmp_path/'memory.db')), llm_adapter=adapter, active_groups=[], enable_planning=False)
    agent._build_graph()
    result = asyncio.run(agent.run("connection-error", "你好"))
    assert adapter.calls == 5
    assert "代理" in result.get("reply", "")
