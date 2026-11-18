"""可选定向 OCR 的离线契约测试。"""

from decimal import Decimal
from pathlib import Path

import pytest

from financial_report_fetcher.evidence.models import (
    EntityScope,
    SourceType,
    VerificationState,
)
from financial_report_fetcher.evidence.ocr import (
    OcrBlock,
    OcrUnavailable,
    PaddleStructureBackend,
    PaddleStructureEngine,
    normalize_paddle_result,
)


class FakeBackend:
    def __init__(self, results_by_page):
        self.results_by_page = results_by_page
        self.page_calls = []

    def extract_page(self, pdf_path, page_number):
        self.page_calls.append(page_number)
        return list(self.results_by_page.get(page_number, []))


def test_optional_ocr_requirements_include_document_parser_extra():
    requirements = (Path(__file__).resolve().parents[2] / "requirements-ocr.txt").read_text(encoding="utf-8")
    assert "paddleocr[doc-parser]" in requirements


def test_ocr_enricher_calls_backend_only_for_requested_pages():
    """定向 OCR 只能处理显式页码，且重复页不能重复推理。"""
    backend = FakeBackend({
        3: [OcrBlock(3, "table_cell", "1,234", 0.96, (1, 2, 30, 40), "cell-1")],
        8: [OcrBlock(8, "chart", "收入同比增长 12%", 0.88, (4, 5, 60, 70), "chart-1")],
    })
    engine = PaddleStructureEngine(backend=backend, min_confidence=0.80)

    records = engine.enrich("report.pdf", "r1", pages=[3, 8, 3])

    assert backend.page_calls == [3, 8]
    assert {record.source_locator.page for record in records} == {3, 8}
    assert next(record for record in records if record.source_locator.page == 3).value == Decimal("1234")
    assert next(record for record in records if record.source_locator.page == 8).source_type is SourceType.CHART


def test_ocr_engine_closes_its_backend():
    class Closable(FakeBackend):
        def __init__(self):
            super().__init__({})
            self.closed = False
        def close(self):
            self.closed = True
    backend = Closable()
    PaddleStructureEngine(backend=backend).close()
    assert backend.closed


def test_ocr_engine_passes_cancellation_to_capable_backend():
    from threading import Event
    class Cancellable(FakeBackend):
        def extract_page_cancellable(self, pdf_path, page_number, stop_event):
            assert stop_event.is_set()
            from financial_report_fetcher.evidence.ocr import OcrCancelled
            raise OcrCancelled("cancelled")
    stop = Event()
    stop.set()
    from financial_report_fetcher.evidence.ocr import OcrCancelled
    with pytest.raises(OcrCancelled):
        PaddleStructureEngine(backend=Cancellable({})).enrich_cancellable("report.pdf", "r1", [1], stop)


def test_ocr_rejects_backend_blocks_from_another_page():
    backend = FakeBackend({3: [OcrBlock(8, "text", "不属于该页的内容", 0.95, (1, 2, 30, 40), "wrong-page")]})
    with pytest.raises(ValueError, match="页码"):
        PaddleStructureEngine(backend=backend).enrich("report.pdf", "r1", [3])


def test_low_confidence_numeric_cell_is_retained_as_text_not_fact():
    """低置信数字只能作为待核验文本，不能进入可计算数值事实。"""
    backend = FakeBackend({
        3: [OcrBlock(3, "table_cell", "1,234", 0.42, (1, 2, 30, 40), "cell-1")],
    })

    records = PaddleStructureEngine(backend=backend, min_confidence=0.80).enrich(
        "report.pdf", "r1", [3]
    )

    assert len(records) == 1
    assert records[0].value is None
    assert records[0].text == "1,234"
    assert records[0].entity_scope is EntityScope.UNKNOWN
    assert records[0].verification_state is VerificationState.UNKNOWN_SCOPE


def test_missing_or_invalid_cell_confidence_is_not_inferred_from_page():
    payload = {"overall_ocr_res": {"rec_scores": [0.99]}, "table_res_list": [
        {"table_ocr_pred": {"rec_texts": ["100", "200", "300"], "rec_scores": [None, 1.2]}}
    ]}
    blocks = normalize_paddle_result(payload, 1)
    assert len(blocks) == 3
    assert all(block.confidence < 0.8 for block in blocks)
    records = PaddleStructureEngine(backend=FakeBackend({1: blocks})).enrich("report.pdf", "r1", [1])
    assert [record.text for record in records] == ["100", "200", "300"]
    assert all(record.value is None for record in records)


