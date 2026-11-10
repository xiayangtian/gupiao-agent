import sqlite3
import threading

import pytest

from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.source_runtime import SourceCall, SourceResult


def test_deletion_marker_blocks_only_new_research_storage_across_connections(tmp_path):
    path = tmp_path / 'ledger.sqlite'
    first = sqlite3.connect(path)
    ledger = SQLiteSourceCallLedger(first, threading.RLock())
    ledger.setup()
    call = SourceCall('synthetic', 'web_search', 'web', {})
    def reserve(graph):
        return ledger.reserve_research_call(session_id='s', research_run_id='r', graph_run_id=graph, scope={}, call=call, limits={'total': 3, 'web': 3}, adapter_id='fixed', adapter_version='1', normalizer_version='1')
    claim = reserve('g')
    envelope = dict(schema_version=1, session_id='s', research_run_id='r', graph_run_id='g', call_id=claim.call_id, call_key=claim.key, adapter_id='fixed', adapter_version='1', normalizer_version='1', scope_fingerprint='a'*64, policy_fingerprint='b'*64, history_fingerprint='c'*64, authorization_refs=[], effective_scope_fingerprint='d'*64, fetched_at='2026-01-01T00:00:00Z', evidence=[], facts=[])
    envelope['payload_digest'] = ledger.research_payload_digest(envelope)
    ledger.complete_research_call(graph_run_id='g', claim=claim, payload_digest=envelope['payload_digest'])
    ledger.store_versioned_research_binding(envelope)
    assert ledger.load_versioned_research_binding(session_id='s', research_run_id='r', graph_run_id='g', call_id=claim.call_id) == envelope
    pending = reserve('pending')
    before = first.execute('SELECT * FROM agent_source_call_ledger ORDER BY run_id').fetchall()
    assert not ledger.is_session_deleting('s')
    second = sqlite3.connect(path)
    other = SQLiteSourceCallLedger(second, threading.RLock())
    other.mark_session_deleting('s')
    other.mark_session_deleting('s')
    second.close()
    assert ledger.is_session_deleting('s')
    assert not ledger.is_session_deleting('other')
    other_claim = ledger.reserve_research_call(session_id='other', research_run_id='r', graph_run_id='other', scope={}, call=call, limits={'total': 1, 'web': 1}, adapter_id='fixed', adapter_version='1', normalizer_version='1')
    assert other_claim.disposition == 'reserved'
    with pytest.raises(ValueError, match='session_deleting'):
        reserve('new')
    with pytest.raises(ValueError, match='session_deleting'):
        ledger.complete_research_call(graph_run_id='pending', claim=pending, payload_digest='a'*64)
    with pytest.raises(RuntimeError):
        ledger.complete(run_id='pending', claim=pending, result=SourceResult('', 'synthetic', 'web_search', 'web', 'success'))
    with pytest.raises(ValueError, match='session_deleting'):
        ledger.store_versioned_research_binding(envelope)
    with pytest.raises(ValueError, match='session_deleting'):
        ledger.load_versioned_research_binding(session_id='s', research_run_id='r', graph_run_id='g', call_id=claim.call_id)
    assert first.execute("SELECT * FROM agent_source_call_ledger WHERE run_id IN ('g', 'pending') ORDER BY run_id").fetchall() == before
    assert first.execute('SELECT count(*) FROM research_versioned_bindings').fetchone() == (1,)
    assert ledger.claim(run_id='legacy', scope={}, call=call, limits={'total': 1, 'web': 1}).disposition == 'reserved'
    first.close()
    reopened = sqlite3.connect(path)
    restarted = SQLiteSourceCallLedger(reopened, threading.RLock())
    assert restarted.is_session_deleting('s')
    reopened.execute("UPDATE research_session_deletions SET phase='unknown' WHERE session_id='s'")
    reopened.commit()
    assert restarted.is_session_deleting('s')
    with pytest.raises(ValueError, match='session_deleting'):
        restarted.load_versioned_research_binding(session_id='s', research_run_id='r', graph_run_id='g', call_id=claim.call_id)
    for invalid in ('', ' ', 'x' * 129, None):
        with pytest.raises(ValueError):
            restarted.mark_session_deleting(invalid)
    reopened.close()


