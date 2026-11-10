"""Offline state-machine tests; these do not authenticate a real adapter."""
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from webapp.research_deepseek_transaction import _ResearchDeepSeekTransaction, _QuotaFailure
from webapp.search_usage_store import SearchUsageStore
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.source_runtime import SourceCall
from tests.unit.research_deepseek_isolation import block_network, clean_environment, CHILD_NETWORK_GUARD


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    block_network(monkeypatch)


def started(path, name='one'):
    connection = sqlite3.connect(path)
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    ledger.setup()
    claim = ledger.reserve_research_call(session_id='s', research_run_id='r', graph_run_id='g',
        scope={}, call=SourceCall('deepseek', 'web.deepseek.search.v1', 'web', {'query': name}),
        limits={'total': 10, 'web': 10, 'market': 10}, adapter_id='web.deepseek.search.v1',
        adapter_version='1', normalizer_version='1')
    connection.close()
    return claim


def test_unsent_release_and_after_dispatch_unknown(tmp_path):
    store = SearchUsageStore(str(tmp_path / 'usage'), 1)
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger'), store)
    tx.reserve(); tx.known_unsent()
    assert store.usage_for_month()['in_flight'] == 0
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger', 'two'), store)
    tx.reserve(); tx.dispatched()
    with pytest.raises(_QuotaFailure): tx.known_unsent()
    assert store.usage_for_month()['in_flight'] == 1


def test_nonempty_raw_settles_before_projection_failure(tmp_path):
    store = SearchUsageStore(str(tmp_path / 'usage'), 1)
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger'), store)
    tx.reserve(); tx.dispatched(); tx.observe_valid_results([{'bad': 'projection'}])
    with pytest.raises(ValueError): raise ValueError('projection failed')
    assert store.usage_for_month()['successful'] == 1
    with pytest.raises(_QuotaFailure): tx.known_unsent()


def test_settlement_failure_retains_slot_and_fixed_error(tmp_path):
    path = str(tmp_path / 'usage'); store = SearchUsageStore(path, 1)
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger'), store)
    tx.reserve(); tx.dispatched()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TRIGGER fail BEFORE DELETE ON deepseek_search_reservations BEGIN SELECT RAISE(ABORT, 'secret'); END")
    with pytest.raises(_QuotaFailure, match='^quota_unavailable$'):
        tx.observe_valid_results([1])
    with pytest.raises(_QuotaFailure): tx.observe_valid_results([1])
    assert store.usage_for_month()['in_flight'] == 1


def test_clock_failure_fixed_and_started_remains(tmp_path):
    def broken(): raise RuntimeError('secret')
    store = SearchUsageStore(str(tmp_path / 'usage'), 1, clock=broken)
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger'), store)
    with pytest.raises(_QuotaFailure, match='^quota_unavailable$'): tx.reserve()
    with sqlite3.connect(tmp_path / 'ledger') as db:
        assert db.execute('select status from agent_source_call_ledger').fetchall() == [('started',)]


def test_same_pool_concurrent_and_ordinary_limit(tmp_path):
    claims = [started(tmp_path / 'ledger', str(i)) for i in range(2)]
    path = str(tmp_path / 'usage'); barrier = threading.Barrier(2)
    def run(claim):
        tx = _ResearchDeepSeekTransaction(claim, SearchUsageStore(path, 1))
        barrier.wait()
        try: tx.reserve(); return True
        except _QuotaFailure: return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(run, claims)) == 1
    assert SearchUsageStore(path).reserve_deepseek_slot()


