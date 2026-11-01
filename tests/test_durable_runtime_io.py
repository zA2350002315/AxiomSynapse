import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from app.durable_execution.executor import TaskExecutor
from app.durable_execution.models import TaskStatus
from app.durable_execution.task_manager import TaskManager
from app.durable_execution.workspace import TaskWorkspace


def test_simultaneous_claims_have_one_winner_and_keep_first_start_time(tmp_path):
    manager=TaskManager(str(tmp_path/'tasks.db'))
    task=manager.create_task('claim',{})
    barrier=threading.Barrier(12)
    def claim(_):
        barrier.wait()
        return manager.start_task(task.task_id)
    with ThreadPoolExecutor(max_workers=12) as workers:
        results=list(workers.map(claim,range(12)))
    winners=[result for result in results if result is not None]
    assert len(winners)==1
    started=winners[0].started_at
    manager.pause_task(task.task_id,'pause')
    resumed=manager.start_task(task.task_id)
    assert resumed.started_at==started and resumed.pause_reason is None


def test_cancelled_state_cannot_be_replaced_by_late_completion_failure_or_pause(tmp_path):
    manager=TaskManager(str(tmp_path/'tasks.db'))
    task=manager.create_task('cancel',{})
    manager.start_task(task.task_id)
    cancelled=manager.cancel_task(task.task_id)
    for operation in (lambda:manager.complete_task(task.task_id,{'reply':'late'}),
                      lambda:manager.fail_task(task.task_id,'late error'),
                      lambda:manager.pause_task(task.task_id,'late pause'),
                      lambda:manager.start_task(task.task_id)):
        assert operation() is None
    final=manager.get_task(task.task_id)
    assert final.status==TaskStatus.CANCELLED and final.completed_at==cancelled.completed_at
    assert final.output is None and final.error is None


def test_cancel_and_completion_race_commit_only_one_terminal_result(tmp_path):
    manager=TaskManager(str(tmp_path/'tasks.db'))
    with ThreadPoolExecutor(max_workers=2) as workers:
        for _ in range(15):
            task=manager.create_task('race',{})
            manager.start_task(task.task_id)
            gate=threading.Barrier(2)
            def finish(cancel):
                gate.wait()
                return manager.cancel_task(task.task_id) if cancel else manager.complete_task(task.task_id,{'reply':'done'})
            results=list(workers.map(finish,[False,True]))
            assert sum(result is not None for result in results)==1
            final=manager.get_task(task.task_id)
            assert final.status in (TaskStatus.COMPLETED,TaskStatus.CANCELLED)
            assert bool(final.output)==(final.status==TaskStatus.COMPLETED)


def test_executor_does_not_cancel_coroutine_when_completion_wins_database_race(tmp_path,monkeypatch):
    manager=TaskManager(str(tmp_path/'tasks.db'))
    executor=TaskExecutor(manager)
    task=manager.create_task('late cancel',{})
    manager.start_task(task.task_id)
    calls=[]
    executor._running_tasks[task.task_id]=SimpleNamespace(cancel=lambda:calls.append('cancelled'))
    original=manager.cancel_task
    def completed_first(task_id):
        manager.complete_task(task_id,{'reply':'already delivered'})
        return original(task_id)
    monkeypatch.setattr(manager,'cancel_task',completed_first)
    assert not executor.cancel_task(task.task_id)
    assert calls==[] and not executor._cancelled_tasks
    assert manager.get_task(task.task_id).status==TaskStatus.COMPLETED


def test_slow_database_claim_does_not_block_graph_loop(tmp_path,monkeypatch):
    manager=TaskManager(str(tmp_path/'tasks.db'))
    executor=TaskExecutor(manager)
    task=manager.create_task('slow claim',{})
    entered,release=threading.Event(),threading.Event()
    original=manager.start_task
    threads=[]
    def slow_claim(task_id):
        threads.append(threading.get_ident());entered.set()
        assert release.wait(2)
        return original(task_id)
    monkeypatch.setattr(manager,'start_task',slow_claim)
    async def scenario():
        handler_called=asyncio.Event()
        async def handler(*args):
            handler_called.set()
            return {'reply':'done'}
        executor.set_exec_handler(handler)
        executor._schedule(task.task_id)
        try:
            assert await asyncio.to_thread(entered.wait,1)
            await asyncio.sleep(0)
            assert threads[0]!=threading.get_ident()
            assert not handler_called.is_set()
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(*list(executor._running_tasks.values())),2)
        assert manager.get_task(task.task_id).status==TaskStatus.COMPLETED
    asyncio.run(scenario())


