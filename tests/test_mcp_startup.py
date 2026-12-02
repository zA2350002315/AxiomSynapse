import asyncio

from app.agent_engine import ToolAgent
from app.agent_engine import run_mixin
from synapse_agent import BaseLLMAdapter, LLMResult


class ScriptedLLM(BaseLLMAdapter):
    model = "scripted"

    async def chat(self, messages, **kwargs):
        return LLMResult(content="ok", model=self.model)


def test_start_initializes_adapters_concurrently_with_a_bound_and_stable_order(monkeypatch):
    active = 0
    peak = 0
    registered = []

    class SlowAdapter:
        def __init__(self, name, fails=False):
            self.name = name
            self.fails = fails

        async def initialize(self):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.02)
                if self.fails:
                    raise RuntimeError("offline")
                return self
            finally:
                active -= 1

        def register_to_synapse(self, registry):
            registered.append(self.name)
            return [self.name]

        async def close(self):
            return None

    adapters = [SlowAdapter(f"server-{index}", fails=index == 2) for index in range(7)]
    monkeypatch.setattr(run_mixin, "build_adapters", lambda env, which: adapters)
    monkeypatch.setattr(run_mixin, "build_graph", lambda agent: None)
    agent = ToolAgent(llm_adapter=ScriptedLLM(), api_key="x", echo=False,
                      enable_planning=False)

    async def scenario():
        try:
            await agent.start()
            assert 1 < peak <= 4
            assert registered == ["server-0", "server-1", "server-3", "server-4", "server-5", "server-6"]
            assert [adapter.name for adapter in agent._adapters] == registered
            assert set(agent._adapter_start_failed) == {"server-2"}
        finally:
            await agent.close()

    asyncio.run(scenario())
