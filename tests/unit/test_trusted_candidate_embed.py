import json
import math
import pytest
from financial_report_fetcher.trusted_index_candidate_models import BuildLimits,CandidateValidationError,CandidateResourceLimit
from financial_report_fetcher.trusted_index_document_embed import embed_candidate


@pytest.fixture
def env(tmp_path,monkeypatch):
    import financial_report_fetcher.trusted_index_document_embed as mod
    from contextlib import contextmanager
    work=tmp_path/'work'; work.mkdir(mode=0o700)
    model=tmp_path/'model'; model.mkdir(mode=0o700)
    rows=[{'chunk_id':'sha256:'+'a'*64,'text':'one synthetic page text'}, {'chunk_id':'sha256:'+'b'*64,'text':'another synthetic page text'}]
    (work/'chunks.jsonl').write_text(''.join(json.dumps(row,sort_keys=True,separators=(',',':'))+'\n' for row in rows)); (work/'chunks.jsonl').chmod(0o600)
    class Tokenizer:
        def __call__(self,text,**kwargs): return {'input_ids':[1,2,3]}
    class Model: tokenizer=Tokenizer()
    class Embedder:
        calls=[]
        def __init__(self,*args,**kwargs): pass
        def _load(self): return Model()
        def embed_documents(self,texts):
            self.calls.append(texts)
            return [[1.0]+[0.0]*1023 for _ in texts]
    @contextmanager
    def fake_assets(path,*,deadline): yield lambda: None
    monkeypatch.setattr(mod,'_verified_assets',fake_assets)
    monkeypatch.setattr(mod,'_embedder_class',lambda:Embedder)
    return work,model,rows,Embedder


def test_model_assets_reject_symlink_and_detect_changes(tmp_path,monkeypatch):
    import hashlib,time
    import financial_report_fetcher.rag.model_assets as a
    from financial_report_fetcher.trusted_index_document_embed import _verified_assets
    from financial_report_fetcher.trusted_index_candidate_models import CandidateUnsafePath,CandidateSourceChanged
    model=tmp_path/'model'; model.mkdir(mode=0o700)
    names=['model.safetensors','tokenizer.json','config.json']
    values={name:('synthetic '+name).encode() for name in names}
    for name,data in values.items(): (model/name).write_bytes(data)
    monkeypatch.setattr(a,'REQUIRED_FILES',tuple(names))
    monkeypatch.setattr(a,'WEIGHT_SIZE',len(values[names[0]]))
    monkeypatch.setattr(a,'WEIGHT_SHA256',hashlib.sha256(values[names[0]]).hexdigest())
    monkeypatch.setattr(a,'TOKENIZER_SHA256',hashlib.sha256(values[names[1]]).hexdigest())
    data=values['config.json']; blob=hashlib.sha1(b'blob '+str(len(data)).encode()+bytes([0])+data).hexdigest()
    monkeypatch.setattr(a,'FILE_GIT_BLOBS',{'config.json':blob})
    with _verified_assets(model,deadline=time.monotonic()+10) as recheck:
        (model/'config.json').write_bytes(b'changed')
        with pytest.raises(CandidateSourceChanged): recheck()
    (model/'config.json').unlink(); (model/'config.json').symlink_to(model/'tokenizer.json')
    with pytest.raises(CandidateUnsafePath):
        with _verified_assets(model,deadline=time.monotonic()+10): pass


def test_embedding_uses_only_document_text(env):
    work,model,rows,embedder=env
    embed_candidate(work,model,BuildLimits())
    assert embedder.calls==[[row['text'] for row in rows]]
    vectors=[json.loads(line) for line in (work/'vectors.jsonl').read_text().splitlines()]
    assert [v['chunk_id'] for v in vectors]==[row['chunk_id'] for row in rows]
    assert all(len(v['vector'])==1024 for v in vectors)


def test_overflow_is_rejected_before_encoding(env,monkeypatch):
    work,model,rows,embedder=env
    class Model:
        tokenizer=lambda self,text,**kw: {'input_ids':[1]*2049}
    monkeypatch.setattr(embedder,'_load',lambda self:Model())
    with pytest.raises(CandidateResourceLimit): embed_candidate(work,model,BuildLimits())
    assert not embedder.calls and not (work/'vectors.jsonl').exists()


@pytest.mark.parametrize('vectors',[[[0.0]*1024],[[1.0]*3,[1.0]*3],[],[[1.0]*1024,[1.0]*1024]])
def test_invalid_vector_shape_count_and_normalization_rejected(env,monkeypatch,vectors):
    work,model,rows,embedder=env
    monkeypatch.setattr(embedder,'embed_documents',lambda self,texts:vectors)
    with pytest.raises(CandidateValidationError): embed_candidate(work,model,BuildLimits())
    assert not (work/'vectors.jsonl').exists()


def test_nonfinite_vector_rejected(env,monkeypatch):
    work,model,rows,embedder=env
    monkeypatch.setattr(embedder,'embed_documents',lambda self,texts:[[math.nan]*1024 for _ in texts])
    with pytest.raises(CandidateValidationError): embed_candidate(work,model,BuildLimits())
    assert not (work/'vectors.jsonl').exists()
