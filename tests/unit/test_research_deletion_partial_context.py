import json
import sqlite3
import threading
from webapp.chat_store import ChatStore
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.research_source_deletion import ResearchSourceAssembly


def test_partial_context_with_known_owner_can_be_removed(tmp_path):
    path = tmp_path / 'chat.json'
    data = {'schema_version': 2, 'sessions': [{'id': 's', 'messages': []}, {'id': 'keep', 'messages': []}],
            'graph_run_contexts': {'partial': {'session_id': 's'},
                'kept': {'session_id': 'keep', 'research_run_id': 'r', 'context': {}}}}
    path.write_text(json.dumps(data))
    store = ChatStore(str(path))
    conn = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    ledger.mark_session_deleting('s')
    assembly = ResearchSourceAssembly(store, ledger)
    assert store.get_session('s') is None
    assert store.get_session('keep') is not None
    assert json.loads(path.read_text())['graph_run_contexts'] == {'kept': data['graph_run_contexts']['kept']}
    assembly.close()
    conn.close()
