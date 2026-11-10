import sqlite3
import threading

import pytest

from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.source_runtime import SourceCall, SourceResult


def setup_ledger(tmp_path):
    connection = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    ledger.setup()
    call = SourceCall('synthetic', 'web_search', 'web', {'query': 'synthetic'})
    claim = ledger.claim(run_id='graph', scope={}, call=call, limits={'total': 1, 'web': 1})
    return connection, ledger, claim


def test_binding_requires_completed_successful_ledger_call(tmp_path):
    connection, ledger, claim = setup_ledger(tmp_path)
    with pytest.raises(ValueError):
        ledger.store_research_binding(session_id='session', research_run_id='research', graph_run_id='graph', call_id=claim.call_id, payload='{}')
    ledger.complete(run_id='graph', claim=claim, result=SourceResult('', 'synthetic', 'web_search', 'web', 'success'))
    ledger.store_research_binding(session_id='session', research_run_id='research', graph_run_id='graph', call_id=claim.call_id, payload='{}')
    assert ledger.load_research_binding(session_id='session', research_run_id='research', graph_run_id='graph', call_id=claim.call_id) == '{}'
    connection.close()


def test_binding_is_immutable_and_identity_bound(tmp_path):
    connection, ledger, claim = setup_ledger(tmp_path)
    ledger.complete(run_id='graph', claim=claim, result=SourceResult('', 'synthetic', 'web_search', 'web', 'success'))
    args = dict(session_id='session', research_run_id='research', graph_run_id='graph', call_id=claim.call_id, payload='{}')
    ledger.store_research_binding(**args)
    ledger.store_research_binding(**args)
    with pytest.raises(ValueError):
        ledger.store_research_binding(**{**args, 'payload': '{"changed":true}'})
    with pytest.raises(ValueError):
        ledger.load_research_binding(session_id='other', research_run_id='research', graph_run_id='graph', call_id=claim.call_id)
    connection.close()


def test_versioned_binding_rejects_legacy_success(tmp_path):
    connection, ledger, claim = setup_ledger(tmp_path)
    ledger.complete(run_id='graph', claim=claim, result=SourceResult('', 'synthetic', 'web_search', 'web', 'success'))
    ledger.store_research_binding(session_id='session', research_run_id='research', graph_run_id='graph', call_id=claim.call_id, payload='{}')
    with pytest.raises(ValueError):
        ledger.load_versioned_research_binding(session_id='session', research_run_id='research', graph_run_id='graph', call_id=claim.call_id)
    connection.close()


def test_research_reservation_completion_binding_are_separate(tmp_path):
    connection = sqlite3.connect(tmp_path / 'new.sqlite')
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    ledger.setup()
    call = SourceCall('synthetic', 'web_search', 'web', {'query': 'secret'})
    claim = ledger.reserve_research_call(session_id='session', research_run_id='research', graph_run_id='graph', scope={}, call=call, limits={'total': 1, 'web': 1}, adapter_id='fixed', adapter_version='1', normalizer_version='1')
    envelope = dict(schema_version=1, session_id='session', research_run_id='research', graph_run_id='graph', call_id=claim.call_id, call_key=claim.key, adapter_id='fixed', adapter_version='1', normalizer_version='1', scope_fingerprint='a'*64, policy_fingerprint='b'*64, history_fingerprint='c'*64, authorization_refs=[], effective_scope_fingerprint='d'*64, fetched_at='2026-01-01T00:00:00Z', evidence=[], facts=[])
    envelope['payload_digest'] = ledger.research_payload_digest(envelope)
    with pytest.raises(ValueError):
        ledger.store_versioned_research_binding(envelope)
    ledger.complete_research_call(graph_run_id='graph', claim=claim, payload_digest=envelope['payload_digest'])
    with pytest.raises(ValueError):
        ledger.load_versioned_research_binding(session_id='session', research_run_id='research', graph_run_id='graph', call_id=claim.call_id)
    ledger.store_versioned_research_binding(envelope)
    ledger.store_versioned_research_binding(envelope)
    assert ledger.load_versioned_research_binding(session_id='session', research_run_id='research', graph_run_id='graph', call_id=claim.call_id) == envelope
    with pytest.raises(ValueError):
        ledger.store_versioned_research_binding({**envelope, 'facts': ['tampered']})
    with pytest.raises(ValueError):
        ledger.load_versioned_research_binding(session_id='other', research_run_id='research', graph_run_id='graph', call_id=claim.call_id)
    assert 'secret' not in str(connection.execute('SELECT * FROM agent_source_call_ledger').fetchall())
    connection.close()


