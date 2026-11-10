import sqlite3
import threading
import pytest
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.source_runtime import SourceCall


def test_durable_marker_blocks_research_but_not_unrelated_calls(tmp_path):
    path = tmp_path / 'ledger.sqlite'
    first = sqlite3.connect(path)
    ledger = SQLiteSourceCallLedger(first, threading.RLock())
    ledger.setup()
    call = SourceCall('synthetic', 'web_search', 'web', {})
    def reserve(sid, graph):
        return ledger.reserve_research_call(session_id=sid, research_run_id='r', graph_run_id=graph, scope={}, call=call, limits={'total': 3, 'web': 3}, adapter_id='fixed', adapter_version='1', normalizer_version='1')
    pending = reserve('s', 'g')
    # Legacy arbitrary JSON is untrusted, but must still be erased on deletion.
    first.execute("INSERT INTO research_source_bindings VALUES ('s','r','old','c','{}')")
    first.execute("INSERT INTO research_source_bindings VALUES ('other','r','old-other','c','{}')")
    first.commit()
    second = sqlite3.connect(path)
    other = SQLiteSourceCallLedger(second, threading.RLock())
    other.mark_session_deleting('s')
    other.mark_session_deleting('s')
    second.close()
    assert ledger.is_session_deleting('s')
    ledger.delete_versioned_research_bindings('s')
    assert first.execute('SELECT session_id FROM research_source_bindings').fetchall() == [('other',)]
    assert reserve('other', 'other').disposition == 'reserved'
    with pytest.raises(ValueError, match='session_deleting'):
        reserve('s', 'new')
    with pytest.raises(ValueError, match='session_deleting'):
        ledger.complete_research_call(graph_run_id='g', claim=pending, payload_digest='a' * 64)
    assert ledger.claim(run_id='ordinary', scope={}, call=call, limits={'total': 1, 'web': 1}).disposition == 'reserved'
    first.close()
    with sqlite3.connect(path) as conn:
        assert SQLiteSourceCallLedger(conn, threading.RLock()).is_session_deleting('s')
