import json
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from tests.unit.test_research_model_broker import rig
from webapp.research_model_broker import _build_test_model_broker


def test_recovered_completed_answer_is_reverified_against_sources(tmp_path, monkeypatch):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    from webapp.research_models import ResearchStepRun
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=True)
    run = r.store.get_research_run(r.identity.session_id, r.identity.research_run_id).transition('running')
    for name in ('web', 'verify'):
        run = run.with_step_run(ResearchStepRun(name, status='completed'))
    r.store.save_research_run(r.identity.session_id, run)
    bad = {'id':'c1','text':'合成主张','kind':'verified_fact','fact_ids':[], 'artifact_ids':[], 'assumptions':[], 'status':'supported'}
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, lambda _: json.dumps({'answer':'合成答案','analysis':{'schema_version':1,'claims':[bad], 'open_gaps':[], 'summary':''}}))
    mb.synthesize(r.identity, step_id='answer', source_call_ids=[r.source.call_id])
    run = run.with_step_run(ResearchStepRun('answer', status='completed')).transition('partial')
    r.store.save_research_run(r.identity.session_id, run)
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    with pytest.raises(ValueError, match='research_graph_unavailable'):
        graph.invoke(initial_research_cursor(r.identity), {'configurable':{'thread_id':'research-graph'}})
    r.connection.close()


def test_graph_model_budget_stops_fifth_answer(tmp_path, monkeypatch):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    from webapp.research_models import ResearchPlan, ResearchRun, ResearchStep
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    current = r.store.get_research_run(r.identity.session_id, r.identity.research_run_id)
    steps = (ResearchStep('web','tool','搜索',tools=('web_search',)), ResearchStep('verify','verify','核验',depends_on=('web',)))
    steps += tuple(ResearchStep(f'answer{i}','answer','综合',depends_on=('verify',)) for i in range(5))
    r.store.save_research_run(r.identity.session_id, ResearchRun.new(ResearchPlan(current.plan.objective, current.plan.scope, steps, ('核对',)), run_id=r.identity.research_run_id))
    sends=[]
    def model(_):
        sends.append(1)
        return json.dumps({'answer':'合成答案','analysis':{'schema_version':1,'claims':[],'open_gaps':['限制'],'summary':''}})
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, model)
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    result = graph.invoke(initial_research_cursor(r.identity), {'configurable':{'thread_id':'research-graph'}})
    run = r.store.get_research_run(r.identity.session_id, r.identity.research_run_id)
    assert result['phase'] == 'terminal' and run.status == 'partial'
    assert run.step_runs[-1].error == 'model_budget_exhausted'
    assert len(sends) == 4
    assert r.connection.execute('SELECT COUNT(*) FROM research_model_reservations').fetchone() == (4,)
    r.connection.close()


def test_overlong_plan_never_starts_graph_call(tmp_path, monkeypatch):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    from webapp.research_models import ResearchStep
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    steps = [ResearchStep(f's{i}', 'tool', '搜索', tools=('web_search',)).to_dict() for i in range(9)]
    r.store._data['research_runs'][r.identity.research_run_id]['run']['plan']['steps'] = steps
    r.store._save()
    sends=[]
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, lambda _: sends.append(1))
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    with pytest.raises(ValueError): graph.invoke(initial_research_cursor(r.identity), {'configurable':{'thread_id':'research-graph'}})
    assert sends == [] and r.connection.execute('SELECT COUNT(*) FROM agent_source_call_ledger').fetchone() == (0,)
    r.connection.close()


def test_expired_deadline_never_starts_graph_call(tmp_path, monkeypatch):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    r.store._data['graph_run_contexts'][r.identity.graph_run_id]['context']['deadline_at'] = 1
    r.store._save()
    sends=[]
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, lambda _: sends.append(1))
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    with pytest.raises(ValueError): graph.invoke(initial_research_cursor(r.identity), {'configurable':{'thread_id':'research-graph'}})
    assert sends == [] and r.connection.execute('SELECT COUNT(*) FROM agent_source_call_ledger').fetchone() == (0,)
    r.connection.close()


