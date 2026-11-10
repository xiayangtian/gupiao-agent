import os
import sqlite3
import subprocess
import sys
import threading
from webapp.chat_store import ChatStore
from webapp.source_call_ledger import SQLiteSourceCallLedger


def test_marker_survives_process_exit_and_startup_recovery(tmp_path):
    chat = str(tmp_path / 'chat.json')
    dbpath = str(tmp_path / 'ledger.sqlite')
    store = ChatStore(chat)
    sid = store.create_session()['id']
    conn = sqlite3.connect(dbpath)
    ledger = SQLiteSourceCallLedger(conn, threading.RLock())
    ledger.setup()
    ledger.mark_session_deleting(sid)
    conn.close()
    script = '''import os,sqlite3,sys,threading
from webapp.chat_store import ChatStore
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.research_source_deletion import ResearchSourceAssembly
store=ChatStore(sys.argv[1]); con=sqlite3.connect(sys.argv[2]); ledger=SQLiteSourceCallLedger(con,threading.RLock())
assembly=ResearchSourceAssembly(store,ledger)
assert store.get_session(sys.argv[3]) is None
assert ledger.is_session_deleting(sys.argv[3])
os._exit(0)
'''
    proc = subprocess.run([sys.executable, '-c', script, chat, dbpath, sid], capture_output=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    assert ChatStore(chat).get_session(sid) is None
    with sqlite3.connect(dbpath) as conn:
        assert SQLiteSourceCallLedger(conn, threading.RLock()).is_session_deleting(sid)
