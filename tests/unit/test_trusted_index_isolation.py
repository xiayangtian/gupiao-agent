import hashlib
import io
import os
import subprocess
import sys

from financial_report_fetcher.trusted_metadata_cli import run_cli
from financial_report_fetcher.trusted_index_schema import upgrade_v1_to_v2
from tests.unit.trusted_metadata_d2_helpers import synthetic_deployment


class Tty(io.StringIO):
    def isatty(self): return True


def call(spec,args,response=''):
    out=Tty(); code=run_cli(args,deployment=spec,stdin=Tty(response),stderr=out)
    return code,out.getvalue()


def test_import_does_not_load_application_or_rag(tmp_path):
    code='''
import builtins
old=builtins.__import__
def guard(name,*a,**kw):
 if name.startswith(('webapp.server','financial_report_fetcher.rag','financial_report_fetcher.ai_client')): raise AssertionError(name)
 return old(name,*a,**kw)
builtins.__import__=guard
import financial_report_fetcher.trusted_index_models
import financial_report_fetcher.trusted_index_schema
import financial_report_fetcher.trusted_index_authority
'''
    result=subprocess.run([sys.executable,'-c',code],cwd=tmp_path,env=os.environ.copy(),capture_output=True,timeout=10)
    assert result.returncode==0 and result.stdout==b'' and result.stderr==b''
    assert list(tmp_path.iterdir())==[]


def test_d2_commands_keep_working_after_explicit_synthetic_upgrade(tmp_path):
    spec=synthetic_deployment(tmp_path)
    content=b'%PDF-1.7\nsynthetic\n'; (spec.reports_target/'one.pdf').write_bytes(content)
    digest='sha256:'+hashlib.sha256(content).hexdigest()
    args=['confirm','--basename','one.pdf','--company-ref','cn-stock:600519','--report-type','annual',
          '--period-start','2025-01-01','--period-end','2025-12-31','--period-kind','annual',
          '--expected-hash',digest,'--expected-revision','0','--expected-locator-version','0',
          '--operation-id','op1','--reason','synthetic declaration']
    assert call(spec,['prepare','--basename','one.pdf'])[0]==0
    assert call(spec,args,f'CONFIRM {digest}\n')[0]==0
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    upgrade_v1_to_v2(db,backup_path=db.parent/'backup.sqlite3')
    assert call(spec,['prepare','--basename','one.pdf'])[0]==0
    assert call(spec,['inspect','--basename','one.pdf'])[0]==0
    assert call(spec,args,f'CONFIRM {digest}\n')[0]==0
    from financial_report_fetcher.trusted_metadata import MetadataStore
    with MetadataStore.open_readonly(db) as store:
        asset=store.get_locator('one.pdf').asset_id
        assert store.require_confirmed(asset).revision==1
    rev=['revoke','--asset-id',asset,'--expected-hash',digest,'--expected-revision','1','--operation-id','revoke','--reason','synthetic']
    assert call(spec,rev,f'REVOKE {asset} 1\n')[0]==0
    with MetadataStore.open_readonly(db) as store:
        assert store.get(asset).status=='revoked'
        assert store.connection.execute('PRAGMA user_version').fetchone()==(2,)
