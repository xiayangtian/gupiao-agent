import os
import sqlite3
import subprocess
import sys
import threading

import pytest

from webapp.research_model_ledger import ResearchModelLedger
from webapp.research_source_authority import ResearchSourceIdentity
from webapp.source_call_ledger import SQLiteSourceCallLedger


@pytest.mark.parametrize('mode', ['reserved', 'sent', 'completed'])
def test_model_reservation_process_killed_after_durable_transition(tmp_path, mode):
    path = tmp_path / 'ledger.sqlite3'
    code = '''
import os,signal,sqlite3,sys,threading
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.research_source_authority import ResearchSourceIdentity
from webapp.research_model_ledger import ResearchModelLedger
c=sqlite3.connect(sys.argv[1]); l=SQLiteSourceCallLedger(c,threading.RLock()); l.setup()
m=ResearchModelLedger(l); i=ResearchSourceIdentity('s','r','g')
claim=m.reserve(i,step_id='x',operation='synthesis.v1',input_digest='a'*64,max_calls=1)
if sys.argv[2] in ('sent','completed'):
 m.consume_send_permission(i,claim)
if sys.argv[2]=='completed':
 m.complete(i,claim,{'answer':'synthetic','analysis':{'schema_version':1,'claims':[],'open_gaps':[],'summary':''}})
os.kill(os.getpid(),signal.SIGKILL)
'''
    child = subprocess.run([sys.executable, '-c', code, str(path), mode], env=os.environ.copy())
    assert child.returncode != 0
    conn = sqlite3.connect(str(path)); ledger = SQLiteSourceCallLedger(conn, threading.RLock()); ledger.setup()
    model = ResearchModelLedger(ledger); ident = ResearchSourceIdentity('s', 'r', 'g')
    again = model.reserve(ident, step_id='x', operation='synthesis.v1', input_digest='a'*64, max_calls=1)
    assert again.disposition == ('cached' if mode == 'completed' else 'unknown')
    if mode == 'completed':
        assert model.restore(ident, again.call_id, input_digest='a'*64)['answer'] == 'synthetic'
    conn.close()