@pytest.mark.parametrize("bbox", [[0, 0, float("nan"), 5], [0, 0, float("inf"), 5], [5, 0, 1, 5]])
def test_invalid_ocr_coordinates_are_not_persisted(bbox):
    payload = {"parsing_res_list": [{"block_label": "text", "block_content": "正文", "block_bbox": bbox}]}
    assert normalize_paddle_result(payload, 1)[0].bbox is None
    with pytest.raises(ValueError):
        OcrBlock(1, "text", "正文", 0.9, bbox, "block")


def test_official_paddle_result_shape_yields_table_cells_chart_and_text():
    """官方 result.json 的表格、图表和正文结构都应被保留。"""
    payload = {
        "parsing_res_list": [
            {"block_id": 1, "block_label": "text", "block_content": "经营稳健", "block_bbox": [1, 2, 20, 30]},
            {"block_id": 2, "block_label": "table", "block_content": "table", "block_bbox": [1, 40, 80, 90]},
            {"block_id": 3, "block_label": "chart", "block_content": "销量上升", "block_bbox": [5, 100, 90, 180]},
        ],
        "overall_ocr_res": {"rec_scores": [0.91, 0.87]},
        "table_res_list": [{
            "table_ocr_pred": {
                "rec_texts": ["营业收入", "100"],
                "rec_scores": [0.98, 0.96],
                "rec_boxes": [[1, 40, 20, 50], [30, 40, 50, 50]],
            }
        }],
    }

    blocks = normalize_paddle_result(payload, page_number=5)

    assert [(block.label, block.text) for block in blocks] == [
        ("table_cell", "营业收入"),
        ("table_cell", "100"),
        ("text", "经营稳健"),
        ("table", "table"),
        ("chart", "销量上升"),
    ]
    assert blocks[1].confidence == 0.96
    assert blocks[2].confidence == pytest.approx(0.70)


def test_parsing_block_confidence_requires_matching_located_text_scores():
    payload = {
        "overall_ocr_res": {"rec_texts": ["合并利润表", "其他文字"], "rec_scores": [0.2, 0.99],
                            "rec_boxes": [[10, 10, 100, 20], [10, 30, 100, 40]]},
        "parsing_res_list": [
            {"block_label": "title", "block_content": "合并利润表", "block_bbox": [5, 5, 110, 25]},
            {"block_label": "text", "block_content": "无法对应", "block_bbox": [5, 25, 110, 45]},
        ],
    }
    blocks = normalize_paddle_result(payload, 1)
    assert blocks[0].confidence == pytest.approx(0.2)
    assert blocks[1].confidence == pytest.approx(0.7)


def test_ocr_preserves_other_tables_when_one_table_has_cell_results():
    payload = {
        "parsing_res_list": [
            {"block_id": "first", "block_label": "table", "block_content": "表一完整文本", "block_bbox": [0, 0, 100, 50]},
            {"block_id": "second", "block_label": "table", "block_content": "表二完整文本", "block_bbox": [0, 60, 100, 110]},
        ],
        "table_res_list": [{"table_ocr_pred": {"rec_texts": ["表一单元格"], "rec_scores": [0.9], "rec_boxes": [[0, 0, 20, 10]]}}],
    }
    blocks = normalize_paddle_result(payload, page_number=5)
    assert {block.text for block in blocks} == {"表一单元格", "表一完整文本", "表二完整文本"}


def test_chart_model_loads_only_after_page_layout_identifies_a_chart(tmp_path):
    from pypdf import PdfWriter
    pdf = tmp_path / "sample.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(pdf)
    calls = []
    class Pipeline:
        def __init__(self, chart):
            self.chart = chart
        def predict(self, path):
            if self.chart:
                return [{"parsing_res_list": [{"block_label": "chart", "block_content": "图表数值", "block_id": "chart"}]}]
            return [{"layout_det_res": {"boxes": [{"label": "chart"}]},
                     "parsing_res_list": [{"block_label": "text", "block_content": "正文", "block_id": "text"}]}]
    def factory(chart):
        calls.append(chart)
        return Pipeline(chart)
    backend = PaddleStructureBackend(pipeline_factory=factory)
    result = backend.extract_page(str(pdf), 1)
    assert calls == [False, True]
    assert any(block.label == "chart" and block.text == "图表数值" for block in result)


