import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from pytest import MonkeyPatch

from webapp.chat_store import ChatStore
from webapp.research_model_broker import _build_test_model_broker
from webapp.research_source_authority import ResearchSourceIdentity
from webapp.research_source_broker import build_production_research_source_broker
from webapp.research_source_deletion import ResearchSourceAssembly
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.agent_graph.research_graph import build_research_graph


@pytest.mark.parametrize('crash_step', ['web', 'answer', 'terminal'])
def test_graph_sigkill_before_projection_recovers_without_resending(tmp_path, crash_step):
    script = '''
import json,os,signal,sys
from pathlib import Path
from pytest import MonkeyPatch
from langgraph.checkpoint.sqlite import SqliteSaver
from tests.unit.test_research_model_broker import rig
from webapp.research_model_broker import _build_test_model_broker
from webapp.agent_graph.research_graph import build_research_graph,initial_research_cursor
root=Path(sys.argv[1]); mp=MonkeyPatch(); r=rig(root,mp,graph_plan=True,preload_source=False)
(root/'sid').write_text(r.identity.session_id)
def model(_):
 with (root/'sends').open('a') as f: f.write('model\\n'); f.flush(); os.fsync(f.fileno())
 return json.dumps({'answer':'PRIVATE_SYNTHETIC_GRAPH_RESULT','analysis':{'schema_version':1,'claims':[],'open_gaps':['限制'],'summary':''}})
def source(q,n,d,send_boundary):
 with send_boundary():
  with (root/'sends').open('a') as f: f.write('source\\n'); f.flush(); os.fsync(f.fileno())
  return [{'url':'https://example.test/a','title':'合成','content':'合成来源','published_date':'2026-01-01'}]
mp.setattr('webapp.research_source_adapters._tavily_rows',source)
mb=_build_test_model_broker(r.store,r.ledger,r.broker,model)
old=r.store.save_research_run
def kill_on(sid,run):
 if any(s.step_id==sys.argv[2] and s.status=='completed' for s in run.step_runs): os.kill(os.getpid(),signal.SIGKILL)
 return old(sid,run)
r.store.save_research_run=kill_on
with SqliteSaver.from_conn_string(str(root/'checkpoint.sqlite3')) as saver:
 g=build_research_graph(checkpointer=saver,store=r.store,source_broker=r.broker,model_broker=mb)
 g.invoke(initial_research_cursor(r.identity),{'configurable':{'thread_id':'research-graph'}})
 if sys.argv[2] == 'terminal': os.kill(os.getpid(),signal.SIGKILL)
'''
    child = subprocess.run([sys.executable, '-c', script, str(tmp_path), crash_step], env=os.environ.copy(), timeout=30)
    assert child.returncode == -signal.SIGKILL
    sid = (tmp_path / 'sid').read_text()
    store = ChatStore(str(tmp_path / 'chat.json'))
    conn = sqlite3.connect(str(tmp_path / 'ledger.sqlite3'), check_same_thread=False)
    ledger = SQLiteSourceCallLedger(conn, threading.RLock()); ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    broker = build_production_research_source_broker(store=store, ledger=ledger)
    patch = MonkeyPatch()
    def source(q,n,d,send_boundary):
        with send_boundary():
            with (tmp_path/'sends').open('a') as f: f.write('source\n')
            return [{'url':'https://example.test/a','title':'合成','content':'合成来源','published_date':'2026-01-01'}]
    patch.setattr('webapp.research_source_adapters._tavily_rows', source)
    def model(_):
        with (tmp_path/'sends').open('a') as f: f.write('model\n')
        return json.dumps({'answer':'合成答案','analysis':{'schema_version':1,'claims':[],'open_gaps':['限制'],'summary':''}})
    mb = _build_test_model_broker(store, ledger, broker, model)
    identity = ResearchSourceIdentity(sid, 'research', 'graph')
    with SqliteSaver.from_conn_string(str(tmp_path/'checkpoint.sqlite3')) as saver:
        graph = build_research_graph(checkpointer=saver, store=store, source_broker=broker, model_broker=mb)
        resumed = graph.resume(identity)
        assert resumed['phase'] == 'terminal'
        if crash_step == 'terminal':
            assert resumed['model_call_ids'] == []
            assert graph.resume(identity)['model_call_ids'] == []
    run = store.get_research_run(sid, 'research')
    assert run.status == 'partial'
    if crash_step == 'answer':
        assert next(step for step in run.step_runs if step.step_id == 'answer').error == 'model_result_unavailable'
    assert (tmp_path/'sends').read_text().splitlines() == ['source', 'model']
    for path in tmp_path.iterdir():
        if path.is_file() and path.name.startswith(('ledger.sqlite3', 'checkpoint.sqlite3', 'chat.json')):
            assert b'PRIVATE_SYNTHETIC_GRAPH_RESULT' not in path.read_bytes()
    assembly.close(); conn.close(); patch.undo()
