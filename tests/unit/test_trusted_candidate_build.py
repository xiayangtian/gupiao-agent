import hashlib
import json
import os
import sys
import pytest
from financial_report_fetcher.trusted_metadata_files import open_pdf
from financial_report_fetcher.trusted_index_candidate_models import BuildBinding,BuildLimits,CandidateValidationError,CandidateUnavailable
from financial_report_fetcher.trusted_index_candidate import build_candidate,verify_candidate
from tests.unit.test_trusted_candidate_process import make_pdf


def test_candidate_only_is_not_publication(tmp_path,monkeypatch):
    import financial_report_fetcher.trusted_index_process as process
    reports=tmp_path/'reports'; reports.mkdir(mode=0o700)
    work=tmp_path/'work'; work.mkdir(mode=0o700)
    model=tmp_path/'model'; model.mkdir(mode=0o700)
    pdf=reports/'one.pdf'; make_pdf(pdf,['PAGE ONE synthetic report '*8,'PAGE TWO synthetic report '*8])
    digest='sha256:'+hashlib.sha256(pdf.read_bytes()).hexdigest()
    binding=BuildBinding('a'*32,digest,1,'one.pdf',1,'c'*32)
    original=process._worker_command
    fake=r'''
import json,sys
from pathlib import Path
from contextlib import contextmanager
from financial_report_fetcher.trusted_index_candidate_models import BuildLimits
import financial_report_fetcher.trusted_index_document_embed as e
class Tokenizer:
 def __call__(self,text,**kwargs): return {'input_ids':[1,2,3]}
class Model: tokenizer=Tokenizer()
class Embedder:
 def __init__(self,*a,**kw): pass
 def _load(self): return Model()
 def embed_documents(self,texts): return [[1.0]+[0.0]*1023 for x in texts]
@contextmanager
def assets(path,*,deadline): yield lambda: None
e._verified_assets=assets; e._embedder_class=lambda:Embedder
p=Path(sys.argv[1]); cfg=json.loads(p.read_text())
e.embed_candidate(p.parent,Path(cfg['model_path']),BuildLimits(**cfg['limits']),deadline=cfg['deadline'])
'''
    def command(kind,config):
        return [sys.executable,'-c',fake,str(config)] if kind=='embed' else original(kind,config)
    monkeypatch.setattr(process,'_worker_command',command)
    fd=os.open(reports,os.O_RDONLY|os.O_DIRECTORY)
    try:
        with open_pdf(fd,'one.pdf') as opened:
            result=build_candidate(opened,binding=binding,workspace=work,model_path=model,limits=BuildLimits())
    finally: os.close(fd)
    manifest=json.loads((work/'manifest.json').read_text())
    assert manifest['state']=='candidate_only' and result.chunk_count>0
    assert verify_candidate(work,binding=binding,limits=BuildLimits())==result
    assert not (work/'active.json').exists()
    for name in ('source.pdf','pages.jsonl','chunks.jsonl','vectors.jsonl','manifest.json'):
        path=work/name; original_bytes=path.read_bytes()
        path.write_bytes(original_bytes+b'{}\n')
        with pytest.raises((CandidateValidationError,CandidateUnavailable)):
            verify_candidate(work,binding=binding,limits=BuildLimits())
        path.write_bytes(original_bytes)
    other=BuildBinding(binding.asset_id,binding.pdf_hash,2,binding.basename,binding.locator_version,binding.generation)
    with pytest.raises(CandidateValidationError): verify_candidate(work,binding=other,limits=BuildLimits())
    (work/'unknown').write_text('x')
    with pytest.raises(CandidateUnavailable): verify_candidate(work,binding=binding,limits=BuildLimits())
    (work/'unknown').unlink()
    assert verify_candidate(work,binding=binding,limits=BuildLimits())==result

    # Replacing the original after copying must be noticed before manifest creation.
    work2=tmp_path/'work2'; work2.mkdir(mode=0o700)
    real_run=process.run_worker
    def replace_after_parse(**kwargs):
        real_run(**kwargs)
        if kwargs['kind']=='parse':
            replacement=reports/'replacement.pdf'; replacement.write_bytes(b'synthetic replacement')
            os.replace(replacement,pdf)
    monkeypatch.setattr(process,'run_worker',replace_after_parse)
    fd=os.open(reports,os.O_RDONLY|os.O_DIRECTORY)
    try:
        with open_pdf(fd,'one.pdf') as opened:
            with pytest.raises(CandidateUnavailable):
                build_candidate(opened,binding=binding,workspace=work2,model_path=model,limits=BuildLimits())
    finally: os.close(fd)
    assert not (work2/'manifest.json').exists()