def test_coordinator_retries_delete_after_store_failure_and_restart(tmp_path, monkeypatch):
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly

    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    coordinator = ResearchSourceAssembly(store, ledger).deletion
    _seed_research_binding(ledger, sid)
    original = store._save
    monkeypatch.setattr(store, '_save', lambda: (_ for _ in ()).throw(OSError('replace failed')))
    with pytest.raises(OSError):
        coordinator.delete(sid)
    assert ledger.is_session_deleting(sid)
    monkeypatch.setattr(store, '_save', original)
    # Unknown replace outcomes deliberately leave this store read-only. A new
    # process must load the durable result and recover the committed marker.
    from webapp.chat_store import ChatStoreReadOnlyError
    with pytest.raises(ChatStoreReadOnlyError):
        coordinator.recover()
    assert ledger.is_session_deleting(sid)
    conn.close()
    _recover_in_subprocess(tmp_path, sid)
    assert ChatStore(str(tmp_path / 'chat.json')).get_session(sid) is None


def test_marker_failure_does_not_delete_chat(tmp_path, monkeypatch):
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    monkeypatch.setattr(ledger, 'mark_session_deleting', lambda _: (_ for _ in ()).throw(sqlite3.OperationalError('failed')))
    with pytest.raises(sqlite3.OperationalError):
        ResearchSourceAssembly(store, ledger).deletion.delete(sid)
    assert store.get_session(sid) is not None
    assert not ledger.is_session_deleting(sid)
    conn.close()


def test_shared_assembly_rejects_mismatched_instances(tmp_path):
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    store = ChatStore(str(tmp_path / 'chat.json'))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    with pytest.raises((ValueError, TypeError)):
        ResearchSourceAssembly(store, object())
    with pytest.raises(ValueError):
        ResearchSourceAssembly(store, ledger)
    with pytest.raises(ValueError):
        ResearchSourceAssembly(ChatStore(str(tmp_path / 'chat.json')), ledger)
    with pytest.raises(ValueError):
        assembly.require_store(ChatStore(str(tmp_path / 'chat.json')))
    conn.close()


def test_inflight_real_binding_is_rejected_after_marker(tmp_path, monkeypatch):
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite', check_same_thread=False)
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    call = SourceCall('synthetic', 'web_search', 'web', {})
    claim = ledger.reserve_research_call(session_id=sid, research_run_id='r', graph_run_id='g', scope={}, call=call, limits={'total': 1, 'web': 1}, adapter_id='fixed', adapter_version='1', normalizer_version='1')
    envelope = dict(schema_version=1, session_id=sid, research_run_id='r', graph_run_id='g', call_id=claim.call_id, call_key=claim.key, adapter_id='fixed', adapter_version='1', normalizer_version='1', scope_fingerprint='a'*64, policy_fingerprint='b'*64, history_fingerprint='c'*64, authorization_refs=[], effective_scope_fingerprint='d'*64, fetched_at='2026-01-01T00:00:00Z', evidence=[], facts=[])
    envelope['payload_digest'] = ledger.research_payload_digest(envelope)
    ledger.complete_research_call(graph_run_id='g', claim=claim, payload_digest=envelope['payload_digest'])
    marker_committed = threading.Barrier(2)
    release_delete = threading.Event()
    attempted = threading.Event()
    original_marker = ledger.mark_session_deleting
    def pause_after_marker(session_id):
        original_marker(session_id)
        marker_committed.wait(timeout=5)
        assert release_delete.wait(5)
    monkeypatch.setattr(ledger, "mark_session_deleting", pause_after_marker)
    outcome = []
    def finalize():
        marker_committed.wait(timeout=5)
        attempted.set()
        try:
            with assembly.active_session(sid):
                ledger.store_versioned_research_binding(envelope)
        except ValueError as exc:
            outcome.append(str(exc))
    thread = threading.Thread(target=finalize)
    thread.start()
    deletion = threading.Thread(target=assembly.deletion.delete, args=(sid,))
    deletion.start()
    assert attempted.wait(5)
    assert thread.is_alive() and not outcome
    release_delete.set()
    deletion.join(timeout=5)
    assert not deletion.is_alive()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert outcome == ['session_deleting']
    assert conn.execute('SELECT count(*) FROM research_versioned_bindings').fetchone() == (0,)
    with pytest.raises(ValueError, match='session_deleting'):
        with assembly.active_session(sid):
            ledger.load_versioned_research_binding(session_id=sid, research_run_id='r', graph_run_id='g', call_id=claim.call_id)
    conn.close()


