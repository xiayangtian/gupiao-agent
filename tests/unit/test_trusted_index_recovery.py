"""Synthetic SQLite process crash and writer race checks."""
import os
import signal
import subprocess
import sys
import threading
import pytest

from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_index_models import ParentMismatch
from financial_report_fetcher.trusted_index_authority import IndexAuthority
from financial_report_fetcher.trusted_index_schema import upgrade_v1_to_v2
from tests.unit.trusted_index_fixtures import make_request

pytest_plugins=('tests.unit.trusted_index_fixtures',)


@pytest.mark.parametrize('point,expected',[('schema',1),('version',1),('after_commit',2)])
def test_migration_sigkill_atomic(v1_db,tmp_path,point,expected):
    backup=tmp_path/'backup.sqlite3'; marker=tmp_path/'marker'
    code=r'''
import os,signal,sqlite3,sys
from pathlib import Path
import financial_report_fetcher.trusted_index_schema as mod
original=sqlite3.connect
point=sys.argv[3]; marker=Path(sys.argv[4])
class Connection(sqlite3.Connection):
 def execute(self, sql, *args):
  result=super().execute(sql,*args)
  if point=='version' and sql=='PRAGMA user_version=2':
   marker.write_text('version'); os.kill(os.getpid(),signal.SIGKILL)
  if point=='after_commit' and sql=='COMMIT':
   marker.write_text('after_commit'); os.kill(os.getpid(),signal.SIGKILL)
  return result
def connect(*a,**kw):
 kw['factory']=Connection
 return original(*a,**kw)
mod.sqlite3.connect=connect
if point=='schema':
 def append(c):
  c.execute(mod.V2_STATEMENTS[0]); marker.write_text('schema'); os.kill(os.getpid(),signal.SIGKILL)
 mod.append_schema=append
mod.upgrade_v1_to_v2(Path(sys.argv[1]),backup_path=Path(sys.argv[2]))
'''
    child=subprocess.run([sys.executable,'-c',code,str(v1_db),str(backup),point,str(marker)],env=os.environ.copy(),timeout=15)
    assert child.returncode == -signal.SIGKILL and marker.read_text()==point
    with MetadataStore.open_readonly(v1_db) as store:
        assert store.connection.execute('PRAGMA user_version').fetchone()==(expected,)
    with MetadataStore.open_readonly(backup) as store:
        assert store.connection.execute('PRAGMA user_version').fetchone()==(1,)


@pytest.mark.parametrize('point,committed',[('insert',False),('after_commit',True)])
def test_publication_sigkill_exact_replay(v1_db,tmp_path,point,committed):
    upgrade_v1_to_v2(v1_db,backup_path=tmp_path/'backup.sqlite3')
    marker=tmp_path/'marker'
    code=r'''
import os,signal,sqlite3,sys
from pathlib import Path
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_index_authority import IndexAuthority
from tests.unit.trusted_index_fixtures import make_request
old=sqlite3.connect; point=sys.argv[2]; marker=Path(sys.argv[3])
class Connection(sqlite3.Connection):
 def execute(self, sql, *args):
  result=super().execute(sql,*args)
  if point=='insert' and sql.startswith('INSERT INTO d3_publications'):
   marker.write_text('insert'); os.kill(os.getpid(),signal.SIGKILL)
  if point=='after_commit' and sql=='COMMIT':
   marker.write_text('after_commit'); os.kill(os.getpid(),signal.SIGKILL)
  return result
def connect(*a,**kw):
 kw['factory']=Connection
 return old(*a,**kw)
sqlite3.connect=connect
with MetadataStore.open_existing(Path(sys.argv[1])) as store:
 locator=store.get_locator('one.pdf'); request=make_request(store.get(locator.asset_id))
 IndexAuthority(store).record_publication(request,operation_id='publish')
'''
    child=subprocess.run([sys.executable,'-c',code,str(v1_db),point,str(marker)],env=os.environ.copy(),timeout=15)
    assert child.returncode == -signal.SIGKILL and marker.read_text()==point
    with MetadataStore.open_existing(v1_db) as store:
        auth=IndexAuthority(store); op=auth.read_operation('publish')
        assert (op is not None)==committed
        locator=store.get_locator('one.pdf'); req=make_request(store.get(locator.asset_id))
        result=auth.record_publication(req,operation_id='publish')
        assert auth.read_operation('publish').publication==result
        assert store.connection.execute('SELECT COUNT(*) FROM d3_publications').fetchone()==(1,)
        assert store.connection.execute('SELECT COUNT(*) FROM d3_operations').fetchone()==(1,)
        assert store.connection.execute('SELECT COUNT(*) FROM d3_audit').fetchone()==(1,)


def test_busy_writer_has_no_false_success(v1_db,tmp_path):
    import sqlite3
    from financial_report_fetcher.trusted_index_models import IndexStorageError
    upgrade_v1_to_v2(v1_db,backup_path=tmp_path/'backup.sqlite3')
    with MetadataStore.open_existing(v1_db,timeout=.05) as store:
        auth=IndexAuthority(store); loc=store.get_locator('one.pdf'); req=make_request(store.get(loc.asset_id))
        lock=sqlite3.connect(v1_db,isolation_level=None); lock.execute('BEGIN IMMEDIATE')
        try:
            with pytest.raises(IndexStorageError): auth.record_publication(req,operation_id='locked')
        finally:
            lock.execute('ROLLBACK'); lock.close()
        assert auth.read_operation('locked') is None
        assert store.connection.execute('SELECT COUNT(*) FROM d3_audit').fetchone()==(0,)


def test_concurrent_parent_compare_and_swap(v1_db,tmp_path):
    upgrade_v1_to_v2(v1_db,backup_path=tmp_path/'backup.sqlite3')
    with MetadataStore.open_readonly(v1_db) as s:
        locator=s.get_locator('one.pdf'); dec=s.get(locator.asset_id)
    barrier=threading.Barrier(2); results=[]
    def worker(gen,op):
        with MetadataStore.open_existing(v1_db) as store:
            auth=IndexAuthority(store); request=make_request(dec,generation=gen)
            barrier.wait(timeout=5)
            try: auth.record_publication(request,operation_id=op); results.append('success')
            except ParentMismatch: results.append('parent')
    threads=[threading.Thread(target=worker,args=(g,o)) for g,o in [('1'*32,'op1'),('2'*32,'op2')]]
    for thread in threads: thread.start()
    for thread in threads: thread.join(timeout=10); assert not thread.is_alive()
    assert sorted(results)==['parent','success']
