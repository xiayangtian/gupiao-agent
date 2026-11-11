import sqlite3
import threading
import pytest
from webapp.research_source_authority import ResearchSourceIdentity
from webapp.source_call_ledger import SQLiteSourceCallLedger


@pytest.fixture
def database(tmp_path):
    connection = sqlite3.connect(str(tmp_path / 'ledger.sqlite3'), check_same_thread=False)
    source = SQLiteSourceCallLedger(connection, threading.RLock())
    source.setup()
    yield source
    connection.close()


def payload():
    return {'answer': '合成答案', 'analysis': {'schema_version': 1, 'claims': [], 'open_gaps': [], 'summary': ''}}


def test_completed_model_output_never_persisted_and_restart_cannot_restore(database):
    from webapp.research_model_ledger import ResearchModelLedger
    model = ResearchModelLedger(database)
    ident = ResearchSourceIdentity('session1', 'research1', 'graph1')
    claim = model.reserve(ident, step_id='answer', operation='synthesis.v1', input_digest='a'*64, max_calls=4)
    assert model.consume_send_permission(ident, claim)
    result = payload(); result['answer'] = 'PRIVATE_SYNTHETIC_MODEL_OUTPUT_123'
    model.complete(ident, claim, result)
    assert model.restore(ident, claim.call_id, input_digest='a'*64) == result
    rows = database._connection.execute('SELECT * FROM research_model_results').fetchall()
    assert 'PRIVATE_SYNTHETIC_MODEL_OUTPUT_123' not in repr(rows)
    from pathlib import Path
    dbfile = Path(database._connection.execute('PRAGMA database_list').fetchone()[2])
    for path in (dbfile, Path(str(dbfile)+'-wal'), Path(str(dbfile)+'-journal')):
        if path.is_file():
            assert b'PRIVATE_SYNTHETIC_MODEL_OUTPUT_123' not in path.read_bytes()
    restarted = SQLiteSourceCallLedger(database._connection, database._lock)
    with pytest.raises(ValueError): ResearchModelLedger(restarted).restore(ident, claim.call_id, input_digest='a'*64)


def test_ephemeral_model_result_cache_is_bounded(database):
    from webapp.research_model_ledger import ResearchModelLedger
    model = ResearchModelLedger(database)
    ident = ResearchSourceIdentity('session1', 'research1', 'graph1')
    cache = database._ephemeral_model_results
    for index in range(128): cache[('other', 'other', str(index))] = '{}'
    claim = model.reserve(ident, step_id='answer', operation='synthesis.v1', input_digest='a'*64, max_calls=4)
    assert model.consume_send_permission(ident, claim)
    model.complete(ident, claim, payload())
    assert len(cache) == 128 and ('other', 'other', '0') not in cache


def test_legacy_model_result_schema_is_not_opened_or_deleted(database):
    from webapp.research_model_ledger import ResearchModelLedger
    ResearchModelLedger(database)
    database._connection.execute('DROP TABLE research_model_results')
    database._connection.execute('CREATE TABLE research_model_results(graph_run_id TEXT, call_id TEXT, payload TEXT, payload_digest TEXT)')
    database._connection.execute("INSERT INTO research_model_results VALUES ('g','c','synthetic legacy content','d')")
    database._connection.commit()
    with pytest.raises(ValueError, match='explicit handling'): ResearchModelLedger(database)
    assert database._connection.execute('SELECT payload FROM research_model_results').fetchone() == ('synthetic legacy content',)


def test_source_setup_does_not_create_model_tables(database):
    assert database._connection.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name LIKE 'research_model_%'").fetchone() == (0,)


def test_model_reservation_completed_result_restores_and_deletes(database):
    from webapp.research_model_ledger import ResearchModelLedger
    model = ResearchModelLedger(database)
    ident = ResearchSourceIdentity('session1', 'research1', 'graph1')
    claim = model.reserve(ident, step_id='step1', operation='synthesis.v1', input_digest='a'*64, max_calls=2)
    assert claim.disposition == 'reserved'
    assert model.reserve(ident, step_id='step1', operation='synthesis.v1', input_digest='a'*64, max_calls=2).disposition == 'unknown'
    with pytest.raises(ValueError):
        model.reserve(ident, step_id='step1', operation='synthesis.v1', input_digest='b'*64, max_calls=2)
    assert model.consume_send_permission(ident, claim) is True
    model.complete(ident, claim, payload())
    assert model.restore(ident, claim.call_id, input_digest='a'*64) == payload()
    with pytest.raises(ValueError): model.restore(ident, claim.call_id, input_digest='b'*64)
    database.mark_session_deleting('session1')
    database.delete_versioned_research_bindings('session1')
    with pytest.raises(ValueError): model.restore(ident, claim.call_id, input_digest='a'*64)
    assert database._ephemeral_model_results == {}
    assert database._connection.execute('SELECT count(*) FROM research_model_results').fetchone() == (0,)