@pytest.mark.parametrize('failure', ['after_marker', 'after_evidence', 'after_session'])
def test_assembly_recovery_windows_preserve_legacy(tmp_path, monkeypatch, failure):
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    untouched = store.create_session()['id']
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    call = SourceCall('synthetic', 'web_search', 'web', {})
    claim = ledger.reserve_research_call(session_id=sid, research_run_id='r', graph_run_id='g', scope={}, call=call, limits={'total': 1, 'web': 1}, adapter_id='fixed', adapter_version='1', normalizer_version='1')
    envelope = dict(schema_version=1, session_id=sid, research_run_id='r', graph_run_id='g', call_id=claim.call_id, call_key=claim.key, adapter_id='fixed', adapter_version='1', normalizer_version='1', scope_fingerprint='a'*64, policy_fingerprint='b'*64, history_fingerprint='c'*64, authorization_refs=[], effective_scope_fingerprint='d'*64, fetched_at='2026-01-01T00:00:00Z', evidence=[], facts=[])
    envelope['payload_digest'] = ledger.research_payload_digest(envelope)
    ledger.complete_research_call(graph_run_id='g', claim=claim, payload_digest=envelope['payload_digest'])
    assembly = ResearchSourceAssembly(store, ledger)
    with assembly.active_session(sid):
        ledger.store_versioned_research_binding(envelope)
    legacy = ledger.claim(run_id='legacy', scope={}, call=call, limits={'total': 1, 'web': 1})
    before = conn.execute("SELECT * FROM agent_source_call_ledger WHERE run_id='legacy'").fetchall()
    assert legacy.disposition == 'reserved'
    if failure == 'after_marker':
        target, name = ledger, 'delete_versioned_research_bindings'
    else:
        target, name = store, 'delete_research_session_projection'
    original = getattr(target, name)
    def fail(*args):
        if failure == 'after_session':
            original(*args)
        raise OSError('injected failure')
    monkeypatch.setattr(target, name, fail)
    with pytest.raises(OSError):
        assembly.deletion.delete(sid)
    assert ledger.is_session_deleting(sid)
    with pytest.raises(ValueError, match='session_deleting'):
        with assembly.active_session(sid):
            pass
    monkeypatch.setattr(target, name, original)
    conn.close()
    _recover_in_subprocess(tmp_path, sid)
    restarted_store = ChatStore(str(tmp_path / 'chat.json'))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    restarted_ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    assert restarted_store.get_session(sid) is None
    assert restarted_store.get_session(untouched) is not None
    assert restarted_ledger.is_session_deleting(sid)
    assert conn.execute('SELECT count(*) FROM research_versioned_bindings').fetchone() == (0,)
    assert conn.execute("SELECT * FROM agent_source_call_ledger WHERE run_id='legacy'").fetchall() == before
    conn.close()


