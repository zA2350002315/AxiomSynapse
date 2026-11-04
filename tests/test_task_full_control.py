import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from app.durable_execution.runtime import ResourcePool, read_tool_allowed
from app.durable_execution.semantic import plan_with_model, resolve_intents, resolution_key
from app.durable_execution.steering import PlanRequest, IntentRequest, build_plan
from app.durable_execution.assessment import Dimension, parse_estimate
from app.durable_execution.workspace import TaskPlan, WorkspaceConflict
from tests.test_task_steering import fixture


def test_shared_resource_caps_are_atomic_and_checkpoint_tokens_not_double_counted():
    pool=ResourcePool({'revision':1,'runs':{},'plan':{'policy':{'max_tool_requests':7}}})
    meters=[pool.meter('a'),pool.meter('b')]
    with ThreadPoolExecutor(max_workers=8) as executor:
        results=list(executor.map(lambda index:meters[index%2].claim('tools'),range(100)))
    assert results.count(None)==7 and pool.total('tools')==7
    meter=meters[0]
    meter.bind_checkpoint(SimpleNamespace(total_tokens=300),{'nodes':4,'tools':3,'tokens':300})
    meter.observe(SimpleNamespace(total_tokens=330));meter.observe(SimpleNamespace(total_tokens=330))
    assert meter.resources()['tokens']==330


def test_readonly_capability_does_not_allow_commands_or_untrusted_name_spoofing():
    from synapse_agent import ToolRegistry
    registry=ToolRegistry()
    registry.register(lambda:None,name='read_file',description='read')
    registry.register(lambda:None,name='run_command',description='command')
    assert read_tool_allowed('read_file',registry)
    assert not read_tool_allowed('run_command',registry)
    registry.get('read_file').source='mcp'
    assert not read_tool_allowed('read_file',registry)
    registry.get('read_file').read_only=True
    assert read_tool_allowed('read_file',registry)


@pytest.mark.parametrize('failed',[False,True])
def test_candidate_routes_really_overlap_and_preserve_success_on_peer_failure(tmp_path,failed):
    plan=build_plan(PlanRequest(goal='compare',route_a='A',route_b='B'))
    manager,task,workspace,_=fixture(tmp_path,plan)
    async def scenario():
        arrived=set();gate=asyncio.Event()
        async def execute(step,*args):
            if step.id in plan.comparison.route_ids:
                arrived.add(step.id)
                if len(arrived)==2:gate.set()
                await asyncio.wait_for(gate.wait(),2)
                if failed and step.id=='route-b':raise ValueError('candidate failed')
            return {'reply':'proposal '+step.id}
        result=await workspace.run(task,execute)
        assert arrived==set(plan.comparison.route_ids)
        runs=workspace.get(task.task_id)[1]['runs']
        assert runs['route-a']['status']=='completed'
        assert runs['route-b']['status']==('failed' if failed else 'completed')
        assert bool(result.get('error'))==failed
    asyncio.run(scenario())


def test_budget_update_keeps_revision_checkpoints_and_pending_intents_consistent(tmp_path):
    manager,task,workspace,steering=fixture(tmp_path)
    manager._update_task(task.task_id,status='paused')
    checkpoint=manager.save_checkpoint(task.task_id,'child-a',2,'tools',{'x':1})
    steering.request(task.task_id,IntentRequest(revision=1,note='预算控制在二十分钟内'),'alice')
    ids=[item['id'] for item in workspace.get(task.task_id)[1]['intents']]
    with pytest.raises(WorkspaceConflict):workspace.update_budget(task.task_id,1,{'boundary_budget_s':1200},'alice')
    workspace.update_budget(task.task_id,1,{'boundary_budget_s':1200},'alice',ids)
    state=workspace.get(task.task_id)[1]
    assert state['revision']==1 and state['intents'][0]['status']=='applied'
    assert manager.get_latest_checkpoint(task.task_id).checkpoint_id==checkpoint.checkpoint_id
    assert state['budget_history'][0]['after']['boundary_budget_s']==1200


def test_branch_checkpoint_lookup_does_not_restore_other_candidate(tmp_path):
    manager,task,workspace,steering=fixture(tmp_path)
    steering.request(task.task_id,IntentRequest(revision=1,note='keep this note'),'alice')
    for branch in ('a','b'):
        manager.save_checkpoint(task.task_id,branch,3,'llm',{},metadata={'workspace_step':branch,'workspace_revision':1,'resources':{'nodes':3},'runtime_elapsed_seconds':2})
    assert manager.get_latest_checkpoint(task.task_id,'a').thread_id=='a'
    assert manager.get_latest_checkpoint(task.task_id,'b').thread_id=='b'
    assert manager.get_latest_checkpoint(task.task_id,'missing') is None
    assert workspace.get(task.task_id)[1]['intents'][0]['note']=='keep this note'