def test_result_cannot_complete_before_send_permission_consumed(database):
    from webapp.research_model_ledger import ResearchModelLedger
    model = ResearchModelLedger(database)
    ident = ResearchSourceIdentity('session1', 'research1', 'graph1')
    claim = model.reserve(ident, step_id='a', operation='synthesis.v1', input_digest='a'*64, max_calls=1)
    with pytest.raises(ValueError): model.complete(ident, claim, payload())


def test_one_shot_permission_is_shared_across_concurrent_senders(database):
    from concurrent.futures import ThreadPoolExecutor
    from webapp.research_model_ledger import ResearchModelLedger
    model = ResearchModelLedger(database)
    ident = ResearchSourceIdentity('session1', 'research1', 'graph1')
    claim = model.reserve(ident, step_id='a', operation='synthesis.v1', input_digest='a'*64, max_calls=1)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: model.consume_send_permission(ident, claim), range(16)))
    assert results.count(True) == 1 and results.count(False) == 15


def test_concurrent_reservation_allocates_exactly_one_call(database):
    from concurrent.futures import ThreadPoolExecutor
    from webapp.research_model_ledger import ResearchModelLedger
    model = ResearchModelLedger(database)
    ident = ResearchSourceIdentity('session1', 'research1', 'graph1')
    def run(_):
        return model.reserve(ident, step_id='a', operation='synthesis.v1', input_digest='a'*64, max_calls=2)
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(run, range(16)))
    assert sum(c.disposition == 'reserved' for c in claims) == 1
    assert len({c.call_id for c in claims}) == 1
    assert sum(c.disposition == 'unknown' for c in claims) == 15


def test_success_without_result_is_not_cached(database):
    from webapp.research_model_ledger import ResearchModelLedger
    model = ResearchModelLedger(database)
    ident = ResearchSourceIdentity('session1', 'research1', 'graph1')
    model.reserve(ident, step_id='a', operation='synthesis.v1', input_digest='a'*64, max_calls=1)
    database._connection.execute("UPDATE research_model_reservations SET status='success'")
    database._connection.commit()
    with pytest.raises(ValueError):
        model.reserve(ident, step_id='a', operation='synthesis.v1', input_digest='a'*64, max_calls=1)


def test_concurrent_model_reservation_grants_only_one_send(database):
    from concurrent.futures import ThreadPoolExecutor
    from webapp.research_model_ledger import ResearchModelLedger
    model = ResearchModelLedger(database)
    ident = ResearchSourceIdentity('session1', 'research1', 'graph1')
    def reserve(_):
        return model.reserve(ident, step_id='answer', operation='synthesis.v1', input_digest='a'*64, max_calls=4)
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(reserve, range(8)))
    assert [claim.disposition for claim in claims].count('reserved') == 1
    assert [claim.disposition for claim in claims].count('unknown') == 7
    assert len({claim.call_id for claim in claims}) == 1


def test_model_total_budget_persists_after_four_distinct_reservations(database):
    from webapp.research_model_ledger import ResearchModelLedger
    model = ResearchModelLedger(database)
    ident = ResearchSourceIdentity('session1', 'research1', 'graph1')
    for index in range(4):
        assert model.reserve(ident, step_id=f'step{index}', operation='synthesis.v1', input_digest=f'{index:064x}', max_calls=4).disposition == 'reserved'
    reloaded = ResearchModelLedger(database)
    assert reloaded.reserve(ident, step_id='step4', operation='synthesis.v1', input_digest='f'*64, max_calls=4).disposition == 'budget_exhausted'


def test_model_budget_cannot_exceed_server_ceiling(database):
    from webapp.research_model_ledger import ResearchModelLedger
    model = ResearchModelLedger(database)
    ident = ResearchSourceIdentity('session1', 'research1', 'graph1')
    with pytest.raises(ValueError):
        model.reserve(ident, step_id='a', operation='synthesis.v1', input_digest='a'*64, max_calls=5)


def test_budget_and_invalid_result_are_fail_closed(database):
    from webapp.research_model_ledger import ResearchModelLedger
    model = ResearchModelLedger(database)
    ident = ResearchSourceIdentity('session1', 'research1', 'graph1')
    first = model.reserve(ident, step_id='a', operation='synthesis.v1', input_digest='a'*64, max_calls=1)
    assert model.reserve(ident, step_id='b', operation='synthesis.v1', input_digest='b'*64, max_calls=1).disposition == 'budget_exhausted'
    with pytest.raises(ValueError):
        model.reserve(ident, step_id='b', operation='synthesis.v1', input_digest='b'*64, max_calls=2)
    value = payload(); value['secret'] = 'do not save'
    with pytest.raises(ValueError): model.complete(ident, first, value)
    assert model.reserve(ident, step_id='a', operation='synthesis.v1', input_digest='a'*64, max_calls=1).disposition == 'unknown'
