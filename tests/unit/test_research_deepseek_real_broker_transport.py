"""Offline real broker, fixed adapter, SQLite ledger and shared quota tests."""
import hashlib
import io
import json
from urllib3.response import HTTPResponse
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
import requests

from tests.unit.research_deepseek_isolation import block_network, clean_environment, CHILD_NETWORK_GUARD
from webapp.chat_models import IntentDecision, Scope, SourcePolicy, ToolPolicy
from webapp.chat_store import ChatStore
from webapp.research_models import ResearchPlan, ResearchRun, ResearchStep
from webapp.research_source_adapters import build_production_research_source_catalog
from webapp.research_source_authority import ResearchSourceIdentity
from webapp.research_source_broker import ResearchSourceBroker, _broker_token
from webapp.search_usage_store import SearchUsageStore
from webapp.source_call_ledger import SQLiteSourceCallLedger

OPERATION = 'web.deepseek.search.v1'
ARGS = {'query': '业绩'}


def make_broker(store, ledger, usage_path):
    from webapp.research_source_adapters import _DeepSeekAdapter
    descriptor = _DeepSeekAdapter()
    ordinary = SearchUsageStore(str(usage_path))
    research = SearchUsageStore(str(usage_path), 1)
    return ResearchSourceBroker(store=store, ledger=ledger, catalog={OPERATION: descriptor},
                                _token=_broker_token, _quota_stores=(ordinary, research)), descriptor


@pytest.fixture
def rig(tmp_path, monkeypatch):
    block_network(monkeypatch)
    for name in list(__import__('os').environ):
        if any(part in name.upper() for part in ('API_KEY', 'TOKEN', 'SECRET', 'PROXY')):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-test-key')
    store = ChatStore(str(tmp_path / 'chat.json'))
    session = store.create_session()['id']
    source_policy = SourcePolicy(web=True)
    scope = Scope.whole_corpus(source_policy=source_policy)
    policy = ToolPolicy(intent='research_task', allowed_tools=('web_search',), max_calls=1,
                        source_policy=source_policy)
    run = ResearchRun.new(ResearchPlan('研究', scope, (ResearchStep('get', 'retrieve', '检索'),), ('核对',)), run_id='research')
    store.save_research_run(session, run)
    context = {'deadline_at': time.time() + 3600, 'resume': {
        'question': '研究', 'scope': scope.to_dict(),
        'intent_decision': IntentDecision(intent='research_task').to_dict(),
        'tool_policy': policy.to_dict(), 'history_count': 0,
        'history_digest': hashlib.sha256(b'[]').hexdigest()}}
    assert store.save_graph_run_context(session, 'graph', context, research_run_id='research')
    connection = sqlite3.connect(tmp_path / 'ledger.sqlite', check_same_thread=False)
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    ledger.setup()
    usage = SearchUsageStore(str(tmp_path / 'usage.sqlite'), 1)
    broker, descriptor = make_broker(store, ledger, tmp_path / 'usage.sqlite')
    identity = ResearchSourceIdentity(session, 'research', 'graph')
    sends = []
    response_state = {'body': None}
    lock = threading.Lock()

    def send(adapter, request, **kwargs):
        with sqlite3.connect(tmp_path / 'ledger.sqlite') as db:
            rows = db.execute('''SELECT l.status, r.session_id, r.research_run_id,
                r.graph_run_id, r.call_id, l.call_id, r.call_key, l.call_key, p.consumed
                FROM research_source_reservations r JOIN agent_source_call_ledger l
                  ON l.run_id=r.graph_run_id AND l.call_key=r.call_key
                JOIN research_deepseek_dispatch_permissions p
                  ON p.graph_run_id=r.graph_run_id AND p.call_key=r.call_key''').fetchall()
        with lock:
            sends.append((rows, usage.usage_for_month(), adapter.max_retries.total, request.url))
        if response_state['body'] is None:
            raise requests.Timeout('offline unknown outcome')
        response = requests.Response()
        response.status_code = 200
        response.raw = HTTPResponse(body=io.BytesIO(response_state['body']), preload_content=False)
        response.request = request
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', send)
    yield SimpleNamespace(store=store, ledger=ledger, db=connection, broker=broker,
                          descriptor=descriptor, identity=identity, usage=usage, sends=sends,
                          root=tmp_path, response_state=response_state)
    connection.close()


def invoke(rig):
    try:
        rig.broker.call(rig.identity, OPERATION, ARGS)
    except ValueError as error:
        return str(error)


def test_production_catalog_remains_closed(rig):
    assert OPERATION not in build_production_research_source_catalog()
    assert type(rig.store) is ChatStore and type(rig.ledger) is SQLiteSourceCallLedger
    assert rig.sends == []