def test_chart_model_is_not_loaded_for_text_only_page(tmp_path):
    from pypdf import PdfWriter
    pdf = tmp_path / "sample.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(pdf)
    calls = []
    class Pipeline:
        def predict(self, path):
            return [{"parsing_res_list": [{"block_label": "text", "block_content": "正文", "block_id": "text"}]}]
    backend = PaddleStructureBackend(pipeline_factory=lambda chart: (calls.append(chart), Pipeline())[1])
    assert backend.extract_page(str(pdf), 1)[0].text == "正文"
    assert calls == [False]


def test_chart_model_failure_preserves_text_and_reports_missing_chart(tmp_path):
    from pypdf import PdfWriter
    pdf = tmp_path / "sample.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(pdf)
    class Pipeline:
        def predict(self, path):
            return [{"layout_det_res": {"boxes": [{"label": "chart"}]},
                     "parsing_res_list": [{"block_label": "text", "block_content": "正文", "block_id": "text"}]}]
    def factory(chart):
        if chart:
            raise RuntimeError("chart unavailable")
        return Pipeline()
    blocks = PaddleStructureBackend(pipeline_factory=factory).extract_page(str(pdf), 1)
    assert any(block.text == "正文" for block in blocks)
    assert any(block.label == "chart_unavailable" for block in blocks)


def test_chart_page_emits_basic_blocks_before_loading_chart_model(tmp_path):
    from pypdf import PdfWriter
    pdf = tmp_path / "sample.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(pdf)
    received = []
    class Pipeline:
        def predict(self, path):
            return [{"layout_det_res": {"boxes": [{"label": "chart"}]},
                     "parsing_res_list": [{"block_label": "text", "block_content": "正文"}]}]
    def factory(chart):
        if chart:
            assert received and received[0][0].text == "正文"
            raise RuntimeError("missing")
        return Pipeline()
    backend = PaddleStructureBackend(pipeline_factory=factory)
    blocks = backend.extract_page_with_partial(str(pdf), 1, received.append)
    assert received and any(block.label == "chart_unavailable" for block in blocks)


def test_later_chart_without_output_is_reported(tmp_path):
    from pypdf import PdfWriter
    pdf = tmp_path / "sample.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(pdf)
    class Pipeline:
        def predict(self, path):
            return [{"layout_det_res": {"boxes": [{"label": "chart"}]}, "parsing_res_list": []}]
    backend = PaddleStructureBackend(pipeline=Pipeline())
    backend._chart_enabled = True
    assert any(block.label == "chart_unavailable" for block in backend.extract_page(str(pdf), 1))


def test_partial_chart_output_preserves_results_and_reports_missing_chart(tmp_path):
    from pypdf import PdfWriter
    pdf = tmp_path / "sample.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(pdf)
    class Pipeline:
        def __init__(self, chart):
            self.chart = chart
        def predict(self, path):
            return [{"layout_det_res": {"boxes": [{"label": "chart"}, {"label": "chart"}]},
                     "parsing_res_list": ([{"block_label": "chart", "block_content": "图一结果"}]
                                          if self.chart else [{"block_label": "text", "block_content": "正文"}])}]
    backend = PaddleStructureBackend(pipeline_factory=Pipeline)
    blocks = backend.extract_page(str(pdf), 1)
    assert any(block.label == "chart" and block.text == "图一结果" for block in blocks)
    assert any(block.label == "chart_unavailable" for block in blocks)


def test_default_backend_is_lazy_and_explains_optional_install(monkeypatch):
    """未安装重依赖不能影响导入，只有真正调用 OCR 时才给出安装说明。"""
    import financial_report_fetcher.evidence.ocr as ocr_module

    def missing_paddle(name):
        assert name == "paddleocr"
        raise ModuleNotFoundError("paddleocr")

    monkeypatch.setattr(ocr_module.importlib, "import_module", missing_paddle)
    engine = PaddleStructureEngine(backend=PaddleStructureBackend())

    with pytest.raises(OcrUnavailable, match="requirements-ocr.txt"):
        engine.enrich("report.pdf", "r1", [1])


@pytest.mark.parametrize("pages", [[0], [-1]])
def test_ocr_rejects_non_positive_page_numbers(pages):
    """页码必须使用从 1 开始的 PDF 语义。"""
    with pytest.raises(ValueError, match="页码"):
        PaddleStructureEngine(backend=FakeBackend({})).enrich("report.pdf", "r1", pages)
