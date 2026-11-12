import hashlib
import os
import pytest
from financial_report_fetcher.trusted_metadata_files import open_pdf
from financial_report_fetcher.trusted_index_candidate_models import BuildBinding,BuildLimits,CandidateUnsafePath,CandidateSourceChanged,CandidateResourceLimit
from financial_report_fetcher.trusted_index_copy import copy_pdf


@pytest.fixture
def synthetic(tmp_path):
    reports=tmp_path/'reports'; reports.mkdir(mode=0o700)
    workspace=tmp_path/'workspace'; workspace.mkdir(mode=0o700)
    content=b'%PDF-1.7\nsynthetic content\n'; (reports/'one.pdf').write_bytes(content)
    digest='sha256:'+hashlib.sha256(content).hexdigest()
    binding=BuildBinding('a'*32,digest,1,'one.pdf',1,'c'*32)
    fd=os.open(reports,os.O_RDONLY|os.O_DIRECTORY)
    try:
        with open_pdf(fd,'one.pdf') as opened: yield opened,workspace,binding,content
    finally: os.close(fd)


def test_copies_exact_opened_bytes(synthetic):
    opened,workspace,binding,content=synthetic
    path=copy_pdf(opened,workspace=workspace,binding=binding,limits=BuildLimits())
    assert path.read_bytes()==content and path.stat().st_mode&0o777==0o600


def test_rejects_changed_source_before_copy(synthetic):
    opened,workspace,binding,_=synthetic
    os.unlink('one.pdf',dir_fd=opened.root_fd)
    with pytest.raises(CandidateSourceChanged): copy_pdf(opened,workspace=workspace,binding=binding,limits=BuildLimits())
    assert not (workspace/'manifest.json').exists()


def test_source_replaced_during_copy_is_rejected(synthetic,monkeypatch):
    opened,workspace,binding,_=synthetic
    real_read=os.read; changed=[]
    def read(fd,n):
        if fd==opened.file_fd and (workspace/'source.pdf').exists() and not changed:
            replacement=workspace.parent/'replacement.pdf'; replacement.write_bytes(b'%PDF-1.7\\nother')
            os.replace(replacement,workspace.parent/'reports'/'one.pdf'); changed.append(True)
        return real_read(fd,n)
    monkeypatch.setattr(os,'read',read)
    with pytest.raises(CandidateSourceChanged): copy_pdf(opened,workspace=workspace,binding=binding,limits=BuildLimits())
    assert changed and not (workspace/'manifest.json').exists()


def test_deadline_rejected_before_creating_files(synthetic):
    opened,workspace,binding,_=synthetic
    with pytest.raises(CandidateResourceLimit): copy_pdf(opened,workspace=workspace,binding=binding,limits=BuildLimits(),deadline=0)
    assert list(workspace.iterdir())==[]


def test_rejects_nonprivate_workspace(synthetic):
    opened,workspace,binding,_=synthetic; workspace.chmod(0o755)
    with pytest.raises(CandidateUnsafePath): copy_pdf(opened,workspace=workspace,binding=binding,limits=BuildLimits())
    assert list(workspace.iterdir())==[]


def test_rejects_existing_file_and_oversize(synthetic):
    opened,workspace,binding,_=synthetic
    (workspace/'keep').write_text('synthetic')
    with pytest.raises(CandidateUnsafePath): copy_pdf(opened,workspace=workspace,binding=binding,limits=BuildLimits())
    assert (workspace/'keep').read_text()=='synthetic'


def test_rejects_wrong_hash(synthetic):
    from dataclasses import replace
    opened,workspace,binding,_=synthetic
    with pytest.raises(CandidateSourceChanged): copy_pdf(opened,workspace=workspace,binding=replace(binding,pdf_hash='sha256:'+'f'*64),limits=BuildLimits())
    assert not (workspace/'manifest.json').exists()
