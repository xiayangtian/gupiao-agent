import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import pytest
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject,NumberObject
from financial_report_fetcher.trusted_index_candidate_models import BuildLimits,CandidateWorkerError,CandidateResourceLimit
from financial_report_fetcher.trusted_index_process import run_worker


def make_pdf(path,texts):
    writer=PdfWriter()
    font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
    for text in texts:
        page=writer.add_blank_page(width=300,height=300)
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
        stream=DecodedStreamObject(); stream.set_data(('BT /F1 12 Tf 20 100 Td ('+text+') Tj ET').encode('ascii'))
        page[NameObject('/Contents')]=writer._add_object(stream)
    with path.open('wb') as out: writer.write(out)
    path.chmod(0o600)


def test_physical_pages_extracted_in_real_worker(tmp_path):
    work=tmp_path/'work'; work.mkdir(mode=0o700)
    make_pdf(work/'source.pdf',['PAGE ONE synthetic report '*4,'PAGE TWO synthetic report '*4])
    run_worker(kind='parse',workspace=work,limits=BuildLimits())
    pages=[json.loads(line) for line in (work/'pages.jsonl').read_text().splitlines()]
    assert [p['physical_page'] for p in pages]==[1,2]
    assert 'PAGE ONE' in pages[0]['text'] and 'PAGE TWO' in pages[1]['text']


def test_slow_worker_is_terminated(tmp_path,monkeypatch):
    import time
    import financial_report_fetcher.trusted_index_process as process
    work=tmp_path/'work'; work.mkdir(mode=0o700)
    monkeypatch.setattr(process,'_worker_command',lambda *a:[sys.executable,'-c','import time; time.sleep(10)'])
    before=time.monotonic()
    with pytest.raises(CandidateResourceLimit): run_worker(kind='parse',workspace=work,limits=BuildLimits(),deadline=time.monotonic()+.3)
    assert time.monotonic()-before<3 and not (work/'manifest.json').exists()


def test_output_is_strictly_bounded(tmp_path,monkeypatch):
    import financial_report_fetcher.trusted_index_process as process
    work=tmp_path/'work'; work.mkdir(mode=0o700)
    monkeypatch.setattr(process,'_worker_command',lambda *a:[sys.executable,'-c','import os; os.write(1,b"x"*2000000)'])
    with pytest.raises(CandidateResourceLimit): run_worker(kind='parse',workspace=work,limits=BuildLimits())
    assert (work/'parse-stdout.log').stat().st_size+(work/'parse-stderr.log').stat().st_size<=1048576


def test_worker_os_sandbox_really_denies_loopback(tmp_path,monkeypatch):
    import financial_report_fetcher.trusted_index_process as process
    server=socket.socket(); server.bind(('127.0.0.1',0)); server.listen(2)
    port=server.getsockname()[1]
    code='import socket,sys; s=socket.socket(); s.settimeout(2); s.connect(("127.0.0.1",int(sys.argv[1])))'
    try:
        control=subprocess.run([sys.executable,'-c',code,str(port)],capture_output=True,timeout=5)
        assert control.returncode==0
        work=tmp_path/'work'; work.mkdir(mode=0o700)
        monkeypatch.setattr(process,'_worker_command',lambda *a:[sys.executable,'-c',code,str(port)])
        with pytest.raises(CandidateWorkerError): run_worker(kind='parse',workspace=work,limits=BuildLimits())
        assert 'PermissionError' in (work/'parse-stderr.log').read_text()
    finally: server.close()