def test_cross_owner_or_cancelled_run_never_sends(tmp_path, monkeypatch):
    import threading
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    from webapp.research_source_authority import ResearchSourceIdentity
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    sends = []
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, lambda _: sends.append(1))
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    wrong = ResearchSourceIdentity('another', 'research', 'graph')
    with pytest.raises(ValueError): graph.invoke(initial_research_cursor(wrong), {'configurable':{'thread_id':'research-graph'}})
    r.broker.request_cancellation(r.identity, threading.Event())
    with pytest.raises(ValueError): graph.invoke(initial_research_cursor(r.identity), {'configurable':{'thread_id':'research-graph'}})
    assert sends == [] and r.connection.execute('SELECT COUNT(*) FROM agent_source_call_ledger').fetchone() == (0,)
    r.connection.close()


def test_unsupported_step_terminates_partial_without_calling_source(tmp_path, monkeypatch):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    from webapp.research_models import ResearchPlan, ResearchRun, ResearchStep
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    current = r.store.get_research_run(r.identity.session_id, r.identity.research_run_id)
    unsupported = ResearchPlan(current.plan.objective, current.plan.scope, (ResearchStep('get','retrieve','PDF'),), ('核对',))
    r.store.save_research_run(r.identity.session_id, ResearchRun.new(unsupported, run_id=r.identity.research_run_id))
    sends=[]
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, lambda _: sends.append(1))
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    result = graph.invoke(initial_research_cursor(r.identity), {'configurable':{'thread_id':'research-graph'}})
    run = r.store.get_research_run(r.identity.session_id, r.identity.research_run_id)
    assert result['phase'] == 'terminal' and run.status == 'partial'
    assert run.step_runs[0].status == 'failed' and run.step_runs[0].error == 'unsupported_research_step'
    assert sends == [] and r.connection.execute('SELECT COUNT(*) FROM agent_source_call_ledger').fetchone() == (0,)
    r.connection.close()


def test_empty_source_does_not_complete_verify_or_send_model(tmp_path, monkeypatch):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    monkeypatch.setattr('webapp.research_source_adapters._tavily_rows', lambda q,n,d,send_boundary: [])
    sends = []
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, lambda _: sends.append(1))
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    with pytest.raises(ValueError): graph.invoke(initial_research_cursor(r.identity), {'configurable':{'thread_id':'research-graph'}})
    saved = r.store.get_research_run(r.identity.session_id, r.identity.research_run_id)
    assert not any(s.step_id == 'verify' and s.status == 'completed' for s in saved.step_runs)
    assert sends == []
    r.connection.close()


def test_failed_dependency_does_not_automatically_retry(tmp_path, monkeypatch):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    from webapp.research_models import ResearchStepRun
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    run = r.store.get_research_run(r.identity.session_id, r.identity.research_run_id).transition('running')
    r.store.save_research_run(r.identity.session_id, run.with_step_run(ResearchStepRun('web', status='failed')))
    sends = []
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, lambda _: sends.append(1))
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    with pytest.raises(ValueError, match='research_graph_unavailable'):
        graph.invoke(initial_research_cursor(r.identity), {'configurable':{'thread_id':'research-graph'}})
    assert sends == [] and r.connection.execute('SELECT COUNT(*) FROM agent_source_call_ledger').fetchone() == (0,)
    r.connection.close()


def test_graph_never_resends_unknown_model_call_on_recovery(tmp_path, monkeypatch):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    sends=[]
    def lost(_):
        sends.append(1)
        raise RuntimeError('unknown outcome')
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, lost)
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    with pytest.raises(ValueError):
        graph.invoke(initial_research_cursor(r.identity), {'configurable':{'thread_id':'research-graph'}})
    with pytest.raises(ValueError): graph.resume(r.identity)
    assert sends == [1]
    assert r.connection.execute('SELECT status FROM research_model_reservations').fetchall() == [('started',)]
    r.connection.close()


