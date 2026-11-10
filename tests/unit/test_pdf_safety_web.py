from datetime import date
import pytest
from fastapi import HTTPException
from financial_report_fetcher.models import ReportMeta, ReportType, DownloadStatus


def test_ensure_pdf_rejects_existing_truncated_when_redownload_fails(tmp_path, monkeypatch):
    import webapp.server as server
    meta = ReportMeta(company_id='600900', company_name='测试', report_type=ReportType.ANNUAL,
                      period=date(2025,12,31), download_url='https://example.invalid', title='测试')
    monkeypatch.setattr(server, 'REPORTS_DIR', str(tmp_path))
    path = tmp_path / server.ReportDownloader.build_filename(meta)
    previous = b'%PDF-1.7\ntruncated'
    path.write_bytes(previous)
    monkeypatch.setattr(server.downloader, 'download_one', lambda *_: DownloadStatus.FAILED)
    with pytest.raises(HTTPException) as exc:
        server._ensure_pdf(meta)
    assert exc.value.status_code == 503
    assert path.read_bytes() == previous
