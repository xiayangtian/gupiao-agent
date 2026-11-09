"""Crash injection on isolated synthetic snapshots; no environment-variable hooks."""
import os
import signal
import subprocess
import sys
import pytest
from financial_report_fetcher.rag.chunking import Chunk
from financial_report_fetcher.rag.store import RagStore

RID = '600900:2025-12-31:annual'

class Embedder:
    def embed(self, texts):
        return [[1., 0., 0.] for _ in texts]


@pytest.mark.skipif(not hasattr(signal, 'SIGKILL'), reason='requires SIGKILL')
@pytest.mark.parametrize('phase,expected', [('candidate', 'old'), ('partial', 'old'), ('before', 'old'), ('after', 'new')])
def test_kill_around_commit_selects_complete_published_generation(tmp_path, phase, expected):
    path = tmp_path / 'store'
    store = RagStore(str(path), Embedder())
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    old = store.prepare_replacement([Chunk(RID, 'pdf', 'old', 'section', 1, 0)], report_id=RID, source='pdf')
    store.replace(old, manifest={RID: {'pdf_hash': 'old', 'pdf_chunks': 1}})
    store.close()
    script = '''import os,signal,sys\nfrom financial_report_fetcher.rag.chunking import Chunk\nfrom financial_report_fetcher.rag.store import RagStore\nimport financial_report_fetcher.rag.snapshot as snapshot\nclass E:\n def embed(self,texts): return [[1.,0.,0.] for _ in texts]\nrid='600900:2025-12-31:annual'\ns=RagStore(sys.argv[1],E())\np=s.prepare_replacement([Chunk(rid,'pdf','new','section',1,0)],report_id=rid,source='pdf')\nreal_create=s._client.create_collection\ndef create(*args,**kwargs):\n col=real_create(*args,**kwargs)\n if sys.argv[2]=='candidate': os.kill(os.getpid(),signal.SIGKILL)\n if sys.argv[2]=='partial':\n  cls=type(col); orig=cls.upsert\n  def partial(self,*a,**kw):\n   result=orig(self,*a,**kw)\n   os.kill(os.getpid(),signal.SIGKILL)\n   return result\n  cls.upsert=partial\n return col\ns._client.create_collection=create\nreal=snapshot.os.replace\ndef replace(a,b):\n if str(b).endswith('/active.json'):\n  if sys.argv[2]=='before': os.kill(os.getpid(), signal.SIGKILL)\n  real(a,b)\n  os.kill(os.getpid(), signal.SIGKILL)\n return real(a,b)\nsnapshot.os.replace=replace\ns.replace(p,manifest={rid:{'pdf_hash':'new','pdf_chunks':1}})\n'''
    child = subprocess.run([sys.executable, '-c', script, str(path), phase], timeout=20, check=False)
    assert child.returncode == -signal.SIGKILL
    reopened = RagStore(str(path), Embedder())
    try:
        assert reopened.read_manifest()[RID]['pdf_hash'] == expected
        assert [hit['text'] for hit in reopened.query('query')] == [expected]
    finally:
        reopened.close()