def test_startup_recovers_marker_in_new_process(tmp_path):
    import os
    import subprocess
    import sys
    from webapp.chat_store import ChatStore
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    with store.lifecycle_lock():
        ledger.mark_session_deleting(sid)
    conn.close()
    script = '''
import sqlite3, sys, threading
from webapp.chat_store import ChatStore
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.research_source_deletion import ResearchSourceAssembly
store = ChatStore(sys.argv[1])
conn = sqlite3.connect(sys.argv[2])
ledger = SQLiteSourceCallLedger(conn, threading.RLock())
assembly = ResearchSourceAssembly(store, ledger)
assert store.get_session(sys.argv[3]) is None
assert ledger.is_session_deleting(sys.argv[3])
conn.close()
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path / 'chat.json'), str(tmp_path / 'ledger.sqlite'), sid], capture_output=True, text=True, env=os.environ.copy(), timeout=15)
    assert result.returncode == 0, result.stderr
    assert ChatStore(str(tmp_path / 'chat.json')).get_session(sid) is None


def test_assembly_lease_survives_gc_and_close(tmp_path):
    import gc
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly, ResearchSourceDeletionCoordinator
    store = ChatStore(str(tmp_path / 'chat.json'))
    store.create_session()
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    coordinator = assembly.deletion
    del assembly
    gc.collect()
    other = sqlite3.connect(tmp_path / 'ledger.sqlite')
    other_ledger = SQLiteSourceCallLedger(other, threading.RLock())
    with pytest.raises(ValueError, match='assembled'):
        ResearchSourceAssembly(ChatStore(store.path), other_ledger)
    coordinator.close()
    with pytest.raises(RuntimeError, match='closed'):
        coordinator.recover()
    with pytest.raises(ValueError, match='assembled'):
        ResearchSourceAssembly(ChatStore(store.path), other_ledger)
    with pytest.raises((TypeError, ValueError)):
        ResearchSourceDeletionCoordinator(store, ledger)
    other.close()
    conn.close()


def test_legacy_message_deletion_and_recovery(tmp_path):
    import json
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    path = tmp_path / 'chat.json'
    path.write_text(json.dumps({'schema_version': 2, 'sessions': [{'id': 'old', 'messages': [{'role': 'assistant', 'content': 'legacy'}]}]}))
    store = ChatStore(str(path))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    ledger.mark_session_deleting('old')
    assembly = ResearchSourceAssembly(store, ledger)
    assert store.get_session('old') is None
    assert ledger.is_session_deleting('old')
    assembly.close()
    conn.close()


def _recover_in_subprocess(tmp_path, sid):
    import subprocess, sys
    script = """
import sqlite3, sys, threading
from webapp.chat_store import ChatStore
from webapp.source_call_ledger import SQLiteSourceCallLedger, SourceCallClaim
from webapp.source_runtime import SourceCall
from webapp.research_source_deletion import ResearchSourceAssembly
store = ChatStore(sys.argv[1])
conn = sqlite3.connect(sys.argv[2])
ledger = SQLiteSourceCallLedger(conn, threading.RLock())
assembly = ResearchSourceAssembly(store, ledger)
sid = sys.argv[3]
assert ledger.is_session_deleting(sid)
assert store.get_session(sid) is None
call = SourceCall('synthetic', 'web_search', 'web', {})
def rejected(action):
    try:
        action()
    except ValueError as exc:
        assert 'session_deleting' in str(exc), exc
        return
    raise AssertionError('the persisted deletion marker did not block the operation')
rejected(lambda: ledger.reserve_research_call(session_id=sid, research_run_id='r', graph_run_id='restarted', scope={}, call=call, limits={'total': 1, 'web': 1}, adapter_id='fixed', adapter_version='1', normalizer_version='1'))
row = conn.execute('SELECT call_key, call_id, graph_run_id FROM research_source_reservations WHERE session_id=?', (sid,)).fetchone()
assert row is not None, 'no reservation survived for the restart assertion'
call_key, call_id, graph = row
rejected(lambda: ledger.complete_research_call(graph_run_id=graph, claim=SourceCallClaim('reserved', call_key, call_id), payload_digest='a' * 64))
envelope = dict(schema_version=1, session_id=sid, research_run_id='r', graph_run_id=graph, call_id=call_id, call_key=call_key, adapter_id='fixed', adapter_version='1', normalizer_version='1', scope_fingerprint='a'*64, policy_fingerprint='b'*64, history_fingerprint='c'*64, authorization_refs=[], effective_scope_fingerprint='d'*64, fetched_at='2026-01-01T00:00:00Z', evidence=[], facts=[])
envelope['payload_digest'] = ledger.research_payload_digest(envelope)
rejected(lambda: ledger.store_versioned_research_binding(envelope))
rejected(lambda: ledger.load_versioned_research_binding(session_id=sid, research_run_id='r', graph_run_id=graph, call_id=call_id))
assembly.deletion.recover()
"""
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path / 'chat.json'), str(tmp_path / 'ledger.sqlite'), sid], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('window', ['marker', 'evidence', 'session'])
def test_sigkill_committed_deletion_windows(tmp_path, window):
    import json, subprocess, sys
    from webapp.chat_store import ChatStore
    script = r'''
