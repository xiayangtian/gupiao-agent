import hashlib
import os
from pathlib import Path
import signal
import subprocess
import sys

from tests.unit.trusted_metadata_d2_helpers import synthetic_deployment
from financial_report_fetcher.trusted_metadata import MetadataStore


def test_sigkill_after_create_then_exact_replay(tmp_path):
    spec=synthetic_deployment(tmp_path)
    content=b'%PDF-1.7\nsynthetic\n'; (spec.reports_target/'one.pdf').write_bytes(content)
    digest='sha256:'+hashlib.sha256(content).hexdigest()
    script=r'''
import io,os,signal,sys
from pathlib import Path
from financial_report_fetcher.trusted_metadata_deployment import DeploymentSpec
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_cli import run_cli
class Tty(io.StringIO):
 def isatty(self): return True
base=Path(sys.argv[1]); spec=DeploymentSpec(base/'code',base/'actual-reports',base/'actual-data')
digest=sys.argv[2]
args=['confirm','--basename','one.pdf','--company-ref','cn-stock:600519','--report-type','annual','--period-start','2025-01-01','--period-end','2025-12-31','--period-kind','annual','--expected-hash',digest,'--expected-revision','0','--expected-locator-version','0','--operation-id','op1','--reason','synthetic']
if sys.argv[3]=='kill':
 def kill(*a,**kw): os.kill(os.getpid(),signal.SIGKILL)
 MetadataStore.confirm=kill
raise SystemExit(run_cli(args,deployment=spec,stdin=Tty('CONFIRM '+digest+'\n'),stderr=Tty()))
'''
    env=os.environ.copy()
    first=subprocess.run([sys.executable,'-c',script,str(tmp_path.resolve()),digest,'kill'],env=env,timeout=15)
    assert first.returncode == -signal.SIGKILL
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store:
        loc=store.get_locator('one.pdf'); assert loc is not None
        assert store.get(loc.asset_id) is None
        assert len([event for event in store.list_audit() if event.action == 'create_asset']) == 1
    other_script=script.replace("'--operation-id','op1'", "'--operation-id','other'")
    other=subprocess.run([sys.executable,'-c',other_script,str(tmp_path.resolve()),digest,'resume'],env=env,timeout=15)
    assert other.returncode == 2
    explicit_script=other_script.replace("if sys.argv[3]=='kill':", "args += ['--asset-id',sys.argv[4]]\nargs[args.index('--expected-locator-version')+1]='1'\nif sys.argv[3]=='kill':")
    explicit=subprocess.run([sys.executable,'-c',explicit_script,str(tmp_path.resolve()),digest,'resume',loc.asset_id],env=env,timeout=15)
    assert explicit.returncode == 2
    with MetadataStore(db) as store:
        loc=store.get_locator('one.pdf'); assert store.get(loc.asset_id) is None
        assert len(store.list_audit()) == 1
    changed_claim_script=script.replace("'cn-stock:600519'", "'cn-stock:000001'")
    changed=subprocess.run([sys.executable,'-c',changed_claim_script,str(tmp_path.resolve()),digest,'resume'],env=env,timeout=15)
    assert changed.returncode == 2
    with MetadataStore(db) as store:
        assert store.get(loc.asset_id) is None
    second=subprocess.run([sys.executable,'-c',script,str(tmp_path.resolve()),digest,'resume'],env=env,timeout=15)
    assert second.returncode == 0
    with MetadataStore(db) as store:
        loc=store.get_locator('one.pdf'); assert store.get(loc.asset_id).revision == 1
        assert len([event for event in store.list_audit() if event.action == 'create_asset']) == 1
        assert len(store.list_audit(operation_id='op1_confirm')) == 1
        assert store.connection.execute('SELECT COUNT(*) FROM assets').fetchone() == (1,)


def test_sigkill_after_confirm_commit_before_output(tmp_path):
    spec=synthetic_deployment(tmp_path)
    content=b'%PDF-1.7\nsynthetic\n'; (spec.reports_target/'one.pdf').write_bytes(content)
    digest='sha256:'+hashlib.sha256(content).hexdigest()
    script=r'''
import io,os,signal,sys
from pathlib import Path
from financial_report_fetcher.trusted_metadata_deployment import DeploymentSpec
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_cli import run_cli
class Tty(io.StringIO):
 def isatty(self): return True
base=Path(sys.argv[1]); spec=DeploymentSpec(base/'code',base/'actual-reports',base/'actual-data'); digest=sys.argv[2]
args=['confirm','--basename','one.pdf','--company-ref','cn-stock:600519','--report-type','annual','--period-start','2025-01-01','--period-end','2025-12-31','--period-kind','annual','--expected-hash',digest,'--expected-revision','0','--expected-locator-version','0','--operation-id','op1','--reason','synthetic']
if sys.argv[3]=='kill':
 old=MetadataStore.confirm
 def kill(self,*a,**kw):
  value=old(self,*a,**kw)
  os.kill(os.getpid(),signal.SIGKILL)
 MetadataStore.confirm=kill
raise SystemExit(run_cli(args,deployment=spec,stdin=Tty('CONFIRM '+digest+'\n'),stderr=Tty()))
'''
    env=os.environ.copy()
    first=subprocess.run([sys.executable,'-c',script,str(tmp_path.resolve()),digest,'kill'],env=env,timeout=15)
    assert first.returncode == -signal.SIGKILL
    second=subprocess.run([sys.executable,'-c',script,str(tmp_path.resolve()),digest,'resume'],env=env,timeout=15)
    assert second.returncode == 0
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store:
        loc=store.get_locator('one.pdf'); assert store.get(loc.asset_id).revision == 1
        assert len(store.list_audit()) == 2
