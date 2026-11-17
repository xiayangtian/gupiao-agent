"""PDF 逐页提取与定向 OCR 触发评分测试。"""

import hashlib

import pytest

from financial_report_fetcher.evidence.document import DocumentExtractor, _default_visual_ratio, score_page


@pytest.mark.parametrize(
    ("text", "visual_ratio", "expected"),
    [
        ("\ufffd" * 80, 0.1, True),
        ("年度报告" * 100, 0.05, False),
        ("12 34 56", 0.85, True),
    ],
)
def test_page_quality_controls_targeted_ocr(text, visual_ratio, expected):
    """低文字量、乱码或高视觉占比页面才进入 OCR 候选。"""
    page = score_page(1, text, visual_area_ratio=visual_ratio, min_chars=120)

    assert page.needs_ocr is expected
    assert 0.0 <= page.quality_score <= 1.0


def test_page_quality_does_not_count_normal_line_breaks_as_garbled_text():
    """换行和制表符是正常布局字符，不能被当成乱码。"""
    page = score_page(
        2,
        ("营业收入\t100\n净利润\t20\n" * 30),
        visual_area_ratio=0.05,
        min_chars=120,
    )

    assert page.abnormal_char_ratio == 0.0
    assert page.needs_ocr is False
    assert page.table_alignment_score > 0.0


class FakePage:
    def __init__(self, text, image_count=0):
        self._text = text
        self.images = [object()] * image_count

    def extract_text(self):
        return self._text


class FakeReader:
    def __init__(self, pages):
        self.pages = pages


def test_document_extractor_keeps_full_pages_numbers_and_pdf_hash(tmp_path):
    """逐页结果不得沿用旧分析器的 15000 字符截断。"""
    pdf = tmp_path / "report.pdf"
    raw_pdf = b"fake-pdf-content"
    pdf.write_bytes(raw_pdf)
    long_text = "经营情况" * 5000
    reader = FakeReader([FakePage(long_text), FakePage(None, image_count=1)])
    extractor = DocumentExtractor(reader_factory=lambda _path: reader, min_chars=120)

    result = extractor.extract(str(pdf), "600900:2025-12-31:annual")

    assert result.report_id == "600900:2025-12-31:annual"
    assert result.pdf_hash == hashlib.sha256(raw_pdf).hexdigest()
    assert [page.page_number for page in result.pages] == [1, 2]
    assert result.pages[0].text == long_text
    assert len(result.pages[0].text) > 15000
    assert result.pages[1].text == ""
    assert result.pages[1].needs_ocr is True


def test_document_extractor_uses_injected_visual_estimator(tmp_path):
    """布局层可替换估算器必须真正影响 OCR 判定。"""
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"pdf")
    page = FakePage("年度报告" * 100)
    extractor = DocumentExtractor(
        reader_factory=lambda _path: FakeReader([page]),
        visual_ratio_estimator=lambda _page: 0.9,
        min_chars=120,
    )

    result = extractor.extract(str(pdf), "r1")

    assert result.pages[0].visual_area_ratio == 0.9
    assert result.pages[0].needs_ocr is True


def test_visual_image_area_triggers_ocr_even_with_enough_text():
    class ImagePage:
        cropbox = [0, 0, 100, 100]
        def get(self, key, default=None):
            return {"/XObject": {"/I": {"/Subtype": "/Image"}}} if key == "/Resources" else default
        def extract_text(self, visitor_operand_before=None):
            visitor_operand_before(b"Do", ["/I"], [40, 0, 0, 25, 10, 10], None)
            return "正文" * 100

    ratio = _default_visual_ratio(ImagePage())
    assert ratio == pytest.approx(0.1)
    assert score_page(1, "正文" * 100, ratio, 120).needs_ocr


def test_small_icon_does_not_trigger_visual_ocr():
    assert not score_page(1, "正文" * 100, 0.0025, 120).needs_ocr


def test_off_page_image_does_not_count_as_visible_area():
    class ImagePage:
        cropbox = [0, 0, 100, 100]
        def get(self, key, default=None):
            return {"/XObject": {"/I": {"/Subtype": "/Image"}}} if key == "/Resources" else default
        def extract_text(self, visitor_operand_before=None):
            visitor_operand_before(b"Do", ["/I"], [40, 0, 0, 40, 200, 200], None)
            return "正文" * 100

    assert _default_visual_ratio(ImagePage()) == 0


def test_visual_area_is_measured_from_a_real_pdf_image(tmp_path):
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=100)
    image = DecodedStreamObject()
    image.set_data(b"\x00\x00\x00")
    image.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"),
                  NameObject("/Width"): NumberObject(1), NameObject("/Height"): NumberObject(1),
                  NameObject("/ColorSpace"): NameObject("/DeviceRGB"), NameObject("/BitsPerComponent"): NumberObject(8)})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): DictionaryObject({
        NameObject("/Im1"): writer._add_object(image)
    })})
    content = DecodedStreamObject()
    content.set_data(b"q 40 0 0 25 10 10 cm /Im1 Do Q")
    page[NameObject("/Contents")] = writer._add_object(content)
    path = tmp_path / "image.pdf"
    with path.open("wb") as output:
        writer.write(output)
    assert _default_visual_ratio(PdfReader(path).pages[0]) == pytest.approx(0.1)


def test_document_fragments_apply_page_transformation_matrix():
    class TransformedPage:
        def extract_text(self, visitor_text):
            matrix = [1, 0, 0, -1, 10, 800]
            visitor_text("表头", matrix, [1, 0, 0, 1, 100, 100], None, 12)
            visitor_text("数据", matrix, [1, 0, 0, 1, 100, 120], None, 12)
            return "表头\n数据"

    text, fragments = DocumentExtractor._page_text_and_fragments(TransformedPage())
    assert text == "表头\n数据"
    assert [(item.x, item.y) for item in fragments] == [(110, 700), (110, 680)]