import json, sqlite3, sys, threading
from webapp.chat_store import ChatStore
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.source_runtime import SourceCall
from webapp.research_source_deletion import ResearchSourceAssembly
store = ChatStore(sys.argv[1]); sid = store.create_session()['id']; other = store.create_session()['id']
conn = sqlite3.connect(sys.argv[2]); ledger = SQLiteSourceCallLedger(conn, threading.RLock()); ledger.setup()
call = SourceCall('synthetic', 'web_search', 'web', {})
claim = ledger.reserve_research_call(session_id=sid, research_run_id='r', graph_run_id='g', scope={}, call=call, limits={'total': 1, 'web': 1}, adapter_id='fixed', adapter_version='1', normalizer_version='1')
envelope = dict(schema_version=1, session_id=sid, research_run_id='r', graph_run_id='g', call_id=claim.call_id, call_key=claim.key, adapter_id='fixed', adapter_version='1', normalizer_version='1', scope_fingerprint='a'*64, policy_fingerprint='b'*64, history_fingerprint='c'*64, authorization_refs=[], effective_scope_fingerprint='d'*64, fetched_at='2026-01-01T00:00:00Z', evidence=[], facts=[])
envelope['payload_digest'] = ledger.research_payload_digest(envelope)
ledger.complete_research_call(graph_run_id='g', claim=claim, payload_digest=envelope['payload_digest']); ledger.store_versioned_research_binding(envelope)
ledger.claim(run_id='legacy', scope={}, call=call, limits={'total': 1, 'web': 1})
assembly = ResearchSourceAssembly(store, ledger)
target, name = {'marker': (ledger, 'mark_session_deleting'), 'evidence': (ledger, 'delete_versioned_research_bindings'), 'session': (store, 'delete_research_session_projection')}[sys.argv[3]]
original = getattr(target, name)
def checkpoint(*args):
    original(*args)
    print(json.dumps({'sid': sid, 'other': other}), flush=True)
    sys.stdin.read(1)
