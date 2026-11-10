from io import BytesIO
from datetime import date

from pypdf import PdfWriter

from financial_report_fetcher.downloader import _is_valid_pdf, ReportDownloader
from financial_report_fetcher.models import ReportMeta, ReportType, DownloadStatus


def make_pdf(pages=2, encrypted=False):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if encrypted:
        writer.encrypt('password')
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_rejects_truncated_header_only_and_encrypted(tmp_path):
    path = tmp_path / 'candidate.pdf'
    for data in (b'%PDF-1.7\n', make_pdf()[:-20], make_pdf(0), make_pdf(encrypted=True)):
        path.write_bytes(data)
        assert not _is_valid_pdf(str(path))
    path.write_bytes(make_pdf())
    assert _is_valid_pdf(str(path))
    broken = make_pdf().replace(b'startxref\n', b'startxref\n999999', 1)
    path.write_bytes(broken)
    assert not _is_valid_pdf(str(path))


def test_failed_replacement_preserves_existing_bytes(tmp_path, monkeypatch):
    report = ReportMeta(company_id='600900', company_name='测试', report_type=ReportType.ANNUAL,
                        period=date(2025,12,31), download_url='https://example.invalid', title='测试')
    target = tmp_path / ReportDownloader.build_filename(report)
    old = b'%PDF-1.7\ntruncated old data'
    target.write_bytes(old)
    monkeypatch.setattr('financial_report_fetcher.downloader._do_download', lambda *a: b'%PDF-1.7\nbad')
    assert ReportDownloader().download_one(report, str(tmp_path)) == DownloadStatus.FAILED
    assert target.read_bytes() == old
