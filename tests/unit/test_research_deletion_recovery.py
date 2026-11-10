import sqlite3
import threading
from unittest.mock import patch
import pytest
from webapp.chat_store import ChatStore
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.research_source_deletion import ResearchSourceAssembly


def test_recovery_retries_after_ledger_failure(tmp_path):
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    connection = sqlite3.connect(tmp_path / 'ledger.sqlite')
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    with patch.object(ledger, 'delete_versioned_research_bindings', side_effect=OSError('synthetic')):
        with pytest.raises(OSError):
            assembly.deletion.delete(sid)
    assert ledger.is_session_deleting(sid)
    assert store.get_session(sid)
    assembly.deletion.recover()
    assembly.deletion.recover()
    assert store.get_session(sid) is None
    assert ledger.is_session_deleting(sid)
    assembly.close()
    connection.close()