def test_committed_started_month_slot_and_consumed_identity_at_physical_send(rig):
    invoke(rig)
    assert len(rig.sends) == 1
    rows, quota, retries, url = rig.sends[0]
    assert len(rows) == 1
    status, session, research, graph, reservation_id, call_id, reservation_key, call_key, consumed = rows[0]
    assert (status, session, research, graph) == ('started', rig.identity.session_id, 'research', 'graph')
    assert reservation_id == call_id and reservation_key == call_key and consumed == 1
    assert quota['in_flight'] == 1 and quota['successful'] == 0
    assert retries == 0 and url == 'https://api.deepseek.com/v1/tools/search'


def test_same_key_concurrent_calls_have_one_physical_send(rig):
    gate = threading.Barrier(2)
    def run():
        gate.wait(timeout=10)
        return invoke(rig)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: run(), range(2)))
    assert len(rig.sends) == 1 and rig.sends[0][0][0][-1] == 1
    assert rig.usage.usage_for_month()['in_flight'] == 1


def test_exhausted_month_never_sends_but_keeps_started(rig):
    assert rig.usage.reserve_deepseek_slot()
    invoke(rig)
    assert rig.sends == []
    assert rig.db.execute('select status from agent_source_call_ledger').fetchall() == [('started',)]
    assert rig.usage.usage_for_month()['in_flight'] == 1