setattr(target, name, checkpoint)
assembly.deletion.delete(sid)
'''
    proc = subprocess.Popen([sys.executable, '-c', script, str(tmp_path / 'chat.json'), str(tmp_path / 'ledger.sqlite'), window], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        import select
        if not select.select([proc.stdout], [], [], 15)[0]:
            proc.kill()
            proc.wait(timeout=10)
            raise AssertionError(f'child did not reach the {window} checkpoint: {proc.stderr.read()}')
        line = proc.stdout.readline()
        if not line:
            proc.kill()
            proc.wait(timeout=10)
            raise AssertionError(f'child exited before the {window} checkpoint: {proc.stderr.read()}')
        ids = json.loads(line)
        proc.kill()
        assert proc.wait(timeout=10) < 0
    finally:
        if proc.poll() is None:
            proc.kill(); proc.wait(timeout=10)
        proc.stdin.close(); proc.stdout.close(); proc.stderr.close()
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    assert ledger.is_session_deleting(ids['sid'])
    call = SourceCall('synthetic', 'web_search', 'web', {})
    with pytest.raises(ValueError, match='session_deleting'):
        ledger.reserve_research_call(session_id=ids['sid'], research_run_id='r', graph_run_id='new', scope={}, call=call, limits={'total': 1, 'web': 1}, adapter_id='fixed', adapter_version='1', normalizer_version='1')
    legacy = conn.execute("SELECT * FROM agent_source_call_ledger WHERE run_id='legacy'").fetchall()
    assert legacy
    assert conn.execute('SELECT count(*) FROM research_versioned_bindings').fetchone()[0] == (1 if window == 'marker' else 0)
    assert (ChatStore(str(tmp_path / 'chat.json')).get_session(ids['sid']) is None) == (window == 'session')
    conn.close()
    _recover_in_subprocess(tmp_path, ids['sid'])
    store = ChatStore(str(tmp_path / 'chat.json'))
    assert store.get_session(ids['sid']) is None
    assert store.get_session(ids['other']) is not None
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    assert conn.execute('SELECT count(*) FROM research_versioned_bindings').fetchone() == (0,)
    assert conn.execute("SELECT * FROM agent_source_call_ledger WHERE run_id='legacy'").fetchall() == legacy
    conn.close()


def test_assembly_rejects_file_aliases_and_closed_operations(tmp_path):
    import os
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock()); ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    os.link(store.path, tmp_path / 'alias.json')
    other_conn = sqlite3.connect(tmp_path / 'other.sqlite')
    other = SQLiteSourceCallLedger(other_conn, threading.RLock()); other.setup()
    with pytest.raises(ValueError, match='assembled'):
        ResearchSourceAssembly(ChatStore(str(tmp_path / 'alias.json')), other)
    assembly.close()
    with pytest.raises(RuntimeError, match='closed'):
        assembly.deletion.delete(sid)
    with pytest.raises(RuntimeError, match='closed'):
        with assembly.active_session(sid):
            pass
    with pytest.raises(RuntimeError, match='closed'):
        assembly.require_store(store)
    conn.close(); other_conn.close()


def test_legacy_delete_rejects_external_message_change(tmp_path):
    import json
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    path = tmp_path / 'chat.json'
    doc = {'schema_version': 2, 'sessions': [{'id': 'old', 'messages': [{'role': 'assistant', 'content': 'legacy'}]}]}
    path.write_text(json.dumps(doc))
    store = ChatStore(str(path))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock()); ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    doc['sessions'][0]['messages'][0]['content'] = 'changed externally'
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match='safely delete'):
        assembly.deletion.delete('old')
    assert ledger.is_session_deleting('old')
    assert json.loads(path.read_text()) == doc
    assembly.close(); conn.close()


def test_legacy_message_delete_without_restart(tmp_path):
    import json
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    path = tmp_path / 'chat.json'
    path.write_text(json.dumps({'schema_version': 2, 'sessions': [{'id': 'old', 'messages': [{'role': 'assistant', 'content': 'legacy'}]}]}))
    store = ChatStore(str(path))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock()); ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    assembly.deletion.delete('old')
    assert store.get_session('old') is None
    assembly.close(); conn.close()


def _seed_research_binding(ledger, sid, *, graph_run_id='g', research_run_id='r'):
    call = SourceCall('synthetic', 'web_search', 'web', {})
    claim = ledger.reserve_research_call(session_id=sid, research_run_id=research_run_id, graph_run_id=graph_run_id, scope={}, call=call, limits={'total': 1, 'web': 1}, adapter_id='fixed', adapter_version='1', normalizer_version='1')
    envelope = dict(schema_version=1, session_id=sid, research_run_id=research_run_id, graph_run_id=graph_run_id, call_id=claim.call_id, call_key=claim.key, adapter_id='fixed', adapter_version='1', normalizer_version='1', scope_fingerprint='a'*64, policy_fingerprint='b'*64, history_fingerprint='c'*64, authorization_refs=[], effective_scope_fingerprint='d'*64, fetched_at='2026-01-01T00:00:00Z', evidence=[], facts=[])
    envelope['payload_digest'] = ledger.research_payload_digest(envelope)
    ledger.complete_research_call(graph_run_id=graph_run_id, claim=claim, payload_digest=envelope['payload_digest'])
    ledger.store_versioned_research_binding(envelope)
    return claim, envelope


@pytest.mark.parametrize('shape', [
    'non_mapping_supplements',
    'corrupt_lease_container',
    'partial_run_records',
    'non_mapping_cancellations',
])
def test_damaged_containers_are_not_overwritten_during_recovery(tmp_path, shape):
    """Current main requires damaged or ambiguous containers to fail closed."""
    import json
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    doc = {
        'schema_version': 2,
        'sessions': [
            {'id': 's', 'messages': [{'role': 'assistant', 'content': 'legacy'}]},
            {'id': 'keep', 'messages': []},
        ],
    }
    if shape == 'non_mapping_supplements':
        doc['supplements'] = [{'id': 'sup-1', 'session_id': 's'}]
    elif shape == 'corrupt_lease_container':
        doc['graph_run_leases'] = []
    elif shape == 'partial_run_records':
        doc['research_runs'] = {'partial': {'session_id': 's'}, 'kept': {'session_id': 'keep', 'run': {}}}
    elif shape == 'partial_context_records':
        doc['graph_run_contexts'] = {
            'partial': {'session_id': 's'},
            'kept': {'session_id': 'keep', 'research_run_id': 'r', 'context': {}},
        }
    else:
        doc['research_cancellations'] = [{'session_id': 's'}]
    path = tmp_path / 'chat.json'
    path.write_text(json.dumps(doc))
    store = ChatStore(str(path))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    _seed_research_binding(ledger, 's')
    ledger.mark_session_deleting('s')
    from webapp.chat_store import ChatStoreReadOnlyError
    before = path.read_bytes()
    with pytest.raises((ChatStoreReadOnlyError, ValueError)):
        ResearchSourceAssembly(store, ledger)
    assert path.read_bytes() == before
    assert store.get_session('keep') is not None
    assert ledger.is_session_deleting('s')
    conn.close()


def test_poisoned_unknown_top_level_key_blocks_deletion_until_repaired(tmp_path):
    """An unintended top-level key is refused, and a failed assembly stays retryable."""
    import json
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    path = tmp_path / 'chat.json'
    doc = {'schema_version': 2, 'sessions': [{'id': 's', 'messages': []}], 'future_index': {'stale': True}}
    path.write_text(json.dumps(doc))
    store = ChatStore(str(path))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    ledger.mark_session_deleting('s')
    with pytest.raises(ValueError, match='safely delete'):
        ResearchSourceAssembly(store, ledger)
    assert ledger.is_session_deleting('s')
    assert json.loads(path.read_text()) == doc
    repaired = {'schema_version': 2, 'sessions': [{'id': 's', 'messages': []}]}
    path.write_text(json.dumps(repaired))
    ResearchSourceAssembly(ChatStore(str(path)), ledger)
    assert json.loads(path.read_text())['sessions'] == []
    conn.close()


def test_coordinated_delete_cleans_projections_and_runs_hooks(tmp_path):
    import json
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    path = tmp_path / 'chat.json'
    path.write_text(json.dumps({
        'schema_version': 2,
        'sessions': [{'id': 's', 'messages': []}, {'id': 'keep', 'messages': []}],
        'supplements': {'sup-s': {'id': 'sup-s', 'session_id': 's'}, 'sup-keep': {'id': 'sup-keep', 'session_id': 'keep'}},
        'research_runs': {'run-s': {'session_id': 's', 'run': {}}, 'run-keep': {'session_id': 'keep', 'run': {}}},
        'graph_run_contexts': {
            'graph-s': {'session_id': 's', 'research_run_id': 'run-s', 'context': {}},
            'graph-keep': {'session_id': 'keep', 'research_run_id': 'run-keep', 'context': {}},
        },
        'graph_run_leases': {'graph-s': {'session_id': 's'}, 'graph-keep': {'session_id': 'keep'}},
        'research_cancellations': {
            'graph-s': {'session_id': 's', 'research_run_id': 'run-s'},
            'graph-keep': {'session_id': 'keep', 'research_run_id': 'run-keep'},
        },
    }))
    store = ChatStore(str(path))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    seen = []
    store.add_session_delete_hook(seen.append)
    store.add_session_delete_hook(lambda _: (_ for _ in ()).throw(RuntimeError('hook failed')))
    ledger.mark_session_deleting('s')
    ResearchSourceAssembly(store, ledger)
    durable = json.loads(path.read_text())
    assert [session['id'] for session in durable['sessions']] == ['keep']
    assert durable['supplements'] == {'sup-keep': {'id': 'sup-keep', 'session_id': 'keep'}}
    assert durable['research_runs'] == {'run-keep': {'session_id': 'keep', 'run': {}}}
    assert durable['graph_run_contexts'] == {'graph-keep': {'session_id': 'keep', 'research_run_id': 'run-keep', 'context': {}}}
    assert durable['graph_run_leases'] == {'graph-keep': {'session_id': 'keep'}}
    assert durable['research_cancellations'] == {'graph-keep': {'session_id': 'keep', 'research_run_id': 'run-keep'}}
    assert seen == ['s']
    conn.close()


def test_post_assembly_hardlink_does_not_block_delete(tmp_path):
    import os
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock()); ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    os.link(store.path, tmp_path / 'backup.json')
    assembly.deletion.delete(sid)
    assert store.get_session(sid) is None
    conn.close()


@pytest.mark.parametrize('tamper', ['tracked_field', 'tolerated_field'])
def test_delete_rejects_external_edit_of_tolerated_container(tmp_path, tamper):
    """Raw snapshots keep real outside edits visible even where loading ignores them."""
    import json
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    path = tmp_path / 'chat.json'
    doc = {
        'schema_version': 2,
        'sessions': [{'id': 's', 'messages': []}],
        'supplements': {'sup': {'id': 'sup', 'session_id': 'keep'}},
        'graph_run_leases': [{'stale': 1}],
    }
    path.write_text(json.dumps(doc))
    store = ChatStore(str(path))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    if tamper == 'tracked_field':
        doc['supplements']['sup']['session_id'] = 's'
    else:
        doc['graph_run_leases'] = [{'stale': 2}]
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match='safely delete'):
        assembly.deletion.delete('s')
    assert json.loads(path.read_text()) == doc
    assembly.close()
    conn.close()


def test_delete_tolerates_legacy_document_without_schema_version(tmp_path):
    """A file `_load` accepts without a version field stays deletable (old-data compatibility)."""
    import json
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    path = tmp_path / 'chat.json'
    path.write_text(json.dumps({'sessions': [{'id': 'old', 'messages': [{'role': 'assistant', 'content': 'legacy'}]}]}))
    store = ChatStore(str(path))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    _seed_research_binding(ledger, 'old')
    ledger.mark_session_deleting('old')
    ResearchSourceAssembly(store, ledger)
    assert store.get_session('old') is None
    assert json.loads(path.read_text())['schema_version'] == 2
    conn.close()
    _recover_in_subprocess(tmp_path, 'old')


@pytest.mark.parametrize('version', [3, '2', None])
def test_delete_rejects_unsupported_document_version(tmp_path, version):
    """Only the legacy missing version is tolerated; unknown versions stay refused."""
    import json
    from webapp.chat_store import ChatStore
    from webapp.research_source_deletion import ResearchSourceAssembly
    path = tmp_path / 'chat.json'
    doc = {'schema_version': version, 'sessions': [{'id': 'old', 'messages': []}]}
    path.write_text(json.dumps(doc))
    store = ChatStore(str(path))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    ledger.mark_session_deleting('old')
    from webapp.chat_store import ChatStoreReadOnlyError
    with pytest.raises((ValueError, ChatStoreReadOnlyError)):
        ResearchSourceAssembly(store, ledger)
    assert json.loads(path.read_text()) == doc
    assert ledger.is_session_deleting('old')
    conn.close()
