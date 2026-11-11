import hashlib
import json
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from webapp.chat_models import IntentDecision, Scope, SourcePolicy, ToolPolicy
from webapp.chat_store import ChatStore
from webapp.research_models import ResearchPlan, ResearchRun, ResearchStep
from webapp.research_source_authority import ResearchSourceIdentity
from webapp.research_source_deletion import ResearchSourceAssembly
from webapp.source_call_ledger import SQLiteSourceCallLedger


def rig(tmp_path, monkeypatch):
    from webapp.research_source_broker import build_production_research_source_broker
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    policy = ToolPolicy(intent='research_task', allowed_tools=('web_search',), max_calls=2,
                        source_policy=SourcePolicy(web=True))
    scope = Scope.whole_corpus(source_policy=policy.source_policy)
    plan = ResearchPlan('合成研究', scope, (ResearchStep('answer', 'answer', '综合'),), ('核对',))
    run = ResearchRun.new(plan, run_id='research')
    store.save_research_run(sid, run)
    ctx = {'deadline_at': time.time()+3600, 'resume': {'question':'合成研究', 'scope':scope.to_dict(),
           'intent_decision':IntentDecision(intent='research_task').to_dict(), 'tool_policy':policy.to_dict(),
           'history_count':0, 'history_digest':hashlib.sha256(b'[]').hexdigest()}}
    assert store.save_graph_run_context(sid, 'graph', ctx, research_run_id=run.id)
    connection = sqlite3.connect(str(tmp_path / 'ledger.sqlite3'), check_same_thread=False)
    ledger = SQLiteSourceCallLedger(connection, threading.RLock()); ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    monkeypatch.setattr('webapp.research_source_adapters._tavily_rows',
                        lambda query, count, depth, send_boundary: [{'url':'https://example.test/a', 'title':'合成', 'content':'合成来源', 'published_date':'2026-01-01'}])
    broker = build_production_research_source_broker(store=store, ledger=ledger)
    ident = ResearchSourceIdentity(sid, 'research', 'graph')
    source = broker.call(ident, 'web.tavily.search.v1', {'query':'合成研究', 'max_results':1})
    return SimpleNamespace(store=store, ledger=ledger, assembly=assembly, broker=broker,
                           identity=ident, source=source, connection=connection)


def test_model_broker_invokes_once_and_restores_from_authority(tmp_path, monkeypatch):
    from webapp.research_model_broker import _build_test_model_broker
    r = rig(tmp_path, monkeypatch); sends = []
    def fake(messages):
        sends.append(messages)
        return json.dumps({'answer':'合成结论', 'analysis':{'schema_version':1,'claims':[], 'open_gaps':[], 'summary':''}})
    broker = _build_test_model_broker(r.store, r.ledger, r.broker, fake)
    result = broker.synthesize(r.identity, step_id='answer', source_call_ids=[r.source.call_id])
    assert len(sends) == 1 and result.answer == '合成结论'
    assert broker.restore(r.identity, result.call_id, step_id='answer', source_call_ids=[r.source.call_id]).answer == '合成结论'
    assert broker.lookup_existing(r.identity, step_id='answer', source_call_ids=[r.source.call_id]).call_id == result.call_id
    with pytest.raises(ValueError):
        broker.synthesize(r.identity, step_id='answer', source_call_ids=[r.source.call_id])
    assert len(sends) == 1
    r.assembly.deletion.delete(r.identity.session_id)
    with pytest.raises(ValueError): broker.restore(r.identity, result.call_id, step_id='answer', source_call_ids=[r.source.call_id])
    r.connection.close()


def test_production_factory_rejects_provider_with_retry(tmp_path, monkeypatch):
    from langchain_openai import ChatOpenAI
    from webapp.research_model_broker import build_production_research_model_broker
    r = rig(tmp_path, monkeypatch)
    monkeypatch.setattr('webapp.agent_graph.model_provider.create_chat_model', lambda: ChatOpenAI(api_key='dummy', model='test', max_retries=1))
    with pytest.raises(ValueError, match='unsafe research model adapter'):
        build_production_research_model_broker(store=r.store, ledger=r.ledger, source_broker=r.broker)
    r.connection.close()


def test_model_unknown_result_never_retries(tmp_path, monkeypatch):
    from webapp.research_model_broker import _build_test_model_broker
    r = rig(tmp_path, monkeypatch); sends = []
    def lost(_messages):
        sends.append(1)
        raise RuntimeError('internal secret')
    broker = _build_test_model_broker(r.store, r.ledger, r.broker, lost)
    for _ in range(2):
        with pytest.raises(ValueError, match='research_model_unavailable'):
            broker.synthesize(r.identity, step_id='answer', source_call_ids=[r.source.call_id])
    assert len(sends) == 1
    assert r.connection.execute('SELECT status FROM research_model_reservations').fetchall() == [('started',)]
    r.connection.close()


def test_model_cannot_publish_after_session_deleted_during_send(tmp_path, monkeypatch):
    from webapp.research_model_broker import _build_test_model_broker
    r = rig(tmp_path, monkeypatch)
    def delete_during_send(_messages):
        r.assembly.deletion.delete(r.identity.session_id)
        return json.dumps({'answer':'合成结论', 'analysis':{'schema_version':1,'claims':[], 'open_gaps':[], 'summary':''}})
    broker = _build_test_model_broker(r.store, r.ledger, r.broker, delete_during_send)
    with pytest.raises(ValueError, match='research_model_unavailable'):
        broker.synthesize(r.identity, step_id='answer', source_call_ids=[r.source.call_id])
    assert r.connection.execute('SELECT count(*) FROM research_model_results').fetchone() == (0,)
    r.connection.close()


def test_model_broker_refuses_unowned_source_without_send(tmp_path, monkeypatch):
    from webapp.research_model_broker import _build_test_model_broker
    r = rig(tmp_path, monkeypatch); sends=[]
    broker = _build_test_model_broker(r.store, r.ledger, r.broker, lambda m: sends.append(m))
    with pytest.raises(ValueError): broker.synthesize(r.identity, step_id='answer', source_call_ids=['unknown'])
    assert sends == []
    r.connection.close()
