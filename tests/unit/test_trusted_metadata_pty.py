import hashlib
import os
import pty
import select
import subprocess
import sys
import time

from tests.unit.trusted_metadata_d2_helpers import synthetic_deployment
from financial_report_fetcher.trusted_metadata import MetadataStore


def test_real_tty_confirmation(tmp_path):
    spec=synthetic_deployment(tmp_path)
    content=b'%PDF-1.7\nsynthetic\n'; (spec.reports_target/'one.pdf').write_bytes(content)
    digest='sha256:'+hashlib.sha256(content).hexdigest()
    script=r'''
import sys
from pathlib import Path
from financial_report_fetcher.trusted_metadata_deployment import DeploymentSpec
from financial_report_fetcher.trusted_metadata_cli import run_cli
base=Path(sys.argv[1]); digest=sys.argv[2]
spec=DeploymentSpec(base/'code',base/'actual-reports',base/'actual-data')
args=['confirm','--basename','one.pdf','--company-ref','cn-stock:600519','--report-type','annual','--period-start','2025-01-01','--period-end','2025-12-31','--period-kind','annual','--expected-hash',digest,'--expected-revision','0','--expected-locator-version','0','--operation-id','op1','--reason','synthetic']
raise SystemExit(run_cli(args,deployment=spec,stdin=sys.stdin,stderr=sys.stderr))
'''
    master,slave=pty.openpty()
    child=subprocess.Popen([sys.executable,'-c',script,str(tmp_path.resolve()),digest],stdin=slave,stderr=slave,stdout=subprocess.PIPE,env=os.environ.copy())
    os.close(slave)
    data=b''; deadline=time.monotonic()+10
    try:
        while b'CONFIRM ' not in data:
            remaining=deadline-time.monotonic(); assert remaining>0, data
            ready,_,_=select.select([master],[],[],remaining); assert ready
            data+=os.read(master,8192)
        os.write(master,('CONFIRM '+digest+'\n').encode())
        assert child.wait(timeout=10) == 0
        assert child.stdout.read() == b''
    finally:
        if child.poll() is None:
            child.kill(); child.wait()
        os.close(master)
        child.stdout.close()
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store:
        locator=store.get_locator('one.pdf')
        assert store.get(locator.asset_id).status == 'confirmed'


def test_import_does_not_load_application_or_rag(tmp_path):
    code = '''
import builtins
old=builtins.__import__
def guard(name,*a,**kw):
 if name.startswith(('webapp.server','financial_report_fetcher.rag','financial_report_fetcher.ai_client')):
  raise AssertionError('application import forbidden')
 return old(name,*a,**kw)
builtins.__import__=guard
import financial_report_fetcher.trusted_metadata_files
import financial_report_fetcher.trusted_metadata_deployment
import financial_report_fetcher.trusted_metadata_preflight
import financial_report_fetcher.trusted_metadata_cli
'''
    result=subprocess.run([sys.executable,'-c',code],cwd=tmp_path,env=os.environ.copy(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10)
    assert result.returncode == 0 and result.stdout == b'' and result.stderr == b''
    assert list(tmp_path.iterdir()) == []


def test_production_main_non_tty_is_zero_io(tmp_path):
    code='from financial_report_fetcher.trusted_metadata_cli import main; raise SystemExit(main(["prepare","--basename","one.pdf"]))'
    result=subprocess.run([sys.executable,'-c',code],input=b'',stdout=subprocess.PIPE,stderr=subprocess.PIPE,cwd=tmp_path,env=os.environ.copy(),timeout=10)
    assert result.returncode == 2 and result.stdout == b'' and result.stderr == b''
    assert list(tmp_path.iterdir()) == []
