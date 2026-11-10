"""Durable dispatch permissions are storage guards, not authorization."""
import sqlite3
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.source_runtime import SourceCall


def ledger(path):
    db = sqlite3.connect(path, timeout=10)
    result = SQLiteSourceCallLedger(db, threading.RLock())
    result.setup()
    return result, db


def reserve(store):
    return store.reserve_research_call(session_id='s', research_run_id='r', graph_run_id='g',
        scope={}, call=SourceCall('deepseek', 'web.deepseek.search.v1', 'web', {'query': 'secret'}),
        limits={'total': 10, 'web': 10, 'market': 10}, adapter_id='web.deepseek.search.v1',
        adapter_version='1', normalizer_version='1')


def consume(store, claim, **overrides):
    args = dict(session_id='s', research_run_id='r', graph_run_id='g', claim=claim)
    args.update(overrides)
    method = getattr(store, 'consume_research_dispatch_permission', None)
    return method(**args) if method else False


def test_only_one_winner_across_connections(tmp_path):
    path = tmp_path / 'ledger'; store, db = ledger(path); claim = reserve(store)
    barrier = threading.Barrier(8)
    def attempt(_):
        other, connection = ledger(path)
        try:
            barrier.wait(timeout=10)
            return consume(other, claim)
        finally:
            connection.close()
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(attempt, range(8))) == 1
    assert not consume(store, claim)
    assert db.execute('select status from agent_source_call_ledger').fetchall() == [('started',)]
    assert store.usage('g')['total'] == 1
    db.close()


@pytest.mark.parametrize('identity', [dict(session_id='other'), dict(research_run_id='other'), dict(graph_run_id='other')])
def test_wrong_identity_cannot_consume(tmp_path, identity):
    store, db = ledger(tmp_path / 'ledger'); claim = reserve(store)
    assert not consume(store, claim, **identity)
    assert consume(store, claim)
    db.close()


def test_completed_and_deleted_are_not_dispatchable(tmp_path):
    store, db = ledger(tmp_path / 'ledger'); claim = reserve(store)
    db.execute("update agent_source_call_ledger set status='success'"); db.commit()
    assert not consume(store, claim)
    db.execute("update agent_source_call_ledger set status='started'"); db.commit()
    store.mark_session_deleting('s')
    assert not consume(store, claim)
    db.close()


def test_process_exit_after_consumption_does_not_restore_permission(tmp_path):
    path = tmp_path / 'ledger'; store, db = ledger(path); claim = reserve(store)
    program = '''import os, sqlite3, sys, threading\nfrom webapp.source_call_ledger import SQLiteSourceCallLedger, SourceCallClaim\ndb=sqlite3.connect(sys.argv[1]); ledger=SQLiteSourceCallLedger(db, threading.RLock())\nassert ledger.consume_research_dispatch_permission(session_id='s', research_run_id='r', graph_run_id='g', claim=SourceCallClaim('reserved', sys.argv[2], sys.argv[3]))\nos._exit(0)\n'''
    import sys
    proc = subprocess.run([sys.executable, '-c', program, str(path), claim.key, claim.call_id], capture_output=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    assert not consume(store, claim)
    assert db.execute('select status from agent_source_call_ledger').fetchone() == ('started',)
    db.close()


def test_legacy_started_reservation_does_not_gain_permission_on_setup(tmp_path):
    path = tmp_path / 'ledger'; store, db = ledger(path); claim = reserve(store)
    db.execute('DROP TABLE research_deepseek_dispatch_permissions'); db.commit()
    store.setup()
    assert not consume(store, claim)
    assert db.execute('select status from agent_source_call_ledger').fetchone() == ('started',)
    db.close()


def test_forged_claim_cannot_consume_another_call(tmp_path):
    from dataclasses import replace
    store, db = ledger(tmp_path / 'ledger'); claim = reserve(store)
    assert not consume(store, replace(claim, call_id='other'))
    assert not consume(store, replace(claim, key='other'))
    assert not consume(store, replace(claim, disposition='unknown'))
    assert consume(store, claim)
    db.close()
