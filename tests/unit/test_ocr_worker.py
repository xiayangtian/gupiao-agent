import pytest

from financial_report_fetcher.evidence.ocr import OcrBlock, OcrUnavailable
from financial_report_fetcher.evidence.ocr_worker import handle_request


def test_worker_returns_only_requested_page_blocks():
    class Backend:
        def extract_page(self, path, page):
            return [OcrBlock(page, "text", "示例", .9, (1, 2, 3, 4), "b1")]
    result = handle_request(Backend(), {"pdf_path": "report.pdf", "page": 2})
    assert result["ok"] is True and result["blocks"][0]["page_number"] == 2


@pytest.mark.parametrize("payload", [
    {"pdf_path": "x", "page": 0}, {"pdf_path": "x", "page": True},
    {"pdf_path": "x", "page": 1, "unexpected": 1}, {"pdf_path": "", "page": 1},
])
def test_worker_rejects_invalid_requests(payload):
    assert handle_request(None, payload)["ok"] is False


def test_worker_classifies_missing_dependency():
    class Backend:
        def extract_page(self, path, page):
            raise OcrUnavailable("missing")
    assert handle_request(Backend(), {"pdf_path": "report.pdf", "page": 1})["kind"] == "unavailable"
