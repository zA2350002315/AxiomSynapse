import asyncio

import pytest

from app.collaboration_v2.session import CollaborationSession


def test_session_completes_when_last_speech_is_published_and_queue_is_empty(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)

    async def scenario():
        session = CollaborationSession(roles=["leader"])
        agent = next(iter(session.agents.values()))
        async def speech(): return "任务处理完毕，请检查结果。"
        monkeypatch.setattr(agent, "generate_speech", speech)
        monkeypatch.setattr(agent, "cleanup_engine_thread", lambda: None)
        await session.start("task")
        try:
            await asyncio.wait_for(asyncio.shield(session._speech_task), 2)
            assert session.status.value == "completed"
            assert session.completed_at is not None
        finally:
            if session.status.value != "completed": await session.stop()
    asyncio.run(scenario())


def test_completion_waits_for_inflight_user_message(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)

    async def scenario():
        session = CollaborationSession(roles=["leader"])
        agent = next(iter(session.agents.values()))
        published = asyncio.Event()
        async def speech(): return "结果"
        async def on_message(message):
            if message.sender_type == "agent": published.set()
        monkeypatch.setattr(agent, "generate_speech", speech)
        monkeypatch.setattr(agent, "cleanup_engine_thread", lambda: None)
        session.message_bus.subscribe(on_message)
        session._inflight_user_messages = 1
        await session.start("task")
        try:
            await asyncio.wait_for(published.wait(), 2)
            await asyncio.sleep(0.15)
            assert session.status.value == "running"
            session._inflight_user_messages = 0
            await asyncio.wait_for(asyncio.shield(session._speech_task), 2)
            assert session.status.value == "completed"
        finally:
            if session.status.value != "completed": await session.stop()
    asyncio.run(scenario())


def test_fast_member_can_handoff_while_other_member_is_running(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)

    async def scenario():
        session = CollaborationSession(roles=["leader", "researcher", "writer"])
        leader, researcher, writer = session.agents.values()
        slow_started, writer_started, slow_cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def fast():
            await slow_started.wait()
            return "ready for writer"

        async def slow():
            slow_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                slow_cancelled.set()

        async def write():
            writer_started.set()
            return ""

        async def on_message(message):
            if message.content == "ready for writer":
                await session.speech_scheduler.request_speech(writer.agent_id, 10)

        for agent, speech in ((leader, fast), (researcher, slow), (writer, write)):
            monkeypatch.setattr(agent, "generate_speech", speech)
            monkeypatch.setattr(agent, "cleanup_engine_thread", lambda: None)
        session.message_bus.subscribe(on_message)
        await session.speech_scheduler.request_speech(leader.agent_id, 10)
        await session.speech_scheduler.request_speech(researcher.agent_id, 10)
        session._speech_task = asyncio.create_task(session._speech_loop())
        try:
            await asyncio.wait_for(writer_started.wait(), 1)
            assert not slow_cancelled.is_set()
        finally:
            await session.stop()
        assert slow_cancelled.is_set()

    asyncio.run(scenario())


@pytest.mark.parametrize("roles", [["leader", "researcher", "writer"], ["researcher"]])
def test_start_explicitly_dispatches_coordinator_or_solo_role(roles, tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=roles)
        async def idle():
            await asyncio.Event().wait()
        monkeypatch.setattr(session, "_speech_loop", idle)
        monkeypatch.setattr(session, "_silence_watchdog", idle)
        for agent in session.agents.values():
            monkeypatch.setattr(agent, "cleanup_engine_thread", lambda: None)
        await session.start("请执行调研任务并写报告")
        requested = {request.agent_id for request in session.speech_scheduler.get_waiting_queue()}
        expected = {agent.agent_id for agent in session.agents.values()
                    if agent.role.role_id == ("leader" if "leader" in roles else "researcher")}
        assert requested == expected
        await session.stop()
    asyncio.run(scenario())


def test_requeued_member_runs_once_at_a_time(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        agent = next(iter(session.agents.values()))
        first_started, release, second_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
        active = maximum = calls = 0
        async def speech():
            nonlocal active, maximum, calls
            calls += 1
            active += 1
            maximum = max(maximum, active)
            try:
                if calls == 1:
                    first_started.set()
                    await release.wait()
                    return "first"
                second_started.set()
                return ""
            finally:
                active -= 1
        monkeypatch.setattr(agent, "generate_speech", speech)
        monkeypatch.setattr(agent, "cleanup_engine_thread", lambda: None)
        await session.start("task")
        try:
            await asyncio.wait_for(first_started.wait(), 1)
            await session._on_agent_request_speech(agent.agent_id, 10)
            release.set()
            await asyncio.wait_for(second_started.wait(), 1)
            assert calls == 2 and maximum == 1
        finally:
            await session.stop()
    asyncio.run(scenario())


def test_round_limit_does_not_launch_the_rest_of_a_ready_queue(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    from app.collaboration_v2.types import SessionConfig
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["researcher", "writer"],
                                       config=SessionConfig(max_speech_rounds=1))
        calls = []
        for agent in session.agents.values():
            async def speech(agent=agent):
                calls.append(agent.agent_id)
                return ""
            monkeypatch.setattr(agent, "generate_speech", speech)
            monkeypatch.setattr(agent, "cleanup_engine_thread", lambda: None)
            await session.speech_scheduler.request_speech(agent.agent_id, 10)
        session._speech_task = asyncio.create_task(session._speech_loop())
        await asyncio.wait_for(session._speech_task, 2)
        assert len(calls) == 1 and session.status.value == "completed"
    asyncio.run(scenario())
