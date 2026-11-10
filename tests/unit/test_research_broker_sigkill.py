"""Real-process crash windows over synthetic sources, never real provider traffic."""
import json
import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest


CHILD = r'''
import json,os,sqlite3,sys,threading,time
from pathlib import Path
from pytest import MonkeyPatch
from tests.unit.test_research_source_broker_call import build_rig, OPERATION
from webapp.chat_store import ChatStore
from webapp.research_source_authority import ResearchSourceIdentity
from webapp.research_source_broker import build_production_research_source_broker
from webapp.source_call_ledger import SQLiteSourceCallLedger
import webapp.research_source_adapters as adapters
p=Path(sys.argv[1]); phase=sys.argv[2]; mode=sys.argv[3]
mp=MonkeyPatch()
if mode=='first':
    rig=build_rig(p,mp)
    sid=rig.session_id
    (p/'identity.json').write_text(json.dumps({'session':sid}))
    def pause():
        print('READY',flush=True)
        while True: time.sleep(1)
    if phase in ('before_started','after_started'):
        original=rig.ledger.reserve_research_call
        def reserve(**kw):
            if phase=='before_started': pause()
            claim=original(**kw)
            if phase=='after_started': pause()
            return claim
        rig.ledger.reserve_research_call=reserve
    if phase=='inflight':
        def dispatch(query,count,depth,send_boundary):
            (p/'dispatch.log').open('a').write('send\n')
            pause()
        mp.setattr(adapters,'_tavily_rows',dispatch)
    if phase in ('after_completed','after_binding'):
        def dispatch(query,count,depth,send_boundary):
            (p/'dispatch.log').open('a').write('send\n')
            return [{'url':'https://example.test/a','title':'t','content':'c','published_date':'2026-01-01'}]
        mp.setattr(adapters,'_tavily_rows',dispatch)
        target='complete_research_call' if phase=='after_completed' else 'store_versioned_research_binding'
        original=getattr(rig.ledger,target)
        def wrapped(*a,**kw):
            result=original(*a,**kw); pause(); return result
        setattr(rig.ledger,target,wrapped)
    rig.broker.call(rig.identity,OPERATION,{'query':'合成'})
    raise AssertionError('did not pause')
else:
    sid=json.loads((p/'identity.json').read_text())['session']
    store=ChatStore(str(p/'chat.json')); con=sqlite3.connect(p/'ledger.sqlite')
    ledger=SQLiteSourceCallLedger(con,threading.RLock())
    broker=build_production_research_source_broker(store=store,ledger=ledger)
    identity=ResearchSourceIdentity(sid,'research','graph')
    def dispatch(query,count,depth,send_boundary):
        (p/'dispatch.log').open('a').write('send\n')
        return [{'url':'https://example.test/a','title':'t','content':'c','published_date':'2026-01-01'}]
    mp.setattr(adapters,'_tavily_rows',dispatch)
    try:
        if phase=='after_binding':
            call_id=con.execute('select call_id from research_source_reservations').fetchone()[0]
            broker.restore(identity,call_id)
        else:
            broker.call(identity,OPERATION,{'query':'合成'})
        print('SUCCESS')
    except ValueError as exc:
        print('DENIED:'+str(exc))
'''


@pytest.mark.parametrize('phase,expected_sends,expected_result', [
    ('before_started', 1, 'SUCCESS'),
    ('after_started', 0, 'DENIED:'),
    ('inflight', 1, 'DENIED:'),
    ('after_completed', 1, 'DENIED:'),
    ('after_binding', 1, 'SUCCESS'),
])
def test_killed_source_call_never_resends_unknown_outcome(tmp_path, phase, expected_sends, expected_result):
    args = [sys.executable, '-c', CHILD, str(tmp_path), phase]
    proc = subprocess.Popen(args + ['first'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        import selectors
        sel = selectors.DefaultSelector()
        sel.register(proc.stdout, selectors.EVENT_READ)
        assert sel.select(timeout=15), 'child did not reach crash window'
        assert proc.stdout.readline().strip() == 'READY'
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=10)
        assert proc.returncode == -signal.SIGKILL
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        proc.stdout.close()
        proc.stderr.close()
    restarted = subprocess.run(args + ['restart'], capture_output=True, text=True, timeout=15)
    assert restarted.returncode == 0, restarted.stderr
    assert restarted.stdout.startswith(expected_result), restarted.stdout
    log = tmp_path / 'dispatch.log'
    assert (len(log.read_text().splitlines()) if log.exists() else 0) == expected_sends
