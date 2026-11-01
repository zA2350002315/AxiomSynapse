import asyncio
import threading
from types import SimpleNamespace

from app.graph_runtime.workflow_nodes import knowledge_node
from synapse_agent import SynapseState


def test_knowledge_search_keeps_event_loop_available(monkeypatch):
    import app.integration as integration
    release = threading.Event()
    entered = threading.Event()
    loop_thread = threading.get_ident()
    search_threads = []

    def search(query, top_k):
        search_threads.append(threading.get_ident())
        entered.set()
        assert release.wait(1), "search blocked the event loop"
        assert (query, top_k) == ("question", 2)
        return SimpleNamespace(contexts=["evidence"])

    monkeypatch.setattr(integration, "get_integration_state",
                        lambda: {"rag_pipeline": SimpleNamespace(search=search)})

    async def scenario():
        state = SynapseState(thread_id="knowledge", scratchpad={
            "_node_cfg": {"id": "kb", "query": "question", "top_k": 2}})
        async def heartbeat():
            while not entered.is_set():
                await asyncio.sleep(0)
            release.set()
        await asyncio.gather(knowledge_node(state, None), heartbeat())
        assert search_threads and search_threads[0] != loop_thread
        assert state.scratchpad["_node_detail"]["hits"] == 1
    asyncio.run(scenario())