def test_two_executors_cannot_run_the_same_pending_task(tmp_path):
    manager=TaskManager(str(tmp_path/'tasks.db'))
    first,second=TaskExecutor(manager),TaskExecutor(manager)
    task=manager.create_task('shared',{})
    calls=[]
    async def scenario():
        async def handler(*args):
            calls.append('executed')
            await asyncio.sleep(.01)
            return {'reply':'done'}
        for executor in (first,second):
            executor.set_exec_handler(handler);executor._schedule(task.task_id)
        await asyncio.gather(*list(first._running_tasks.values()),*list(second._running_tasks.values()))
    asyncio.run(scenario())
    assert calls==['executed'] and manager.get_task(task.task_id).status==TaskStatus.COMPLETED


def test_artifact_scan_hashes_shared_paths_once_but_does_not_cache_across_scans(tmp_path,monkeypatch):
    from app.program import lifecycle
    path=tmp_path/'source.txt';path.write_text('before',encoding='utf-8')
    expected=lifecycle.file_digest(path)
    actual_digest=lifecycle.file_digest
    calls=[]
    def counted(target):
        calls.append(target)
        return actual_digest(target)
    monkeypatch.setattr(lifecycle,'file_digest',counted)
    workspace={'workdir':str(tmp_path),'runs':{
        'a':{'status':'completed','inputs':{'source.txt':expected}},
        'b':{'status':'completed','inputs':{'./source.txt':expected}},
        'c':{'status':'completed','inputs':{'source.txt':'outdated digest'}}}}
    service=TaskWorkspace(None)
    assert service.artifact_changes(workspace)=={'c'}
    assert len(calls)==1
    path.write_text('after',encoding='utf-8')
    assert service.artifact_changes(workspace)=={'a','b','c'}
    assert len(calls)==2


def test_branch_checkpoint_lookup_uses_index_without_sorting_other_branches(tmp_path):
    manager=TaskManager(str(tmp_path/'tasks.db'))
    task=manager.create_task('branches',{})
    for step in range(12):
        for branch in ('a','b','c'):
            manager.save_checkpoint(task.task_id,branch,step,'llm',{'message':branch,'step':step})
    assert manager.get_latest_checkpoint(task.task_id,'b').state=={'message':'b','step':11}
    with manager._get_conn() as conn:
        query=conn.execute('EXPLAIN QUERY PLAN SELECT * FROM checkpoints WHERE task_id=? AND thread_id=? ORDER BY rowid DESC LIMIT 1',(task.task_id,'b')).fetchall()
    detail=' '.join(row['detail'] for row in query)
    assert 'idx_checkpoints_branch' in detail and 'TEMP B-TREE' not in detail


def test_slow_task_list_query_does_not_block_http_loop(tmp_path,monkeypatch):
    from app import api_durable,durable_execution
    from tests.test_task_workspace_integration import request
    manager=TaskManager(str(tmp_path/'tasks.db'))
    manager.create_task('owned',{},metadata={'owner_id':'alice'})
    monkeypatch.setattr(durable_execution,'get_task_manager',lambda:manager)
    entered,release=threading.Event(),threading.Event()
    original=manager.list_tasks
    threads=[]
    def slow_list(**kwargs):
        threads.append(threading.get_ident());entered.set()
        assert release.wait(2)
        return original(**kwargs)
    monkeypatch.setattr(manager,'list_tasks',slow_list)
    async def scenario():
        pending=asyncio.create_task(api_durable.durable_list_tasks(request({},'GET'),SimpleNamespace(user_role='restricted',user_id='alice')))
        try:
            assert await asyncio.to_thread(entered.wait,1)
            assert not pending.done() and threads[0]!=threading.get_ident()
        finally:release.set()
        response=await pending
        assert response.status_code==200
        assert json.loads(response.body)['data']['total']==1
    asyncio.run(scenario())