def test_tampered_checkpoint_reference_is_rejected_before_dispatch(tmp_path, monkeypatch):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    sends = []
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, lambda m: sends.append(1))
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    cursor = initial_research_cursor(r.identity); cursor['source_call_ids'] = ['forged']
    with pytest.raises(ValueError, match='research_graph_unavailable'):
        graph.invoke(cursor, {'configurable':{'thread_id':'research-graph'}})
    assert sends == []
    assert r.connection.execute('SELECT COUNT(*) FROM agent_source_call_ledger').fetchone() == (0,)
    r.connection.close()


@pytest.mark.parametrize('failed_step', ['web', 'answer'])
def test_recovery_after_binding_before_projection_does_not_resend(tmp_path, monkeypatch, failed_step):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    source_sends = []
    def source(query, count, depth, send_boundary):
        with send_boundary():
            source_sends.append(1)
            return [{'url':'https://example.test/a','title':'合成','content':'合成来源','published_date':'2026-01-01'}]
    monkeypatch.setattr('webapp.research_source_adapters._tavily_rows', source)
    model_sends = []
    def model(_):
        model_sends.append(1)
        return json.dumps({'answer':'合成答案', 'analysis':{'schema_version':1,'claims':[], 'open_gaps':['证据有限'], 'summary':''}})
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, model)
    old = r.store.save_research_run; failed = []
    def fail_once(sid, run):
        if not failed and any(s.step_id == failed_step and s.status == 'completed' for s in run.step_runs):
            failed.append(1); raise RuntimeError('synthetic projection crash')
        return old(sid, run)
    monkeypatch.setattr(r.store, 'save_research_run', fail_once)
    def graph(): return build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    cursor = initial_research_cursor(r.identity); config = {'configurable': {'thread_id':'research-graph'}}
    with pytest.raises(ValueError, match='research_graph_unavailable'): graph().invoke(cursor, config)
    result = graph().invoke(cursor, config)
    assert result['phase'] == 'terminal'
    assert source_sends == [1] and model_sends == [1]
    r.connection.close()


def test_same_checkpoint_resumes_after_interrupted_projection(tmp_path, monkeypatch):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    model_calls = []
    def model(_):
        model_calls.append(1)
        return json.dumps({'answer':'合成答案','analysis':{'schema_version':1,'claims':[],'open_gaps':['限制'],'summary':''}})
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, model)
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    old = r.store.save_research_run; failed=[]
    def fail_once(sid, run):
        if not failed and any(s.step_id == 'answer' for s in run.step_runs):
            failed.append(1); raise RuntimeError('synthetic crash')
        return old(sid, run)
    monkeypatch.setattr(r.store, 'save_research_run', fail_once)
    with pytest.raises(ValueError):
        graph.invoke(initial_research_cursor(r.identity), {'configurable':{'thread_id':'research-graph'}})
    assert graph.resume(r.identity)['phase'] == 'terminal'
    assert model_calls == [1]
    r.connection.close()


def test_research_graph_runs_trusted_source_then_model_without_redispatch(tmp_path, monkeypatch):
    from webapp.agent_graph.research_graph import build_research_graph, initial_research_cursor
    r = rig(tmp_path, monkeypatch, graph_plan=True, preload_source=False)
    sends = []
    def model(messages):
        sends.append(1)
        return json.dumps({'answer':'合成答案', 'analysis':{'schema_version':1,'claims':[], 'open_gaps':['证据有限'], 'summary':''}})
    mb = _build_test_model_broker(r.store, r.ledger, r.broker, model)
    graph = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    cursor = initial_research_cursor(r.identity)
    config = {'configurable': {'thread_id': 'research-graph'}}
    out = graph.invoke(cursor, config)
    assert out['phase'] == 'terminal'
    assert out['completed_steps'] == ['web', 'verify', 'answer']
    assert len(out['source_call_ids']) == len(out['model_call_ids']) == 1
    assert len(sends) == 1
    assert r.store.get_research_run(r.identity.session_id, r.identity.research_run_id).status == 'partial'
    recovered = build_research_graph(checkpointer=InMemorySaver(), store=r.store, source_broker=r.broker, model_broker=mb)
    recovered.invoke(cursor, config)
    assert len(sends) == 1
    assert r.connection.execute('SELECT COUNT(*) FROM agent_source_call_ledger').fetchone() == (1,)
    r.connection.close()
