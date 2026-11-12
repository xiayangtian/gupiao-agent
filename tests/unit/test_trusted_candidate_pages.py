from dataclasses import replace
import pytest
from financial_report_fetcher.trusted_index_candidate_models import BuildBinding,BuildLimits,CandidateValidationError,CandidateResourceLimit
from financial_report_fetcher.trusted_index_page_chunks import classify_page,chunk_page


@pytest.fixture
def binding():
    return BuildBinding(asset_id='a'*32,pdf_hash='sha256:'+'b'*64,metadata_revision=1,basename='one.pdf',locator_version=1,generation='c'*32)


def test_chunks_are_exact_single_page_slices(binding):
    limits=BuildLimits(chunk_chars=80,overlap_chars=10)
    for page in (classify_page(1,'FIRST PAGE ONLY. '*20),classify_page(2,'SECOND PAGE ONLY. '*20)):
        chunks=chunk_page(binding,page,limits)
        assert chunks and chunks[-1].end==len(page.text)
        for c in chunks:
            assert c.physical_page==page.physical_page
            assert c.text==page.text[c.start:c.end] and c.page_text_digest==page.text_digest
        assert all(a.end-b.start==10 for a,b in zip(chunks,chunks[1:]))


def test_quality_is_explicit_and_never_fabricates_page(binding):
    assert classify_page(1,'  \n').status=='blank'
    assert classify_page(2,'short').status=='low_quality'
    assert classify_page(3,'a'*40+'\ufffd'*5).status=='low_quality'
    assert classify_page(4,'a'*40).status=='native'
    assert not chunk_page(binding,classify_page(1,'short'),BuildLimits())
    with pytest.raises(CandidateValidationError): classify_page(0,'a'*40)


def test_identity_binds_generation_and_revision(binding):
    page=classify_page(1,'text '*40)
    first=chunk_page(binding,page,BuildLimits())[0]
    assert chunk_page(replace(binding,generation='d'*32),page,BuildLimits())[0].chunk_id != first.chunk_id
    assert chunk_page(replace(binding,metadata_revision=2),page,BuildLimits())[0].chunk_id != first.chunk_id


def test_long_page_refused(binding):
    page=classify_page(1,'a'*101)
    with pytest.raises(CandidateResourceLimit): chunk_page(binding,page,BuildLimits(max_page_chars=100))
