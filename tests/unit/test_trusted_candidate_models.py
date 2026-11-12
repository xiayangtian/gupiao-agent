import pytest
from financial_report_fetcher.trusted_index_candidate_models import BuildBinding,BuildLimits,CandidateValidationError


def test_binding_rejects_untrusted_values():
    good=dict(asset_id='a'*32,pdf_hash='sha256:'+'b'*64,metadata_revision=1,basename='one.pdf',locator_version=1,generation='c'*32)
    for key,value in [('metadata_revision',True),('locator_version',0),('basename','bad\x1b.pdf'),('asset_id','A'*32)]:
        with pytest.raises(CandidateValidationError): BuildBinding(**{**good,key:value})


def test_page_objects_reject_inconsistent_fields():
    from financial_report_fetcher.trusted_index_candidate_models import PageText,PageChunk
    for args in [(0,'text','sha256:'+'a'*64,'native'),(1,'text','bogus','native'),(1,'text','sha256:'+'a'*64,'unknown')]:
        with pytest.raises(CandidateValidationError): PageText(*args)
    with pytest.raises(CandidateValidationError):
        PageChunk('sha256:'+'a'*64,1,4,2,'bad','sha256:'+'b'*64,'sha256:'+'c'*64)


def test_limits_cannot_raise_hard_caps():
    for kwargs in ({'max_pages':2001},{'min_free_bytes':1},{'chunk_chars':800,'overlap_chars':800},{'batch_size':5},{'max_chunks':True}):
        with pytest.raises(CandidateValidationError): BuildLimits(**kwargs)