def test_timeout_restart_does_not_resend_or_release_month_slot(rig):
    outcome = invoke(rig)
    assert outcome == 'source_unknown'
    assert len(rig.sends) == 1 and rig.usage.usage_for_month()['in_flight'] == 1
    program = CHILD_NETWORK_GUARD + '''
import sqlite3, sys, threading
import requests
from webapp.chat_store import ChatStore
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.research_source_authority import ResearchSourceIdentity
from tests.unit.test_research_deepseek_real_broker_transport import make_broker, OPERATION, ARGS
calls = []
def send(*args, **kwargs):
    calls.append(True)
    raise AssertionError('unexpected physical send after restart')
requests.adapters.HTTPAdapter.send = send
store = ChatStore(sys.argv[1])
db = sqlite3.connect(sys.argv[2], check_same_thread=False)
ledger = SQLiteSourceCallLedger(db, threading.RLock()); ledger.setup()
broker, descriptor = make_broker(store, ledger, sys.argv[4])
try: broker.call(ResearchSourceIdentity(sys.argv[3], 'research', 'graph'), OPERATION, ARGS)
except ValueError as error: assert str(error) == 'interrupted_unknown_outcome', str(error)
else: raise AssertionError('unknown call unexpectedly succeeded')
assert not calls
'''
    result = subprocess.run([sys.executable, '-c', program, str(rig.root / 'chat.json'),
                             str(rig.root / 'ledger.sqlite'), rig.identity.session_id, str(rig.root / 'usage.sqlite')],
                            env=clean_environment(), capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert rig.usage.usage_for_month()['in_flight'] == 1


@pytest.mark.parametrize('field', ['claim', 'executor', 'quota', 'store', 'path', 'limit', 'monthly_limit', 'transport'])
def test_request_cannot_supply_trusted_context(rig, field):
    with pytest.raises(ValueError, match='invalid_arguments'):
        rig.broker.call(rig.identity, OPERATION, {**ARGS, field: 'forged'})
    assert rig.sends == []
    assert rig.usage.usage_for_month()['in_flight'] == 0


def test_real_chain_success_settles_and_binds(rig):
    rig.response_state['body'] = json.dumps({'results': [{'url': 'https://example.test/a', 'title': 'T', 'content': 'C'}]}).encode()
    result = rig.broker.call(rig.identity, OPERATION, ARGS)
    assert result.evidence and len(rig.sends) == 1
    assert rig.usage.usage_for_month()['successful'] == 1
    assert rig.usage.usage_for_month()['in_flight'] == 0
    assert rig.broker.restore(rig.identity, result.call_id).evidence == result.evidence


def test_real_chain_raw_results_settle_before_projection_failure(rig):
    rig.response_state['body'] = b'{"results":[{"url":"file:///bad","title":"T","content":"C"}]}'
    assert invoke(rig) == 'source_unknown'
    assert len(rig.sends) == 1
    assert rig.usage.usage_for_month()['successful'] == 1
    assert rig.usage.usage_for_month()['in_flight'] == 0
    assert invoke(rig) == 'interrupted_unknown_outcome'
    assert len(rig.sends) == 1


def test_real_chain_missing_key_releases_known_unsent(rig, monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY')
    assert invoke(rig) == 'source_unknown'
    assert not rig.sends
    assert rig.usage.usage_for_month()['in_flight'] == 0
    assert rig.usage.usage_for_month()['successful'] == 0


def test_real_chain_revoked_after_send_does_not_refund(rig, monkeypatch):
    rig.response_state['body'] = b'{"results":[{"url":"https://example.test/a","title":"T","content":"C"}]}'
    original = rig.broker._read_authority
    calls = []
    def revoke(identity):
        calls.append(True)
        if len(calls) > 2:
            raise ValueError('authority_invalid')
        return original(identity)
    monkeypatch.setattr(rig.broker, '_read_authority', revoke)
    assert invoke(rig) == 'authority_invalid'
    assert len(rig.sends) == 1
    assert rig.usage.usage_for_month()['successful'] == 1
    assert rig.usage.usage_for_month()['in_flight'] == 0

@pytest.mark.parametrize('change', ['cancel', 'question', 'deadline', 'policy', 'delete'])
def test_authority_change_during_real_quota_reserve_never_dispatches(rig, monkeypatch, change):
    entered, resume = threading.Event(), threading.Event()
    original = SearchUsageStore.reserve_deepseek_slot
    def reserve(store):
        slot = original(store)
        entered.set()
        assert resume.wait(10)
        return slot
    monkeypatch.setattr(SearchUsageStore, 'reserve_deepseek_slot', reserve)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(invoke, rig)
        try:
            assert entered.wait(10)
            if change == 'cancel':
                rig.store.cancel_research_graph(rig.identity.session_id, 'research', 'graph', threading.Event())
            elif change == 'delete':
                rig.broker._assembly.deletion.delete(rig.identity.session_id)
            else:
                with rig.store.lifecycle_lock():
                    data = json.loads((rig.root / 'chat.json').read_text())
                    context = data['graph_run_contexts']['graph']['context']
                    if change == 'question':
                        context['resume']['question'] = '另一个问题'
                    elif change == 'policy':
                        context['resume']['tool_policy']['allowed_tools'] = []
                    else:
                        context['deadline_at'] = time.time() - 1
                    (rig.root / 'chat.json').write_text(json.dumps(data, ensure_ascii=False))
        finally:
            resume.set()
        assert future.result(timeout=10) == ('session_deleting' if change == 'delete' else 'authority_invalid')
    assert not rig.sends
    assert rig.usage.usage_for_month()['in_flight'] == 0
    assert rig.db.execute('select status from agent_source_call_ledger').fetchall() == [('started',)]


def test_restore_rejects_changed_question(rig):
    rig.response_state['body'] = b'{"results":[{"url":"https://example.test/a","title":"T","content":"C"}]}'
    result = rig.broker.call(rig.identity, OPERATION, ARGS)
    with rig.store.lifecycle_lock():
        path = rig.root / 'chat.json'
        data = json.loads(path.read_text())
        data['graph_run_contexts']['graph']['context']['resume']['question'] = '另一个问题'
        path.write_text(json.dumps(data, ensure_ascii=False))
    with pytest.raises(ValueError, match='binding_invalid'):
        rig.broker.restore(rig.identity, result.call_id)
    assert len(rig.sends) == 1


def test_unsent_settlement_failure_keeps_month_slot(rig, monkeypatch):
    original = SearchUsageStore.reserve_deepseek_slot
    def reserve(store):
        slot = original(store)
        rig.store.cancel_research_graph(rig.identity.session_id, 'research', 'graph', threading.Event())
        return slot
    def fail_finish(*args, **kwargs):
        raise OSError('offline settlement failure')
    monkeypatch.setattr(SearchUsageStore, 'reserve_deepseek_slot', reserve)
    monkeypatch.setattr(SearchUsageStore, 'finish_deepseek_slot', fail_finish)
    assert invoke(rig) == 'authority_invalid'
    assert not rig.sends
    assert rig.usage.usage_for_month()['in_flight'] == 1
    assert rig.db.execute('select status from agent_source_call_ledger').fetchall() == [('started',)]


def test_cancel_request_inside_guarded_send_stays_pending(rig, monkeypatch):
    original = requests.adapters.HTTPAdapter.send
    def cancel_then_send(adapter, request, **kwargs):
        assert rig.broker.request_cancellation(rig.identity, threading.Event()) == 'pending'
        assert rig.broker.confirm_cancellation(rig.identity, timeout=0) == 'pending'
        return original(adapter, request, **kwargs)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', cancel_then_send)
    assert invoke(rig) == 'source_unknown'
    assert len(rig.sends) == 1
    assert rig.usage.usage_for_month()['in_flight'] == 1