def fake_agent(content):
    class Router:
        calls=0
        async def chat(self,*args,**kwargs):
            self.calls+=1
            return SimpleNamespace(content=content,usage={'total_tokens':12,'secret':'hidden'})
    return SimpleNamespace(router=Router(),model='offline-test')


def test_semantic_planning_fallback_and_explicit_depth(tmp_path,monkeypatch):
    from app import bootstrap
    monkeypatch.setattr(bootstrap,'_LOOP',None)
    decision={'depth':'thorough','reason':'task-specific','stages':[{'goal':'inspect cache','mode':'inspect','after':[]},{'goal':'fix cache','after':[1]}]}
    agent=fake_agent(json.dumps(decision))
    plan=asyncio.run(plan_with_model(PlanRequest(goal='fix cache',depth='balanced'),agent))
    assert plan.policy.selected=='balanced' and plan.steps[0].mode=='inspect'
    assert plan.steps[1].depends_on==['step-1'] and plan.policy.planning_usage=={'total_tokens':12}
    fallback=asyncio.run(plan_with_model(PlanRequest(goal='fix cache'),fake_agent('invalid')))
    assert fallback.policy.interpretation_source=='rules'


def test_planning_question_is_distinct_from_invalid_plan(monkeypatch):
    from app import bootstrap
    from app.durable_execution.semantic import PlanClarification
    monkeypatch.setattr(bootstrap,'_LOOP',None)
    decision={'depth':'direct','reason':'clarify','stages':[{'goal':'research'}],'question':'Which scope?'}
    with pytest.raises(PlanClarification, match='Which scope'):
        asyncio.run(plan_with_model(PlanRequest(goal='research'),fake_agent(json.dumps(decision))))


def test_planning_api_returns_question_as_dialogue(monkeypatch):
    from app import api_durable, bootstrap
    monkeypatch.setattr(bootstrap,'_LOOP',None)
    async def body(_request): return {'goal':'research'}
    monkeypatch.setattr(api_durable,'_body_json',body)
    decision={'depth':'direct','reason':'clarify','stages':[{'goal':'research'}],'question':'Which scope?'}
    response=asyncio.run(api_durable.durable_preview_plan(None,SimpleNamespace(agent=fake_agent(json.dumps(decision)))))
    assert json.loads(response.body)['data']=={'question':'Which scope?'}


def test_intent_clarification_manual_override_and_cache(tmp_path,monkeypatch):
    from app import bootstrap
    monkeypatch.setattr(bootstrap,'_LOOP',None)
    manager,task,workspace,steering=fixture(tmp_path)
    manager._update_task(task.task_id,status='paused')
    steering.request(task.task_id,IntentRequest(revision=1,note='change the approach'),'alice')
    agent=fake_agent(json.dumps({'kind':'guidance','confidence':0.3,'question':'Which constraints?'}))
    state=workspace.get(task.task_id)[1]
    decision,source=asyncio.run(resolve_intents(state,agent))
    assert steering.preview(task.task_id,decision,source)['requires_clarification']
    steering.save_resolution(task.task_id,resolution_key(state),decision,source)
    state=workspace.get(task.task_id)[1]
    _,cached=asyncio.run(resolve_intents(state,agent))
    assert cached['cached'] and agent.router.calls==1
    corrected,source=asyncio.run(resolve_intents(state,agent,{'kind':'plan_only'}))
    draft=steering.preview(task.task_id,corrected,source)
    assert all(step['mode']=='ask' for step in draft['plan']['steps'])
    assert source['source']=='manual'


@pytest.mark.parametrize('score',[6,True,'4',float('nan')])
def test_estimates_reject_invalid_scores(score):
    raw=json.dumps({'summary':'proposal','scores':{'cost':score},'reasoning':{}})
    assert parse_estimate(raw,[Dimension(id='cost',label='cost')],{})['status']=='unstructured'


def test_references_only_confirm_recorded_reads_and_unknown_scores_remain_null():
    raw=json.dumps({'summary':'proposal','scores':{'cost':4},'reasoning':{},'references':['real.py','invented.py']})
    result=parse_estimate(raw,[Dimension(id='cost',label='cost'),Dimension(id='risk',label='risk')],{'real.py':{'step_id':'context','sha256':'abc'}})
    assert result['scores']=={'cost':4,'risk':None}
    assert result['references']==[{'path':'real.py','step_id':'context','sha256':'abc'}]
    assert result['unverified_references']==['invented.py']


