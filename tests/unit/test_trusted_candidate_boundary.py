import os
import subprocess
import sys


def test_import_has_no_runtime_io_or_production_dependencies(tmp_path):
    code=r'''
import builtins,sqlite3,subprocess,sys
orig=builtins.__import__
def guarded(name,*args,**kwargs):
 if name.startswith(('torch','transformers','sentence_transformers','webapp.server','financial_report_fetcher.rag.store','financial_report_fetcher.rag.ingest')):
  raise AssertionError('forbidden import '+name)
 return orig(name,*args,**kwargs)
def deny(*a,**k): raise AssertionError('unexpected runtime IO')
builtins.__import__=guarded
builtins.open=deny
sqlite3.connect=deny
subprocess.Popen=deny
import financial_report_fetcher.trusted_index_candidate_models
import financial_report_fetcher.trusted_index_page_chunks
import financial_report_fetcher.trusted_index_copy
import financial_report_fetcher.trusted_index_process
import financial_report_fetcher.trusted_index_worker
import financial_report_fetcher.trusted_index_document_embed
import financial_report_fetcher.trusted_index_candidate
'''
    result=subprocess.run([sys.executable,'-c',code],capture_output=True,timeout=10,env={
        'PATH':'/usr/bin:/bin','HOME':str(tmp_path),'PYTHONPATH':os.getcwd(),
        'PYTHONDONTWRITEBYTECODE':'1','PYTHONNOUSERSITE':'1',
        'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1'})
    assert result.returncode==0, result.stderr.decode()