def test_versioned_binding_competing_connections(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    path = tmp_path / 'race.sqlite'
    connection = sqlite3.connect(path)
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    ledger.setup()
    call = SourceCall('synthetic', 'web_search', 'web', {})
    claim = ledger.reserve_research_call(session_id='s', research_run_id='r', graph_run_id='g', scope={}, call=call, limits={'total': 1, 'web': 1}, adapter_id='fixed', adapter_version='1', normalizer_version='1')
    envelope = dict(schema_version=1, session_id='s', research_run_id='r', graph_run_id='g', call_id=claim.call_id, call_key=claim.key, adapter_id='fixed', adapter_version='1', normalizer_version='1', scope_fingerprint='a'*64, policy_fingerprint='b'*64, history_fingerprint='c'*64, authorization_refs=[], effective_scope_fingerprint='d'*64, fetched_at='2026-01-01T00:00:00Z', evidence=[], facts=[])
    envelope['payload_digest'] = ledger.research_payload_digest(envelope)
    ledger.complete_research_call(graph_run_id='g', claim=claim, payload_digest=envelope['payload_digest'])
    connection.close()
    def race(values):
        barrier = threading.Barrier(2)
        def write(value):
            conn = sqlite3.connect(path, timeout=5)
            instance = SQLiteSourceCallLedger(conn, threading.RLock())
            barrier.wait()
            try:
                instance.store_versioned_research_binding(value)
                return 'ok'
            except ValueError:
                return 'rejected'
            finally:
                conn.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(write, values))
    assert race([envelope, envelope]) == ['ok', 'ok']
    modified = {**envelope, 'facts': ['different']}
    modified['payload_digest'] = ledger.research_payload_digest(modified)
    assert sorted(race([envelope, modified])) == ['ok', 'rejected']
    conn = sqlite3.connect(path)
    assert conn.execute('SELECT count(*) FROM research_versioned_bindings').fetchone() == (1,)
    conn.close()


def test_versioned_payload_strict_schema_and_utf8_limit():
    ledger = SQLiteSourceCallLedger
    envelope = dict(schema_version=1, session_id='s', research_run_id='r', graph_run_id='g', call_id='c', call_key='0'*64, adapter_id='fixed', adapter_version='1', normalizer_version='1', scope_fingerprint='a'*64, policy_fingerprint='b'*64, history_fingerprint='c'*64, authorization_refs=[], effective_scope_fingerprint='d'*64, fetched_at='2026-01-01T00:00:00Z', evidence=[], facts=[])
    envelope['payload_digest'] = ledger.research_payload_digest(envelope)
    base = len(ledger._research_json(envelope).encode('utf-8'))
    envelope['evidence'] = ['x' * (65536 - base - 2)]
    envelope['payload_digest'] = ledger.research_payload_digest(envelope)
    assert len(ledger._validate_research_envelope(envelope).encode('utf-8')) == 65536
    for changed in ({**envelope, 'evidence': ['x' * (65536 - base - 1)]}, {**envelope, 'schema_version': 2}, {**envelope, 'extra': 1}, {**envelope, 'authorization_refs': [{'request': 'secret'}]}):
        changed['payload_digest'] = ledger.research_payload_digest(changed)
        with pytest.raises(ValueError):
            ledger._validate_research_envelope(changed)
    envelope['evidence'] = ['中' * (65536 - base - 2)]
    envelope['payload_digest'] = ledger.research_payload_digest(envelope)
    with pytest.raises(ValueError):
        ledger._validate_research_envelope(envelope)


def test_versioned_read_rejects_corruption_and_duplicate_call(tmp_path):
    connection = sqlite3.connect(tmp_path / 'corrupt.sqlite')
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    ledger.setup()
    call = SourceCall('synthetic', 'web_search', 'web', {})
    claim = ledger.reserve_research_call(session_id='s', research_run_id='r', graph_run_id='g', scope={}, call=call, limits={'total': 1, 'web': 1}, adapter_id='fixed', adapter_version='1', normalizer_version='1')
    envelope = dict(schema_version=1, session_id='s', research_run_id='r', graph_run_id='g', call_id=claim.call_id, call_key=claim.key, adapter_id='fixed', adapter_version='1', normalizer_version='1', scope_fingerprint='a'*64, policy_fingerprint='b'*64, history_fingerprint='c'*64, authorization_refs=[], effective_scope_fingerprint='d'*64, fetched_at='2026-01-01T00:00:00Z', evidence=[], facts=[])
    envelope['payload_digest'] = ledger.research_payload_digest(envelope)
    ledger.complete_research_call(graph_run_id='g', claim=claim, payload_digest=envelope['payload_digest'])
    ledger.store_versioned_research_binding(envelope)
    args = dict(session_id='s', research_run_id='r', graph_run_id='g', call_id=claim.call_id)
    saved = connection.execute('SELECT payload FROM research_versioned_bindings').fetchone()[0]
    connection.execute("UPDATE research_versioned_bindings SET payload='{}'")
    connection.commit()
    with pytest.raises(ValueError):
        ledger.load_versioned_research_binding(**args)
    connection.execute('UPDATE research_versioned_bindings SET payload=?', (saved,))
    connection.execute("INSERT INTO agent_source_call_ledger (run_id,call_key,provider,operation,category,status,call_id) VALUES ('g','duplicate','x','x','web','success',?)", (claim.call_id,))
    connection.commit()
    with pytest.raises(ValueError):
        ledger.load_versioned_research_binding(**args)
    connection.close()


def test_legacy_binding_is_not_authoritative_during_deletion(tmp_path):
    connection, ledger, claim = setup_ledger(tmp_path)
    ledger.complete(run_id='graph', claim=claim, result=SourceResult('', 'synthetic', 'web_search', 'web', 'success'))
    args = dict(session_id='session', research_run_id='research', graph_run_id='graph', call_id=claim.call_id)
    ledger.store_research_binding(**args, payload='{}')
    ledger.mark_session_deleting('session')
    with pytest.raises(ValueError, match='session_deleting'):
        ledger.load_research_binding(**args)
    with pytest.raises(ValueError, match='session_deleting'):
        ledger.store_research_binding(**args, payload='{}')
    connection.close()