def test_source_changes_block_adoption_and_refresh_invalidates_both_routes(tmp_path,monkeypatch):
    from app import api_durable,durable_execution,bootstrap
    from app.program.lifecycle import file_digest
    from tests.test_task_workspace_integration import request
    plan=build_plan(PlanRequest(goal='compare',route_a='A',route_b='B'))
    manager,task,workspace,_=fixture(tmp_path,plan)
    path=tmp_path/'input.py';path.write_text('before',encoding='utf-8')
    for step in plan.steps:
        workspace.update_run(task.task_id,1,step.id,{'status':'completed','revision':1,'reply':'proposal','inputs':{'input.py':file_digest(path)} if step.id==plan.steps[0].id else {}})
    manager._update_task(task.task_id,status='completed')
    path.write_text('after',encoding='utf-8')
    monkeypatch.setattr(durable_execution,'get_task_manager',lambda:manager)
    monkeypatch.setattr(bootstrap,'_LOOP',None)
    ctx=SimpleNamespace(user_role='admin',user_id='alice')
    async def scenario():
        response=await api_durable.durable_task_route(request({'route_id':'route-a'}),task.task_id+'/preview-route',ctx)
        assert response.status_code==409
        response=await api_durable.durable_task_route(request({}),task.task_id+'/preview-refresh-routes',ctx)
        assert response.status_code==200,response.body
        draft=json.loads(response.body)['data']
        assert set(draft['invalidated'])=={step.id for step in plan.steps}
        assert TaskPlan.model_validate(draft['plan']).comparison.selected is None
    asyncio.run(scenario())


def test_budget_pause_resumes_actual_graph_without_repeating_file_write(tmp_path,monkeypatch):
    from app import bootstrap,durable_execution,integration
    from app.durable_execution.task_manager import TaskManager
    from app.durable_execution.executor import TaskExecutor
    from app.durable_execution.workspace import TaskWorkspace
    from tests.test_program_lifecycle import build_task_engine,finish
    engine,adapter,writes,source,output=build_task_engine(tmp_path,monkeypatch)
    engine.enable_program_routing=False
    engine.enable_auto_compile=False
    manager=TaskManager(str(tmp_path/'tasks.db'));executor=TaskExecutor(manager)
    monkeypatch.setattr(bootstrap,'_LOOP',None)
    monkeypatch.setattr(durable_execution,'get_task_manager',lambda:manager)
    monkeypatch.setattr(durable_execution,'get_task_executor',lambda **kw:executor)
    monkeypatch.setattr(integration,'_integration_state',dict(integration._integration_state))
    integration.init_durable_execution(lambda:engine)
    # One read and one write execute; the next model node must wait for more tokens.
    original=adapter.chat
    async def metered(*args,**kwargs):
        result=await original(*args,**kwargs)
        result.usage={'total_tokens':60,'prompt_tokens':40,'completion_tokens':20}
        return result
    adapter.chat=metered
    async def drain():
        await asyncio.gather(*list(executor._running_tasks.values()))
        await asyncio.sleep(0)
    async def scenario():
        plan=build_plan(PlanRequest(goal='write report',depth='direct',smart=False,budget={'max_graph_nodes':4}))
        task=await executor.submit_task('report',{'workspace_plan':plan.model_dump()})
        await drain()
        current=manager.get_task(task.task_id)
        assert current.status.value=='paused' and current.pause_reason=='resource_limit'
        checkpoint=manager.get_latest_checkpoint(task.task_id)
        assert checkpoint.metadata['phase']=='boundary_pause'
        written_before=len(writes)
        assert written_before==1
        TaskWorkspace(manager).update_budget(task.task_id,1,{'max_graph_nodes':100},'alice')
        await executor.resume_task(task.task_id);await drain()
        current=manager.get_task(task.task_id)
        assert current.status.value=='completed',current.error
        assert len(writes)==written_before and output.exists()
        assert current.metadata['workspace']['revision']==1
        await finish(engine)
    asyncio.run(scenario())


def test_readonly_guard_blocks_tool_before_dependencies_are_loaded():
    from app.graph_runtime.nodes.tools import _exec_one
    from app.durable_execution.runtime import task_runtime
    from synapse_agent import SynapseState,ToolRegistry
    registry=ToolRegistry();registry.register(lambda:pytest.fail('command ran'),name='run_command')
    meter=ResourcePool({'revision':1,'runs':{},'plan':{}}).meter('inspect');meter.read_only=True
    async def scenario():
        token=task_runtime.set(meter)
        try:
            state=await _exec_one(SynapseState(thread_id='inspect'),{'id':'call','action':'run_command'},SimpleNamespace(registry=registry),{})
            assert state.messages[-1]['role']=='tool' and meter.resources()['tools']==0
        finally:task_runtime.reset(token)
    asyncio.run(scenario())


def test_new_comparison_weights_invalidate_both_estimates_and_summary(tmp_path):
    plan=build_plan(PlanRequest(goal='compare',route_a='A',route_b='B'))
    manager,task,workspace,_=fixture(tmp_path,plan)
    for step in plan.steps:
        workspace.update_run(task.task_id,1,step.id,{'status':'completed','revision':1,'reply':'proposal'})
    manager._update_task(task.task_id,status='completed')
    plan.comparison.dimensions[0].weight=3
    impact=workspace.preview(task.task_id,plan)
    assert set(impact['invalidated'])==set(plan.comparison.route_ids+[plan.comparison.summary_id])
    assert impact['reused']==['context']