def test_process_exit_retains_month_slot_only(tmp_path):
    # This is a quota persistence test, not proof of broker dispatch provenance.
    program = CHILD_NETWORK_GUARD + '''
import os, sqlite3, sys, threading
from webapp.research_deepseek_transaction import _ResearchDeepSeekTransaction
from webapp.search_usage_store import SearchUsageStore
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.source_runtime import SourceCall
db = sqlite3.connect(sys.argv[2])
ledger = SQLiteSourceCallLedger(db, threading.RLock()); ledger.setup()
claim = ledger.reserve_research_call(session_id="s", research_run_id="r", graph_run_id="g",
    scope={}, call=SourceCall("deepseek", "web.deepseek.search.v1", "web", {"query": "one"}),
    limits={"total": 10, "web": 10, "market": 10}, adapter_id="web.deepseek.search.v1",
    adapter_version="1", normalizer_version="1")
assert claim.disposition == "reserved"
assert db.execute("select call_key, call_id from research_source_reservations").fetchone() == (claim.key, claim.call_id)
t = _ResearchDeepSeekTransaction(claim, SearchUsageStore(sys.argv[1], 1))
t.reserve(); t.dispatched(); os._exit(0)
'''
    path = str(tmp_path / 'usage')
    proc = subprocess.run([sys.executable, '-c', program, path, str(tmp_path / 'ledger')],
                          env=clean_environment(), capture_output=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    assert SearchUsageStore(path, 1).usage_for_month()['in_flight'] == 1


def test_empty_or_invalid_results_remain_unknown(tmp_path):
    store = SearchUsageStore(str(tmp_path / 'usage'), 1)
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger'), store)
    tx.reserve(); tx.dispatched()
    for value in ([], None, {'results': [1]}):
        with pytest.raises(_QuotaFailure): tx.observe_valid_results(value)
    assert store.usage_for_month()['in_flight'] == 1


def test_month_reservation_failure_does_not_undo_started(tmp_path):
    path = str(tmp_path / 'usage'); store = SearchUsageStore(path, 1)
    assert store.reserve_deepseek_slot()
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger'), store)
    with pytest.raises(_QuotaFailure): tx.reserve()
    with pytest.raises(_QuotaFailure): tx.dispatched()
    with sqlite3.connect(tmp_path / 'ledger') as db:
        assert db.execute('select status from agent_source_call_ledger').fetchall() == [('started',)]


def test_finish_exception_is_fixed_and_never_retried(tmp_path, monkeypatch):
    store = SearchUsageStore(str(tmp_path / 'usage'), 1)
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger'), store)
    tx.reserve(); tx.dispatched()
    def fail(*args, **kwargs): raise RuntimeError('secret-path-and-token')
    monkeypatch.setattr(store, 'finish_deepseek_slot', fail)
    with pytest.raises(_QuotaFailure, match='^quota_unavailable$') as error:
        tx.observe_valid_results([1])
    assert error.value.__cause__ is None
    with pytest.raises(_QuotaFailure): tx.observe_valid_results([1])
    assert store.usage_for_month()['in_flight'] == 1


def test_unsent_settlement_claim_blocks_dispatch_and_send(tmp_path, monkeypatch):
    store = SearchUsageStore(str(tmp_path / 'usage'), 1)
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger'), store)
    tx.reserve()
    entering_finish, resume_finish = threading.Event(), threading.Event()
    original_finish = tx._finish
    sends = []

    def paused_finish(success):
        entering_finish.set()
        assert resume_finish.wait(5)
        return original_finish(success)

    monkeypatch.setattr(tx, '_finish', paused_finish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        unsent = pool.submit(tx.known_unsent)
        try:
            assert entering_finish.wait(5)
            def dispatch_and_send():
                tx.dispatched()
                sends.append('sent')
            dispatch = pool.submit(dispatch_and_send)
            with pytest.raises(_QuotaFailure):
                dispatch.result(timeout=5)
        finally:
            resume_finish.set()
        unsent.result(timeout=5)
    assert sends == []
    assert store.usage_for_month()['in_flight'] == 0


def test_dispatch_winner_prevents_unsent_release(tmp_path):
    store = SearchUsageStore(str(tmp_path / 'usage'), 1)
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger'), store)
    tx.reserve()
    sent, continue_unsent = threading.Event(), threading.Event()
    sends = []

    def dispatch_and_send():
        tx.dispatched()
        sends.append('sent')
        sent.set()
        assert continue_unsent.wait(5)

    with ThreadPoolExecutor(max_workers=2) as pool:
        dispatch = pool.submit(dispatch_and_send)
        try:
            assert sent.wait(5)
            unsent = pool.submit(tx.known_unsent)
            with pytest.raises(_QuotaFailure):
                unsent.result(timeout=5)
        finally:
            continue_unsent.set()
        dispatch.result(timeout=5)
    assert sends == ['sent']
    assert store.usage_for_month()['in_flight'] == 1


def test_failed_unsent_settlement_cannot_dispatch_or_settle_twice(tmp_path, monkeypatch):
    store = SearchUsageStore(str(tmp_path / 'usage'), 1)
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger'), store)
    tx.reserve()
    entered, resume = threading.Event(), threading.Event()
    attempts, sends = [], []

    def fail_finish(*args, **kwargs):
        attempts.append(1)
        entered.set()
        assert resume.wait(5)
        raise RuntimeError('private failure')

    monkeypatch.setattr(store, 'finish_deepseek_slot', fail_finish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        unsent = pool.submit(tx.known_unsent)
        try:
            assert entered.wait(5)
            def dispatch_and_send():
                tx.dispatched()
                sends.append(1)
            with pytest.raises(_QuotaFailure):
                pool.submit(dispatch_and_send).result(timeout=5)
            with pytest.raises(_QuotaFailure):
                tx.known_unsent()
        finally:
            resume.set()
        with pytest.raises(_QuotaFailure, match='^quota_unavailable$'):
            unsent.result(timeout=5)
    with pytest.raises(_QuotaFailure):
        tx.known_unsent()
    assert attempts == [1]
    assert sends == []
    assert store.usage_for_month()['in_flight'] == 1
