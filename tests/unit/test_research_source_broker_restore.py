"""Durable verified-reuse contract; no provider network access."""
import json
import socket

import pytest

from tests.unit.test_research_source_broker_call import OPERATION, build_rig


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError('network forbidden')
    monkeypatch.setattr(socket.socket, 'connect', refuse)
    monkeypatch.setattr(socket.socket, 'connect_ex', refuse)


def test_call_persists_rederivable_versioned_projection_and_restore(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    envelope = json.loads(rig.connection.execute('SELECT payload FROM research_versioned_bindings').fetchone()[0])
    assert envelope['schema_version'] == 3
    assert envelope['locators'] and envelope['source_rows']
    restored = rig.broker.restore(rig.identity, result.call_id)
    assert restored == result
    assert len(rig.dispatch) == 1


def test_restore_rechecks_fresh_authority_without_dispatch(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert rig.broker.restore(rig.identity, result.call_id) == result
    data = json.loads((tmp_path / 'chat.json').read_text())
    data['sessions'] = []
    (tmp_path / 'chat.json').write_text(json.dumps(data))
    with pytest.raises(ValueError):
        rig.broker.restore(rig.identity, result.call_id)
    assert len(rig.dispatch) == 1


@pytest.mark.parametrize('mutation', ['evidence', 'locator', 'row_extra', 'version', 'legacy', 'v2', 'unknown_schema', 'bad_question_hash', 'digest'])
def test_restore_rejects_bad_binding_even_with_matching_completion(tmp_path, monkeypatch, mutation):
    from webapp.source_call_ledger import SQLiteSourceCallLedger
    rig = build_rig(tmp_path, monkeypatch)
    result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    envelope = json.loads(rig.connection.execute('SELECT payload FROM research_versioned_bindings').fetchone()[0])
    if mutation == 'evidence':
        envelope['evidence'][0]['title'] = 'forged'
    elif mutation == 'locator':
        envelope['locators'][0][1] = '0' * 64
    elif mutation == 'row_extra':
        envelope['source_rows'][0]['extra'] = 'forged'
    elif mutation == 'version':
        envelope['normalizer_version'] = 'unknown'
    elif mutation == 'legacy':
        envelope['schema_version'] = 1
        del envelope['source_rows'], envelope['locators'], envelope['question_fingerprint']
    elif mutation == 'v2':
        envelope['schema_version'] = 2
        del envelope['question_fingerprint']
    elif mutation == 'unknown_schema':
        envelope['schema_version'] = 4
    elif mutation == 'bad_question_hash':
        envelope['question_fingerprint'] = 'invalid'
    else:
        envelope['payload_digest'] = '0' * 64
    if mutation != 'digest':
        envelope['payload_digest'] = SQLiteSourceCallLedger.research_payload_digest(envelope)
    payload = SQLiteSourceCallLedger._research_json(envelope)
    rig.connection.execute('UPDATE research_versioned_bindings SET payload=?', (payload,))
    rig.connection.execute('UPDATE research_source_reservations SET payload_digest=?, normalizer_version=?',
                           (envelope['payload_digest'], envelope['normalizer_version']))
    rig.connection.commit()
    with pytest.raises(ValueError):
        rig.broker.restore(rig.identity, result.call_id)
    assert len(rig.dispatch) == 1


def test_restore_wrong_identity_cancel_and_deletion_reject_without_dispatch(tmp_path, monkeypatch):
    import threading
    from webapp.research_source_authority import ResearchSourceIdentity
    rig = build_rig(tmp_path, monkeypatch)
    result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    with pytest.raises(ValueError):
        rig.broker.restore(ResearchSourceIdentity(rig.session_id, 'other', 'graph'), result.call_id)
    rig.store.cancel_research_graph(rig.session_id, 'research', 'graph', threading.Event())
    with pytest.raises(ValueError):
        rig.broker.restore(rig.identity, result.call_id)
    rig.ledger.mark_session_deleting(rig.session_id)
    with pytest.raises(ValueError):
        rig.broker.restore(rig.identity, result.call_id)
    assert len(rig.dispatch) == 1


def test_restore_across_independent_process_without_dispatch(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    rig = build_rig(tmp_path, monkeypatch)
    script = r'''
import json, socket, sqlite3, sys, threading
from webapp.chat_store import ChatStore
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.research_source_authority import ResearchSourceIdentity
from webapp.research_source_broker import build_production_research_source_broker
from webapp import research_source_adapters
socket.socket.connect = lambda *a, **k: (_ for _ in ()).throw(AssertionError('network forbidden'))
def dispatch(*a, **k):
    with open(sys.argv[4], 'a') as f: f.write('dispatch\n')
    return [{'url': 'https://example.test/a', 'title': '公告', 'content': '正文内容', 'published_date': '2026-01-01'}]
research_source_adapters._tavily_rows = dispatch
store = ChatStore(sys.argv[1]); connection = sqlite3.connect(sys.argv[2])
ledger = SQLiteSourceCallLedger(connection, threading.RLock()); ledger.setup()
broker = build_production_research_source_broker(store=store, ledger=ledger)
identity = ResearchSourceIdentity(sys.argv[3], 'research', 'graph')
result = (broker.call(identity, 'web.tavily.search.v1', {'query': '业绩'}) if sys.argv[5] == 'call'
          else broker.restore(identity, sys.argv[5]))
print(json.dumps({'call_id': result.call_id, 'evidence': [x.to_dict() for x in result.evidence]}, ensure_ascii=False))
'''
    marker = tmp_path / 'dispatch.txt'
    marker.write_text('')
    args = [sys.executable, '-c', script, str(tmp_path / 'chat.json'),
            str(tmp_path / 'ledger.sqlite'), rig.session_id, str(marker)]
    first = subprocess.run(args + ['call'], capture_output=True, text=True,
                           env=os.environ.copy(), timeout=30)
    assert first.returncode == 0, first.stderr
    expected = json.loads(first.stdout)
    assert marker.read_text() == 'dispatch\n'
    second = subprocess.run(args + [expected['call_id']], capture_output=True, text=True,
                            env=os.environ.copy(), timeout=30)
    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout) == expected
    assert marker.read_text() == 'dispatch\n' and rig.dispatch == []



@pytest.mark.parametrize('change', ['budget', 'policy', 'scope', 'deadline', 'old_supplement'])
def test_restore_authority_changes_fail_closed(tmp_path, monkeypatch, change):
    rig = build_rig(tmp_path, monkeypatch)
    result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    path = tmp_path / 'chat.json'
    data = json.loads(path.read_text())
    context = data['graph_run_contexts']['graph']['context']
    if change == 'budget':
        context['resume']['tool_policy']['max_calls'] = 0
    elif change == 'policy':
        context['resume']['tool_policy']['allowed_tools'] = []
    elif change == 'scope':
        context['resume']['scope']['report_ids'] = ['unapproved']
    elif change == 'deadline':
        context['deadline_at'] = 1
    else:
        data['supplements']['legacy'] = {'id': 'legacy', 'research_run_id': 'research'}
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        rig.broker.restore(rig.identity, result.call_id)
    assert len(rig.dispatch) == 1


@pytest.mark.parametrize('first', ['cancel', 'delete'])
def test_restore_waiting_for_lifecycle_lock_observes_committed_revocation(tmp_path, monkeypatch, first):
    import threading
    rig = build_rig(tmp_path, monkeypatch)
    result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    started = threading.Event()
    outcomes = []
    def restore():
        started.set()
        try:
            outcomes.append(rig.broker.restore(rig.identity, result.call_id))
        except ValueError as exc:
            outcomes.append(str(exc))
    with rig.store.lifecycle_lock():
        worker = threading.Thread(target=restore)
        worker.start()
        assert started.wait(10)
        if first == 'cancel':
            rig.store.cancel_research_graph(rig.session_id, 'research', 'graph', threading.Event())
        else:
            rig.ledger.mark_session_deleting(rig.session_id)
    worker.join(10)
    assert not worker.is_alive()
    assert outcomes == [ 'authority_invalid' if first == 'cancel' else 'session_deleting']
    assert len(rig.dispatch) == 1


@pytest.mark.parametrize('change', ['unknown_schema', 'corrupt_json', 'missing', 'references'])
def test_restore_rejects_invalid_or_unavailable_versioned_records(tmp_path, monkeypatch, change):
    from webapp.source_call_ledger import SQLiteSourceCallLedger
    rig = build_rig(tmp_path, monkeypatch)
    result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    payload = rig.connection.execute('SELECT payload FROM research_versioned_bindings').fetchone()[0]
    if change == 'missing':
        rig.connection.execute('DELETE FROM research_versioned_bindings')
    elif change == 'corrupt_json':
        rig.connection.execute('UPDATE research_versioned_bindings SET payload=?', ('{',))
    else:
        envelope = json.loads(payload)
        if change == 'unknown_schema':
            envelope['schema_version'] = 999
        else:
            envelope['authorization_refs'] = [{'id': 'unverified'}]
        envelope['payload_digest'] = SQLiteSourceCallLedger.research_payload_digest(envelope)
        rig.connection.execute('UPDATE research_versioned_bindings SET payload=?',
                               (SQLiteSourceCallLedger._research_json(envelope),))
        rig.connection.execute('UPDATE research_source_reservations SET payload_digest=?',
                               (envelope['payload_digest'],))
    rig.connection.commit()
    with pytest.raises(ValueError):
        rig.broker.restore(rig.identity, result.call_id)
    assert len(rig.dispatch) == 1


@pytest.mark.parametrize('later', ['cancel', 'delete'])
def test_restore_holding_lifecycle_lock_linearizes_before_revocation(tmp_path, monkeypatch, later):
    import threading
    rig = build_rig(tmp_path, monkeypatch)
    result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    inside, release, revoker_started = threading.Event(), threading.Event(), threading.Event()
    original = rig.broker._verify_projection
    outcomes = []
    def verify(*args):
        inside.set()
        assert release.wait(10)
        product = original(*args)
        outcomes.append(('verified', None))
        return product
    monkeypatch.setattr(rig.broker, '_verify_projection', verify)
    def restore():
        outcomes.append(('restore', rig.broker.restore(rig.identity, result.call_id)))
    def revoke():
        revoker_started.set()
        if later == 'cancel':
            rig.store.cancel_research_graph(rig.session_id, 'research', 'graph', threading.Event())
        else:
            with rig.store.lifecycle_lock():
                rig.ledger.mark_session_deleting(rig.session_id)
        outcomes.append(('revoke', None))
    worker = threading.Thread(target=restore)
    worker.start()
    assert inside.wait(10)
    revoker = threading.Thread(target=revoke)
    revoker.start()
    assert revoker_started.wait(10)
    release.set()
    worker.join(10); revoker.join(10)
    assert not worker.is_alive() and not revoker.is_alive()
    assert ('restore', result) in outcomes
    assert outcomes.index(('verified', None)) < outcomes.index(('revoke', None))
    with pytest.raises(ValueError):
        rig.broker.restore(rig.identity, result.call_id)
    assert len(rig.dispatch) == 1


def test_restore_does_not_upgrade_legacy_success_and_json_binding(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    rig.connection.execute('DELETE FROM research_versioned_bindings')
    rig.connection.execute('DELETE FROM research_source_reservations')
    rig.connection.execute('INSERT INTO research_source_bindings VALUES (?, ?, ?, ?, ?)',
                           (rig.session_id, 'research', 'graph', result.call_id, '{}'))
    rig.connection.commit()
    with pytest.raises(ValueError):
        rig.broker.restore(rig.identity, result.call_id)
    assert len(rig.dispatch) == 1
