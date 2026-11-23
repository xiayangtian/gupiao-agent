import json
from dataclasses import replace
from decimal import Decimal
from threading import Event

import pytest

from financial_report_fetcher.analysis_config import AnalysisConfig
from financial_report_fetcher.analysis_pipeline import (
    AnalysisPipelineRequest,
    ProgressiveAnalysisPipeline,
)
from financial_report_fetcher.analysis_result import (
    QuickConclusion,
    QuickCorrection,
    QuickResult,
    load_analysis_document,
)
from financial_report_fetcher.evidence.document import (
    DocumentExtraction,
    DocumentPage,
    DocumentTextFragment,
)
from financial_report_fetcher.evidence.models import (
    EntityScope,
    EvidenceRecord,
    SourceLocator,
    SourceType,
    VerificationState,
)
from financial_report_fetcher.evidence.resolver import EvidenceResolver
from financial_report_fetcher.evidence.structured import StructuredFetchResult
from financial_report_fetcher.visualizations import (
    VisualizationBundle,
    VisualizationCard,
    VisualizationRow,
    validate_visualization_payload,
)
from financial_report_fetcher.insights import (
    InsightCandidate,
    InsightFinding,
    InsightPlanner,
    InsightScore,
    InsightScorer,
    InsightSection,
)


def _record(record_id="e1", *, source_type=SourceType.STRUCTURED, page=None):
    return EvidenceRecord(
        report_id="600900:2025-12-31:annual",
        entity_scope=EntityScope.CONSOLIDATED,
        fact_name="revenue",
        value=Decimal("100"),
        unit="元",
        currency="CNY",
        period="2025-12-31",
        source_type=source_type,
        source_locator=SourceLocator(provider="fake", page=page, record_id=record_id),
        extraction_confidence=0.95,
        verification_state=VerificationState.SINGLE_SOURCE,
        content_hash=record_id,
        parser_version="fake-v1",
        text="营业收入 100 元",
    )


class FakeGateway:
    def fetch(self, company_code, period, report_id):
        return StructuredFetchResult([_record()], ["fake"], {})


class FakeExtractor:
    def extract(self, pdf_path, report_id):
        return DocumentExtraction(
            report_id=report_id,
            pdf_hash="a" * 64,
            pages=(DocumentPage(1, "原生文本", 4, 0, 0, 0.8, 0.4, True),),
        )


class CellExtractor:
    """返回带定位表头的报表页，使管线只能从本期列产生单元格证据。"""

    def extract(self, pdf_path, report_id):
        return DocumentExtraction(
            report_id=report_id,
            pdf_hash="b" * 64,
            pages=(DocumentPage(
                1, "合并现金流量表", 9, 0, 0.5, 0.5, 0.9, False,
                fragments=(
                    DocumentTextFragment("项目", 80, 700),
                    DocumentTextFragment("2025年12月31日 本期", 300, 700),
                    DocumentTextFragment("上期", 330, 700),
                    DocumentTextFragment("经营活动现金流净额", 80, 680),
                    DocumentTextFragment("100", 300, 680),
                    DocumentTextFragment("90", 330, 680),
                    DocumentTextFragment("投资活动现金流净额", 80, 660),
                    DocumentTextFragment("50", 300, 660),
                    DocumentTextFragment("40", 330, 660),
                ),
            ),),
        )


class FakeOcr:
    def __init__(self):
        self.calls = []

    def enrich(self, pdf_path, report_id, pages):
        self.calls.append(tuple(pages))
        return [_record("ocr-1", source_type=SourceType.OCR_TEXT, page=pages[0])]


class FakeQuickAnalyzer:
    def analyze(self, records, interests):
        evidence_id = records[0].stable_id
        return QuickResult(conclusions=[QuickConclusion(
            conclusion_id="q1",
            claim="收入保持增长",
            key_data="100 元",
            significance="经营稳定",
            evidence_ids=(evidence_id,),
            verification_state=records[0].verification_state,
        )])

    def correct(self, quick, records):
        return [QuickCorrection("q1", "100 元", "101 元", "OCR 补充", (records[-1].stable_id,))]


class FakeInsightAnalyzer:
    def __init__(self):
        self.fail_ids = set()

    def analyze(self, candidate, records, interests):
        if candidate.candidate_id in self.fail_ids:
            raise RuntimeError("theme failed")
        score = InsightScore(30, 25, candidate.materiality_score, candidate.clarity_score, 10)
        finding = InsightFinding("有披露内容", "对投资判断重要", candidate.evidence_ids, ("重要",))
        return InsightSection(
            candidate.candidate_id,
            candidate.title,
            candidate.summary,
            (finding, finding, finding),
            score,
            VerificationState.VERIFIED,
        )


def test_pdf_records_assign_entity_scope_from_statement_page_title():
    """PDF 正文页归属报告主体；母公司报表页识别为母公司口径。"""
    extraction = DocumentExtraction(
        report_id="600900:2025-12-31:annual",
        pdf_hash="b" * 64,
        pages=(
            DocumentPage(1, "合并资产负债表\n单位：元", 12, 0, 0.5, 0.5, 0.9, False),
            DocumentPage(2, "母公司资产负债表\n单位：元", 12, 0, 0.5, 0.5, 0.9, False),
            DocumentPage(3, "第三节 管理层讨论与分析\n公司营业收入增长。", 30, 0, 0.4, 0.4, 0.9, False),
        ),
    )

    records = ProgressiveAnalysisPipeline.pdf_records(extraction, "2025-12-31")

    assert [record.entity_scope for record in records] == [
        EntityScope.CONSOLIDATED,
        EntityScope.PARENT,
        EntityScope.CONSOLIDATED,
    ]


def test_pdf_page_with_both_statement_scopes_is_not_assigned_to_one():
    extraction = DocumentExtraction("report", "a" * 64, (
        DocumentPage(1, "合并现金流量表\n现金流量净额 100\n母公司现金流量表\n现金流量净额 50", 40, 0, .5, .5, .9, False),
    ))
    records = ProgressiveAnalysisPipeline.pdf_records(extraction, "2025-12-31")
    assert records[0].entity_scope is EntityScope.UNKNOWN
    assert EvidenceResolver().resolve(records).records[0].verification_state is VerificationState.UNKNOWN_SCOPE


def test_pdf_page_containing_prior_statement_end_and_parent_start_has_unknown_scope():
    extraction = DocumentExtraction("report", "a" * 64, (
        DocumentPage(1, "经营活动现金流量净额 100\n公司负责人：某某\n母公司现金流量表\n现金流量净额 50", 40, 0, .5, .5, .9, False),
    ))
    assert ProgressiveAnalysisPipeline.pdf_records(extraction, "2025-12-31")[0].entity_scope is EntityScope.UNKNOWN


def test_catalog_preserves_known_financial_period_start_and_basis():
    record = replace(_record(), period_basis="single_quarter", period_start="2025-10-01")
    catalog = ProgressiveAnalysisPipeline._catalog([record])
    reference = catalog[record.stable_id]
    payload = reference.to_dict()
    assert payload["period_start"] == "2025-10-01"
    assert payload["period_basis"] == "single_quarter"
    from financial_report_fetcher.analysis_result import EvidenceReference
    assert EvidenceReference.from_dict(payload) == reference


def _positioned_current_period_extraction(pdf_hash: str) -> DocumentExtraction:
    return DocumentExtraction(
        report_id="600900:2025-12-31:annual",
        pdf_hash=pdf_hash,
        pages=(DocumentPage(
            1, "合并现金流量表", 7, 0, 0.5, 0.5, 0.9, False,
            fragments=(
                DocumentTextFragment("项目", 80, 700),
                DocumentTextFragment("2025年12月31日 本期", 300, 700),
                DocumentTextFragment("2024年12月31日 上期", 330, 700),
                DocumentTextFragment("经营活动现金流净额", 80, 680),
                DocumentTextFragment("100", 300, 680),
                DocumentTextFragment("90", 330, 680),
                DocumentTextFragment("—", 330, 680),
            ),
        ),),
    )


def test_visualization_cell_evidence_comes_only_from_the_positioned_current_period_column():
    extraction = _positioned_current_period_extraction("d" * 64)

    cells = ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-12-31")

    assert len(cells) == 1
    assert "100" in cells[0].text
    assert "90" not in cells[0].text  # 上期列绝不进入本期单元格证据上下文。
    assert "—" not in cells[0].text
    assert "经营活动现金流净额" in cells[0].text
    assert cells[0].source_locator.bbox is not None


def test_page_level_pdf_evidence_cannot_back_structure_visualization_rows():
    """整页文本没有本期列坐标，绝不能作为结构图数据行的证据。"""
    extraction = _positioned_current_period_extraction("d" * 64)
    pages = ProgressiveAnalysisPipeline.pdf_records(extraction, "2025-12-31")

    assert [record.fact_name for record in pages] == ["pdf_page_1"]
    assert not [
        record for record in pages if record.raw_field_name == "current_period_pdf_cell"
    ]
    rejected = validate_visualization_payload(
        {"cards": [{
            "id": "cash_flow_structure", "topic_id": "cash", "title": "现金流结构",
            "kind": "cash_flow", "rows": [
                {"metric_id": "operating_cash_flow", "label": "经营活动现金流净额",
                 "value": 1, "unit": "亿元", "direction": "inflow",
                 "evidence_ids": [pages[0].stable_id]},
                {"metric_id": "investing_cash_flow", "label": "投资活动现金流净额",
                 "value": -1, "unit": "亿元", "direction": "outflow",
                 "evidence_ids": [pages[0].stable_id]},
            ],
        }]},
        period="2025-12-31", allowed_pdf_evidence={record.stable_id: record for record in pages},
    )
    assert rejected.cards[0].status == "unavailable"


def test_current_period_cells_never_cross_into_the_next_statement_table():
    """同页相邻报表的数据行只能归最近的上方表头，且表头行本身不是数据行。"""
    extraction = DocumentExtraction(
        report_id="600900:2025-12-31:annual",
        pdf_hash="7" * 64,
        pages=(DocumentPage(
            1, "合并现金流量表", 7, 0, 0.5, 0.5, 0.9, False,
            fragments=(
                DocumentTextFragment("项目", 80, 700),
                DocumentTextFragment("2025年12月31日 本期", 300, 700),
                DocumentTextFragment("上期", 330, 700),
                DocumentTextFragment("经营活动现金流净额", 80, 680),
                DocumentTextFragment("100", 300, 680),
                DocumentTextFragment("90", 330, 680),
                DocumentTextFragment("项目", 80, 600),
                DocumentTextFragment("2025年12月31日 本期", 300, 600),
                DocumentTextFragment("上期", 330, 600),
                DocumentTextFragment("投资活动现金流净额", 80, 580),
                DocumentTextFragment("555", 300, 580),
                DocumentTextFragment("444", 330, 580),
            ),
        ),),
    )

    cells = ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-12-31")

    assert len(cells) == 2
    operation = [cell for cell in cells if "经营活动现金流净额" in cell.text]
    investment = [cell for cell in cells if "投资活动现金流净额" in cell.text]
    assert len(operation) == 1 and len(investment) == 1
    assert "555" not in operation[0].text
    assert "100" in operation[0].text
    assert investment[0].source_locator.bbox[3] == 600


def test_row_label_column_left_edge_uses_the_known_table_column():
    """行名列左边界来自表格已知最左列，不能反射列宽把表格左侧标记并入行名。"""
    extraction = DocumentExtraction(
        report_id="600900:2025-12-31:annual",
        pdf_hash="8" * 64,
        pages=(DocumentPage(
            1, "合并利润表", 6, 0, 0.5, 0.5, 0.9, False,
            fragments=(
                DocumentTextFragment("项目", 80, 700),
                DocumentTextFragment("本期", 300, 700),
                DocumentTextFragment("上期", 330, 700),
                DocumentTextFragment("*", 20, 680),
                DocumentTextFragment("营业收入", 80, 680),
                DocumentTextFragment("100", 300, 680),
                DocumentTextFragment("90", 330, 680),
            ),
        ),),
    )

    cells = ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-12-31")

    assert len(cells) == 1
    assert "营业收入" in cells[0].text
    assert "100" in cells[0].text
    assert "*" not in cells[0].text


def test_current_period_header_matches_unpadded_chinese_dates():
    """表头写成“2025年6月30日”时也必须归一到报告期，不能静默丢失覆盖。"""
    extraction = DocumentExtraction(
        report_id="600900:2025-06-30:semi_annual",
        pdf_hash="9" * 64,
        pages=(DocumentPage(
            1, "合并利润表", 6, 0, 0.5, 0.5, 0.9, False,
            fragments=(
                DocumentTextFragment("项目", 80, 700),
                DocumentTextFragment("2025年6月30日", 300, 700),
                DocumentTextFragment("2024年6月30日", 330, 700),
                DocumentTextFragment("营业收入", 80, 680),
                DocumentTextFragment("100", 300, 680),
                DocumentTextFragment("90", 330, 680),
            ),
        ),),
    )

    cells = ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-06-30")

    assert len(cells) == 1
    assert cells[0].period == "2025-06-30"
    assert "100" in cells[0].text
    assert "90" not in cells[0].text


def test_current_period_evidence_excludes_prior_numeric_column_left_of_current_column():
    """行名必须来自表头识别的标签列，不能把左侧上期数值传给模型。"""
    extraction = DocumentExtraction(
        report_id="600900:2025-12-31:annual",
        pdf_hash="f" * 64,
        pages=(DocumentPage(
            1, "合并利润表", 6, 0, 0.5, 0.5, 0.9, False,
            fragments=(
                DocumentTextFragment("项目", 80, 700),
                DocumentTextFragment("上期", 220, 700),
                DocumentTextFragment("2025年12月31日 本期", 300, 700),
                DocumentTextFragment("附注", 380, 700),
                DocumentTextFragment("营业收入", 80, 680),
                DocumentTextFragment("90", 220, 680),
                DocumentTextFragment("100", 300, 680),
                DocumentTextFragment("—", 380, 680),
            ),
        ),),
    )

    cells = ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-12-31")

    assert len(cells) == 1
    assert "营业收入" in cells[0].text
    assert "100" in cells[0].text
    assert "90" not in cells[0].text
    assert "—" not in cells[0].text


def test_current_period_evidence_is_not_created_without_recognized_row_label_geometry():
    extraction = DocumentExtraction(
        report_id="600900:2025-12-31:annual",
        pdf_hash="1" * 64,
        pages=(DocumentPage(
            1, "合并利润表", 6, 0, 0.5, 0.5, 0.9, False,
            fragments=(
                DocumentTextFragment("序号", 80, 700),
                DocumentTextFragment("上期", 220, 700),
                DocumentTextFragment("2025年12月31日 本期", 300, 700),
                DocumentTextFragment("附注", 380, 700),
                DocumentTextFragment("营业收入", 80, 680),
                DocumentTextFragment("90", 220, 680),
                DocumentTextFragment("100", 300, 680),
            ),
        ),),
    )

    assert not ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-12-31")


def test_current_period_evidence_rejects_row_number_as_financial_label():
    """“行次”只标识行号，不能替代已验证的财务项目名称列。"""
    extraction = DocumentExtraction(
        report_id="600900:2025-12-31:annual",
        pdf_hash="2" * 64,
        pages=(DocumentPage(
            1, "合并利润表", 6, 0, 0.5, 0.5, 0.9, False,
            fragments=(
                DocumentTextFragment("行次", 80, 700),
                DocumentTextFragment("上期", 220, 700),
                DocumentTextFragment("2025年12月31日 本期", 300, 700),
                DocumentTextFragment("附注", 380, 700),
                DocumentTextFragment("1", 80, 680),
                DocumentTextFragment("90", 220, 680),
                DocumentTextFragment("100", 300, 680),
                DocumentTextFragment("—", 380, 680),
            ),
        ),),
    )

    assert not ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-12-31")


def test_visualization_evidence_rejects_increase_column_and_numeric_label():
    def extraction(header, label):
        return DocumentExtraction(
            report_id="600900:2025-12-31:annual", pdf_hash="a" * 64,
            pages=(DocumentPage(1, "合并资产负债表", 6, 0, 0.5, 0.5, 0.9, False,
                fragments=(DocumentTextFragment("项目", 80, 700),
                           DocumentTextFragment(header, 300, 700),
                           DocumentTextFragment("上期", 330, 700),
                           DocumentTextFragment(label, 80, 680),
                           DocumentTextFragment("100", 300, 680))),),
        )
    assert not ProgressiveAnalysisPipeline.visualization_cell_records(extraction("本期增加金额", "存货"), "2025-12-31")
    assert not ProgressiveAnalysisPipeline.visualization_cell_records(extraction("本期", "123"), "2025-12-31")


def test_visualization_evidence_rejects_unclassified_notes_table():
    extraction = DocumentExtraction(
        report_id="600900:2025-12-31:annual", pdf_hash="b" * 64,
        pages=(DocumentPage(1, "附注：明细变动表", 6, 0, 0.5, 0.5, 0.9, False,
            fragments=(DocumentTextFragment("项目", 80, 700),
                       DocumentTextFragment("期末余额", 300, 700),
                       DocumentTextFragment("上期", 330, 700),
                       DocumentTextFragment("合计", 80, 680),
                       DocumentTextFragment("100", 300, 680))),),
    )
    assert not ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-12-31")


def test_split_date_header_recovers_named_current_period_cell():
    extraction = DocumentExtraction(
        report_id="600900:2025-12-31:annual", pdf_hash="c" * 64,
        pages=(DocumentPage(1, "合并资产负债表\n单位：元 币种：人民币", 80, 0, 0.5, 0, 0.9, False,
            fragments=(DocumentTextFragment("项目", 147, 700), DocumentTextFragment("附注", 249, 700),
                       DocumentTextFragment("2025", 308, 700), DocumentTextFragment("年", 332, 700),
                       DocumentTextFragment("12", 345, 700), DocumentTextFragment("月", 358, 700),
                       DocumentTextFragment("31", 372, 700), DocumentTextFragment("日", 385, 700),
                       DocumentTextFragment("2024", 432, 700), DocumentTextFragment("年", 456, 700),
                       DocumentTextFragment("12", 469, 700), DocumentTextFragment("月", 482, 700),
                       DocumentTextFragment("31", 495, 700), DocumentTextFragment("日", 509, 700),
                       DocumentTextFragment("货币资金", 100, 680), DocumentTextFragment("七、1", 250, 680),
                       DocumentTextFragment("4,585,856,068.06", 326, 680), DocumentTextFragment("6,572,724,404.32", 447, 680))),),
    )
    cells = ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-12-31")
    assert len(cells) == 1
    assert "货币资金" in cells[0].text and "4,585,856,068.06" in cells[0].text
    assert "6,572,724,404.32" not in cells[0].text
    wrong_period = replace(extraction, pages=(replace(extraction.pages[0], text="合并资产负债表\n单位：元 币种：人民币"),))
    assert not ProgressiveAnalysisPipeline.visualization_cell_records(wrong_period, "2024-12-31")
    missing_unit = replace(extraction, pages=(replace(extraction.pages[0], text="合并资产负债表"),))
    assert not ProgressiveAnalysisPipeline.visualization_cell_records(missing_unit, "2025-12-31")
    ambiguous_page = replace(extraction.pages[0], fragments=extraction.pages[0].fragments + (DocumentTextFragment("999", 340, 680),))
    assert not ProgressiveAnalysisPipeline.visualization_cell_records(replace(extraction, pages=(ambiguous_page,)), "2025-12-31")


def test_split_annual_header_requires_explicit_full_year_period():
    page = DocumentPage(1, "合并利润表\n2025年1—12月\n单位：元 币种：人民币", 60, 0, 0.5, 0, 0.9, False,
        fragments=(DocumentTextFragment("项目", 169, 700), DocumentTextFragment("附注", 287, 700),
                   DocumentTextFragment("2025", 348, 700), DocumentTextFragment("年度", 372, 700),
                   DocumentTextFragment("2024", 457, 700), DocumentTextFragment("年度", 481, 700),
                   DocumentTextFragment("其中：营业收入", 89, 680),
                   DocumentTextFragment("100", 332, 680), DocumentTextFragment("90", 446, 680)))
    extraction = DocumentExtraction("600900:2025-12-31:annual", "d" * 64, (page,))
    cells = ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-12-31")
    assert len(cells) == 1 and "营业收入 100" in cells[0].text
    assert "90" not in cells[0].text
    half_year = replace(page, text="合并利润表\n2025年1—6月\n单位：元 币种：人民币")
    assert not ProgressiveAnalysisPipeline.visualization_cell_records(replace(extraction, pages=(half_year,)), "2025-12-31")


def test_continued_statement_uses_only_immediately_preceding_unfinished_table():
    header = DocumentPage(1, "合并现金流量表\n2025年1—12月\n单位：元 币种：人民币\n项目 附注 2025年度 2024年度", 60, 0, 0.5, 0, 0.9, False,
        fragments=(DocumentTextFragment("项目", 170, 700), DocumentTextFragment("附注", 289, 700),
                   DocumentTextFragment("2025年度", 353, 700), DocumentTextFragment("2024年度", 461, 700),
                   DocumentTextFragment("销售现金", 100, 680), DocumentTextFragment("100", 338, 680),
                   DocumentTextFragment("90", 446, 680)))
    continuation = DocumentPage(2, "经营活动产生的现金流量净额 80 70", 30, 0, 0.5, 0, 0.9, False,
        fragments=(DocumentTextFragment("经营活动产生的现金流量净额", 120, 600),
                   DocumentTextFragment("80", 338, 600.2), DocumentTextFragment("70", 446, 600.2)))
    extraction = DocumentExtraction("600900:2025-12-31:annual", "e" * 64, (header, continuation))
    cells = ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-12-31")
    continued = [cell for cell in cells if cell.source_locator.page == 2]
    assert len(continued) == 1 and continued[0].value == 80
    assert continued[0].source_locator.section == "表头第1页"
    assert "第1页" in continued[0].text and "70" not in continued[0].text
    for changed in (
        replace(continuation, text=continuation.text + "\n母公司现金流量表"),
        replace(continuation, page_number=3),
        replace(continuation, fragments=(continuation.fragments[0], DocumentTextFragment("80", 385, 600), continuation.fragments[2])),
        replace(continuation, fragments=continuation.fragments + (DocumentTextFragment("81", 340, 600),)),
    ):
        assert not [c for c in ProgressiveAnalysisPipeline.visualization_cell_records(replace(extraction, pages=(header, changed)), "2025-12-31") if c.source_locator.page == changed.page_number]
    ended = replace(header, text=header.text + "\n公司负责人：某某")
    assert not [c for c in ProgressiveAnalysisPipeline.visualization_cell_records(replace(extraction, pages=(ended, continuation)), "2025-12-31") if c.source_locator.page == 2]


def test_pdf_records_without_positioned_current_period_header_do_not_create_visualization_evidence():
    extraction = DocumentExtraction(
        report_id="600900:2025-12-31:annual", pdf_hash="e" * 64,
        pages=(DocumentPage(1, "合并现金流量表\\n本期 100 上期 90", 20, 0, 0.5, 0.5, 0.9, False),),
    )
    assert not ProgressiveAnalysisPipeline.visualization_cell_records(extraction, "2025-12-31")


def test_pdf_records_resolve_to_single_source_when_scope_is_known():
    """主体已知的 PDF 页不再被降级为 unknown，可参与单源引用。"""
    extraction = DocumentExtraction(
        report_id="600900:2025-12-31:annual",
        pdf_hash="c" * 64,
        pages=(
            DocumentPage(1, "合并利润表\n营业收入增长。", 14, 0, 0.5, 0.5, 0.9, False),
        ),
    )

    records = ProgressiveAnalysisPipeline.pdf_records(extraction, "2025-12-31")
    resolved = EvidenceResolver().resolve(records)

    assert resolved.records
    assert all(
        record.verification_state is VerificationState.SINGLE_SOURCE
        for record in resolved.records
    )
    assert VerificationState.UNKNOWN_SCOPE not in {
        record.verification_state for record in resolved.records
    }


def test_document_catalog_persists_stable_evidence_display_metadata(tmp_path):
    """前端统一证据区必须从真实 document payload 得到可读标签和摘录。"""
    pipeline, _ = _pipeline(tmp_path)
    record = _record("pdf-12", source_type=SourceType.PDF_TEXT, page=12)

    document = pipeline._new_document(_request(), QuickResult(), [record]).to_dict()
    reference = document["evidence_catalog"][record.stable_id]

    assert reference["fact_name"] == "revenue"
    assert reference["label"] == "PDF · 第 12 页"
    assert reference["excerpt"] == "营业收入 100 元"


class FakeStructureVisualizer:
    def __init__(self, *, fail=False, result=None):
        self.fail = fail
        self.result = result
        self.calls = []

    def analyze(self, records, period, topic_ids):
        self.calls.append((records, period, topic_ids))
        if self.fail:
            raise RuntimeError("visualization failed")
        if self.result is not None:
            return self.result
        topic_id = topic_ids["cash_flow_structure"]
        return VisualizationBundle(version=1, cards=(VisualizationCard(
            id="cash_flow_structure",
            topic_id=topic_id,
            title="现金流结构",
            kind="cash_flow",
            status="partial",
            unavailable_reason=None,
            rows=(
                VisualizationRow(
                    "operating_cash_flow", "经营活动现金流净额", 12.0, "亿元", "inflow", ("pdf",),
                ),
                VisualizationRow(
                    "investing_cash_flow", "投资活动现金流净额", -3.0, "亿元", "outflow", ("pdf",),
                ),
            ),
        ),))


class RecordingQuickAnalyzer(FakeQuickAnalyzer):
    def __init__(self):
        self.record_sets = []

    def analyze(self, records, interests):
        self.record_sets.append(list(records))
        return super().analyze(records, interests)


class RecordingInsightAnalyzer(FakeInsightAnalyzer):
    def __init__(self):
        super().__init__()
        self.record_sets = []

    def analyze(self, candidate, records, interests):
        self.record_sets.append(list(records))
        return super().analyze(candidate, records, interests)


class ReferencingStructureVisualizer:
    """只引用传入单元格证据的结构图实现，用于验证目录写入范围。"""

    def __init__(self, row_evidence_index=0):
        self.row_evidence_index = row_evidence_index
        self.calls = []

    def analyze(self, records, period, topic_ids):
        self.calls.append(list(records))
        evidence_id = records[self.row_evidence_index].stable_id
        return VisualizationBundle(version=1, cards=(VisualizationCard(
            id="cash_flow_structure",
            topic_id=topic_ids["cash_flow_structure"],
            title="现金流结构",
            kind="cash_flow",
            status="partial",
            unavailable_reason=None,
            rows=(
                VisualizationRow(
                    "operating_cash_flow", "经营活动现金流净额", 12.0, "亿元", "inflow",
                    (evidence_id,),
                ),
                VisualizationRow(
                    "investing_cash_flow", "投资活动现金流净额", -3.0, "亿元", "outflow",
                    (evidence_id,),
                ),
            ),
        ),))


def _pipeline(
    tmp_path,
    structure_visualizer=None,
    extractor=None,
    quick_analyzer=None,
    insight_analyzer=None,
):
    analyzer = insight_analyzer or FakeInsightAnalyzer()
    planner = InsightPlanner(lambda records, interests: [
        {
            "candidate_id": item,
            "title": item,
            "summary": "摘要",
            "interest_tags": ["现金流"],
            "evidence_ids": [next(iter(records))],
            "materiality_score": 20,
            "clarity_score": 15,
        }
        for item in ("growth-quality", "cash-risk")
    ])
    pipeline = ProgressiveAnalysisPipeline(
        structured_gateway=FakeGateway(),
        document_extractor=extractor or FakeExtractor(),
        ocr_engine=FakeOcr(),
        resolver=EvidenceResolver(),
        insight_planner=planner,
        insight_scorer=InsightScorer(),
        quick_analyzer=quick_analyzer or FakeQuickAnalyzer(),
        insight_analyzer=analyzer,
        structure_visualizer=structure_visualizer,
        output_dir=str(tmp_path),
        config=AnalysisConfig(detail_score_threshold=70),
    )
    return pipeline, analyzer


def _request():
    return AnalysisPipelineRequest(
        analysis_id="analysis-1",
        report_id="600900:2025-12-31:annual",
        company_code="600900",
        company_name="长江电力",
        period="2025-12-31",
        pdf_path="report.pdf",
        interests=("现金流",),
    )


def test_pipeline_close_releases_ocr_backend_and_executors(tmp_path):
    class ClosableOcr(FakeOcr):
        def __init__(self):
            super().__init__()
            self.closed = False
        def close(self):
            self.closed = True
    pipeline, _ = _pipeline(tmp_path)
    pipeline.ocr_engine = ClosableOcr()
    pipeline.close()
    assert pipeline.ocr_engine.closed
    with pytest.raises(RuntimeError):
        pipeline.ocr_executor.submit(lambda: None)


def test_new_analysis_persists_financial_validation_version(tmp_path):
    pipeline, _ = _pipeline(tmp_path)
    result = pipeline.run(_request(), lambda *_: None, Event())
    assert result.to_dict()["financial_validation_version"] == 2
    assert load_analysis_document(tmp_path / "analysis-1.json").to_dict()["financial_validation_version"] == 2


def test_ocr_page_failure_keeps_completed_sections_but_marks_report_partial(tmp_path):
    class FailedOcr:
        def enrich(self, pdf_path, report_id, pages):
            raise RuntimeError("OCR unavailable")

    pipeline, _ = _pipeline(tmp_path)
    pipeline.ocr_engine = FailedOcr()
    events = []
    result = pipeline.run(_request(), lambda kind, data: events.append((kind, data)), Event())
    assert result.stage == "partial"
    assert result.quick is not None
    assert any(error.stage == "ocr" and error.item_id == "1" for error in result.errors)
    assert events[-1][0] == "job.partial"


def test_missing_ocr_dependency_has_distinct_user_safe_error(tmp_path):
    from financial_report_fetcher.evidence.ocr import OcrUnavailable
    class MissingOcr:
        def enrich(self, pdf_path, report_id, pages):
            raise OcrUnavailable("internal install hint")
    pipeline, _ = _pipeline(tmp_path)
    pipeline.ocr_engine = MissingOcr()
    result = pipeline.run(_request(), lambda *_: None, Event())
    assert result.stage == "partial"
    assert any(error.code == "OCR_UNAVAILABLE" and error.item_id == "1" for error in result.errors)


def test_structured_provider_failure_preserves_results_and_marks_partial(tmp_path):
    class PartialGateway:
        def fetch(self, company_code, period, report_id):
            return StructuredFetchResult([_record()], ["fake"], {"other": "private provider error"})
    pipeline, _ = _pipeline(tmp_path)
    pipeline.structured_gateway = PartialGateway()
    events = []
    result = pipeline.run(_request(), lambda *args: events.append(args), Event())
    assert result.stage == "partial" and result.quick is not None
    assert any(error.code == "STRUCTURED_SOURCE_FAILED" and error.item_id == "other" for error in result.errors)
    quick_payload = next(payload for kind, payload in events if kind == "quick.ready")
    assert any(error["code"] == "STRUCTURED_SOURCE_FAILED" for error in quick_payload["errors"])
    assert "private provider error" not in json.dumps(result.to_dict(), ensure_ascii=False)
    assert events[-1][0] == "job.partial"
    persisted = load_analysis_document(tmp_path / "analysis-1.json")
    assert persisted.stage == "partial"
    assert any(error.code == "STRUCTURED_SOURCE_FAILED" for error in persisted.errors)


def test_no_structured_data_is_not_reported_as_fully_complete(tmp_path):
    class EmptyGateway:
        def fetch(self, company_code, period, report_id):
            return StructuredFetchResult([], [], {})
    pipeline, _ = _pipeline(tmp_path)
    pipeline.structured_gateway = EmptyGateway()
    result = pipeline.run(_request(), lambda *_: None, Event())
    assert result.stage == "partial" and result.quick is not None
    assert any(error.code == "STRUCTURED_NO_DATA" for error in result.errors)


def test_structured_gateway_exception_does_not_discard_pdf_quick_result(tmp_path):
    class BrokenGateway:
        def fetch(self, company_code, period, report_id):
            raise RuntimeError("private gateway failure")
    pipeline, _ = _pipeline(tmp_path)
    pipeline.structured_gateway = BrokenGateway()
    events = []
    result = pipeline.run(_request(), lambda *args: events.append(args), Event())
    assert result.stage == "partial" and result.quick is not None
    assert any(error.code == "STRUCTURED_SOURCE_FAILED" for error in result.errors)
    assert any(error.code == "STRUCTURED_NO_DATA" for error in result.errors)
    assert any(kind == "quick.ready" for kind, _ in events)
    assert "private gateway failure" not in json.dumps(result.to_dict(), ensure_ascii=False)


def test_pdf_extraction_failure_preserves_available_structured_quick_result(tmp_path):
    class BrokenExtractor:
        def extract(self, pdf_path, report_id):
            raise RuntimeError("private PDF path")
    pipeline, _ = _pipeline(tmp_path, extractor=BrokenExtractor())
    events = []
    result = pipeline.run(_request(), lambda *args: events.append(args), Event())
    assert result.stage == "partial" and result.quick is not None
    assert any(error.code == "PDF_EXTRACTION_FAILED" for error in result.errors)
    assert any(kind == "quick.ready" for kind, _ in events)
    assert not any(kind == "extraction.page_started" for kind, _ in events)
    assert "private PDF path" not in json.dumps(result.to_dict(), ensure_ascii=False)


def test_pdf_and_structured_source_failure_remains_failed(tmp_path):
    class BrokenExtractor:
        def extract(self, pdf_path, report_id):
            raise RuntimeError("failed")
    class EmptyGateway:
        def fetch(self, company_code, period, report_id):
            return StructuredFetchResult([], [], {})
    pipeline, _ = _pipeline(tmp_path, extractor=BrokenExtractor())
    pipeline.structured_gateway = EmptyGateway()
    with pytest.raises(RuntimeError):
        pipeline.run(_request(), lambda *_: None, Event())


@pytest.mark.parametrize("change", [{"report_id": "other-company"}, {"period": "2024-12-31"}])
def test_structured_records_for_wrong_report_are_not_used(change, tmp_path):
    class MismatchedGateway:
        def fetch(self, company_code, period, report_id):
            return StructuredFetchResult([replace(_record("wrong"), **change)], ["fake"], {})
    pipeline, _ = _pipeline(tmp_path)
    pipeline.structured_gateway = MismatchedGateway()
    result = pipeline.run(_request(), lambda *_: None, Event())
    assert result.stage == "partial"
    assert all(ref.source_type is not SourceType.STRUCTURED for ref in result.evidence_catalog.values())
    assert any(error.code == "STRUCTURED_SOURCE_FAILED" for error in result.errors)


def test_pdf_extraction_for_wrong_report_cannot_enter_evidence(tmp_path):
    class MismatchedExtractor:
        def extract(self, pdf_path, report_id):
            return replace(FakeExtractor().extract(pdf_path, report_id), report_id="other-report")
    pipeline, _ = _pipeline(tmp_path, extractor=MismatchedExtractor())
    result = pipeline.run(_request(), lambda *_: None, Event())
    assert result.stage == "partial" and any(error.code == "PDF_EXTRACTION_FAILED" for error in result.errors)
    assert all(ref.source_type is not SourceType.PDF_TEXT for ref in result.evidence_catalog.values())


def test_tushare_record_with_other_company_locator_is_excluded(tmp_path):
    class MismatchedGateway:
        def fetch(self, company_code, period, report_id):
            record = replace(_record("wrong"), source_locator=SourceLocator(
                provider="tushare", section="income", record_id="income:600519.SH:20251231:1"))
            return StructuredFetchResult([record], ["tushare"], {})
    pipeline, _ = _pipeline(tmp_path)
    pipeline.structured_gateway = MismatchedGateway()
    result = pipeline.run(_request(), lambda *_: None, Event())
    assert result.stage == "partial"
    assert all(ref.source_type is not SourceType.STRUCTURED for ref in result.evidence_catalog.values())


def test_initial_conflicting_evidence_is_not_emitted_as_a_quick_conclusion(tmp_path):
    class ConflictingGateway:
        def fetch(self, company_code, period, report_id):
            first = replace(_record("first"), period_basis="cumulative", period_start="2025-01-01", adjustment_state="adjusted")
            second = replace(_record("second"), value=Decimal("120"), period_basis="cumulative",
                             period_start="2025-01-01", adjustment_state="adjusted", source_locator=SourceLocator(provider="other", record_id="other"))
            return StructuredFetchResult([first, second], ["fake", "other"], {})
    pipeline, _ = _pipeline(tmp_path)
    pipeline.structured_gateway = ConflictingGateway()
    events = []
    result = pipeline.run(_request(), lambda *args: events.append(args), Event())
    assert result.stage == "partial"
    assert any(error.code == "EVIDENCE_CONFLICT" for error in result.errors)
    assert not any(error.code == "evidence_conflict" for error in result.errors)
    assert next(payload for kind, payload in events if kind == "quick.ready")["quick"]["conclusions"] == []


def test_theme_planning_failure_retains_quick_result_and_completes_as_partial(tmp_path):
    class BrokenPlanner:
        def plan(self, evidence, interests):
            raise RuntimeError("private planner error")
    pipeline, _ = _pipeline(tmp_path)
    pipeline.insight_planner = BrokenPlanner()
    events = []
    result = pipeline.run(_request(), lambda *args: events.append(args), Event())
    assert result.stage == "partial" and result.quick.conclusions
    assert any(error.code == "theme_planning_failed" for error in result.errors)
    assert "private planner error" not in json.dumps(result.to_dict(), ensure_ascii=False)
    assert any(kind == "job.stage_changed" and any(error["code"] == "theme_planning_failed" for error in payload.get("errors", []))
               for kind, payload in events)
    assert events[-1][0] == "job.partial"
    persisted = load_analysis_document(tmp_path / "analysis-1.json")
    assert persisted.stage == "partial" and persisted.quick.conclusions


def test_unavailable_ocr_is_attempted_once_and_all_pages_are_reported(tmp_path):
    from financial_report_fetcher.evidence.ocr import OcrUnavailable
    class MissingOcr:
        calls = 0
        def enrich(self, pdf_path, report_id, pages):
            self.calls += 1
            raise OcrUnavailable("OCR environment unavailable")
    pipeline, _ = _pipeline(tmp_path)
    pipeline.ocr_engine = MissingOcr()
    events = []
    records, errors = pipeline._enrich_ocr(_request(), [1, 2, 3], lambda *args: events.append(args), Event())
    assert records == []
    assert pipeline.ocr_engine.calls == 1
    assert [(error.code, error.item_id) for error in errors] == [("OCR_UNAVAILABLE", str(page)) for page in (1, 2, 3)]
    assert [data["page"] for kind, data in events if kind == "extraction.page_completed"] == [1, 2, 3]


def test_repeated_ocr_timeouts_skip_remaining_pages_but_keep_all_page_statuses(tmp_path):
    class TimedOutOcr:
        calls = []
        def enrich(self, pdf_path, report_id, pages):
            self.calls.append(pages[0])
            raise TimeoutError("timeout")
    pipeline, _ = _pipeline(tmp_path)
    pipeline.ocr_engine = TimedOutOcr()
    events = []
    records, errors = pipeline._enrich_ocr(_request(), [1, 2, 3, 4], lambda *args: events.append(args), Event())
    assert not records and pipeline.ocr_engine.calls == [1, 2]
    assert [(error.code, error.item_id) for error in errors] == [
        ("OCR_PAGE_FAILED", "1"), ("OCR_PAGE_FAILED", "2"),
        ("OCR_TIMEOUT_SKIPPED", "3"), ("OCR_TIMEOUT_SKIPPED", "4")]
    assert [data["status"] for kind, data in events if kind == "extraction.page_completed"] == ["failed", "failed", "skipped", "skipped"]


def test_repeated_chart_timeouts_preserve_text_and_skip_remaining_pages(tmp_path):
    class ChartTimeoutOcr:
        calls = []
        def enrich(self, pdf_path, report_id, pages):
            page = pages[0]
            self.calls.append(page)
            text = _record(f"text-{page}", source_type=SourceType.OCR_TEXT, page=page)
            marker = replace(_record(f"marker-{page}", source_type=SourceType.CHART, page=page),
                             source_locator=SourceLocator(provider="ocr", page=page, section="chart_timeout"))
            return [text, marker]
    pipeline, _ = _pipeline(tmp_path)
    pipeline.ocr_engine = ChartTimeoutOcr()
    events = []
    records, errors = pipeline._enrich_ocr(_request(), [1, 2, 3], lambda *args: events.append(args), Event())
    assert pipeline.ocr_engine.calls == [1, 2]
    assert [record.source_locator.page for record in records] == [1, 2]
    assert [(error.code, error.item_id) for error in errors] == [("OCR_CHART_FAILED", "1"), ("OCR_CHART_FAILED", "2"), ("OCR_TIMEOUT_SKIPPED", "3")]


def test_successful_ocr_page_resets_timeout_count(tmp_path):
    class IntermittentOcr:
        def enrich(self, pdf_path, report_id, pages):
            if pages[0] in {1, 3}:
                raise TimeoutError("timeout")
            return [_record(f"page-{pages[0]}", source_type=SourceType.OCR_TEXT, page=pages[0])]
    pipeline, _ = _pipeline(tmp_path)
    pipeline.ocr_engine = IntermittentOcr()
    records, errors = pipeline._enrich_ocr(_request(), [1, 2, 3, 4], lambda *_: None, Event())
    assert [record.source_locator.page for record in records] == [2, 4]
    assert [error.item_id for error in errors] == ["1", "3"]


def test_pipeline_ocr_cancellation_is_not_recorded_as_failure(tmp_path):
    from financial_report_fetcher.evidence.ocr import OcrCancelled
    class CancellingOcr:
        def enrich_cancellable(self, pdf_path, report_id, pages, stop_event):
            stop_event.set()
            raise OcrCancelled("cancelled")
    pipeline, _ = _pipeline(tmp_path)
    pipeline.ocr_engine = CancellingOcr()
    stop = Event()
    records, errors = pipeline._enrich_ocr(_request(), [1, 2], lambda *_: None, stop)
    assert stop.is_set() and records == [] and errors == []


def test_chart_failure_keeps_ocr_text_and_marks_report_partial(tmp_path):
    class ChartFailedOcr:
        def enrich(self, pdf_path, report_id, pages):
            text = _record("ocr-text", source_type=SourceType.OCR_TEXT, page=pages[0])
            marker = replace(_record("chart", source_type=SourceType.CHART, page=pages[0]),
                             source_locator=SourceLocator(provider="ocr", page=pages[0], section="chart_unavailable"))
            return [text, marker]
    pipeline, _ = _pipeline(tmp_path)
    pipeline.ocr_engine = ChartFailedOcr()
    result = pipeline.run(_request(), lambda *_: None, Event())
    assert result.stage == "partial"
    assert any(error.code == "OCR_CHART_FAILED" and error.item_id == "1" for error in result.errors)
    assert any(ref.source_type is SourceType.OCR_TEXT for ref in result.evidence_catalog.values())
    assert not any(ref.source_locator.section == "chart_unavailable" for ref in result.evidence_catalog.values())


def test_low_confidence_numeric_table_cell_marks_page_for_review(tmp_path):
    class UncertainTableOcr:
        def enrich(self, pdf_path, report_id, pages):
            return [replace(_record("uncertain", source_type=SourceType.OCR_TABLE, page=pages[0]),
                            value=None, text="1,234.5", extraction_confidence=0.4)]
    pipeline, _ = _pipeline(tmp_path)
    pipeline.ocr_engine = UncertainTableOcr()
    result = pipeline.run(_request(), lambda *_: None, Event())
    assert result.stage == "partial"
    assert any(error.code == "OCR_LOW_CONFIDENCE" and error.item_id == "1" for error in result.errors)
    assert any(ref.source_type is SourceType.OCR_TABLE for ref in result.evidence_catalog.values())


def test_ocr_wrong_page_does_not_prevent_other_pages_from_being_processed(tmp_path):
    from financial_report_fetcher.evidence.ocr import OcrBlock, PaddleStructureEngine

    class TwoPageExtractor:
        def extract(self, pdf_path, report_id):
            return DocumentExtraction(report_id, "b" * 64, tuple(
                DocumentPage(page, "", 0, 0, 0, 1, 0.2, True) for page in (1, 2)
            ))

    class WrongPageBackend:
        def extract_page(self, pdf_path, page):
            return [OcrBlock(9 if page == 1 else page, "text", "识别内容", 0.9, (1, 2, 3, 4), f"p{page}")]

    pipeline, _ = _pipeline(tmp_path, extractor=TwoPageExtractor())
    pipeline.ocr_engine = PaddleStructureEngine(backend=WrongPageBackend())
    result = pipeline.run(_request(), lambda *_: None, Event())
    assert result.stage == "partial"
    assert any(error.code == "OCR_PAGE_FAILED" and error.item_id == "1" for error in result.errors)
    assert any(ref.source_locator.page == 2 for ref in result.evidence_catalog.values())
    assert not any(ref.source_locator.page in (1, 9) for ref in result.evidence_catalog.values())


def test_empty_ocr_page_is_reported_as_incomplete(tmp_path):
    class EmptyOcr:
        def enrich(self, pdf_path, report_id, pages):
            return []

    pipeline, _ = _pipeline(tmp_path)
    pipeline.ocr_engine = EmptyOcr()
    events = []
    result = pipeline.run(_request(), lambda kind, data: events.append((kind, data)), Event())
    assert result.stage == "partial"
    assert any(error.code == "OCR_NO_CONTENT" and error.item_id == "1" for error in result.errors)
    assert any(kind == "extraction.page_completed" and data["status"] == "empty" for kind, data in events)
    assert result.sections


def test_visual_ocr_is_bounded_and_prioritizes_interests_without_skipping_low_text_pages(tmp_path):
    class ManyVisualPages:
        def extract(self, pdf_path, report_id):
            pages = [DocumentPage(i, ("普通内容" if i != 4 else "经营现金流") * 40,
                                  200, 0, .5, .2, .8, True) for i in range(1, 5)]
            pages.append(DocumentPage(5, "少量文字", 4, 0, 0, .2, .3, True))
            return DocumentExtraction(report_id, "b" * 64, tuple(pages))

    pipeline, _ = _pipeline(tmp_path, extractor=ManyVisualPages())
    pipeline.config = replace(pipeline.config, ocr_max_visual_pages=1)
    events = []
    persisted_at_skip = []
    def emit(kind, data):
        events.append((kind, data))
        if kind == "extraction.page_completed" and data["status"] == "skipped":
            persisted = load_analysis_document(tmp_path / "analysis-1.json")
            persisted_at_skip.append({error.item_id for error in persisted.errors if error.code == "OCR_VISUAL_PAGE_LIMIT"})
    result = pipeline.run(_request(), emit, Event())
    assert {pages[0] for pages in pipeline.ocr_engine.calls} == {4, 5}
    assert result.stage == "partial"
    assert {error.item_id for error in result.errors if error.code == "OCR_VISUAL_PAGE_LIMIT"} == {"1", "2", "3"}
    assert sum(kind == "extraction.page_completed" and data["status"] == "skipped" for kind, data in events) == 3
    assert all(pages == {"1", "2", "3"} for pages in persisted_at_skip)


def test_disqualified_generated_section_is_not_shown_as_observation(tmp_path):
    class DisqualifiedAnalyzer(FakeInsightAnalyzer):
        def analyze(self, candidate, records, interests):
            section = super().analyze(candidate, records, interests)
            return replace(section, score=replace(section.score, disqualifiers=("重大冲突",)))

    pipeline, _ = _pipeline(tmp_path, insight_analyzer=DisqualifiedAnalyzer())
    result = pipeline.run(_request(), lambda *_: None, Event())
    assert not result.sections
    assert not result.observations


def test_ocr_conflict_removes_unsupported_quick_claim_and_marks_partial(tmp_path):
    class ComparableGateway:
        def fetch(self, company_code, period, report_id):
            return StructuredFetchResult([replace(_record(), period_basis="cumulative", period_start="2025-01-01", adjustment_state="adjusted")], ["fake"], {})
    class ConflictOcr:
        def enrich(self, pdf_path, report_id, pages):
            return [replace(_record("ocr-1", source_type=SourceType.OCR_TEXT, page=pages[0]),
                            value=Decimal("120"), period_basis="cumulative", period_start="2025-01-01", adjustment_state="adjusted",
                            source_locator=SourceLocator(provider="ocr", page=pages[0]))]

    pipeline, _ = _pipeline(tmp_path)
    pipeline.structured_gateway = ComparableGateway()
    pipeline.ocr_engine = ConflictOcr()
    events = []
    result = pipeline.run(_request(), lambda kind, data: events.append((kind, data)), Event())
    assert result.stage == "partial"
    assert result.quick is not None and result.quick.conclusions == []
    assert result.sections == []
    assert any(error.code == "evidence_conflict" for error in result.errors)
    assert events[-1][1]["analysis"]["quick"]["conclusions"] == []


@pytest.mark.parametrize("mode", ["success", "failure", "cancel", "bad_evidence"])
def test_comparable_ocr_evidence_updates_only_affected_existing_topic(tmp_path, mode):
    stop = Event()
    class Gateway:
        def fetch(self, company_code, period, report_id):
            records = [replace(_record("income"), fact_name="total_revenue", raw_field_name="total_revenue", period_basis="cumulative", period_start="2025-01-01", adjustment_state="adjusted"),
                       replace(_record("cash"), fact_name="operating_cash_flow", period_basis="cumulative", period_start="2025-01-01", adjustment_state="adjusted")]
            return StructuredFetchResult(records, ["fake"], {})
    class Ocr:
        def enrich(self, pdf_path, report_id, pages):
            origins = [replace(_record(f"block-{i}", source_type=SourceType.OCR_TABLE, page=pages[0]),
                               entity_scope=EntityScope.UNKNOWN, fact_name="ocr_table_cell", value=None, period="unknown",
                               source_locator=SourceLocator(provider="ocr", page=pages[0], bbox=(i, i, i+10, i+10), record_id=f"block-{i}"))
                       for i in range(3)]
            return [*origins, replace(_record("ocr-income", source_type=SourceType.OCR_TABLE, page=pages[0]),
                            fact_name="total_revenue", period_basis="cumulative", period_start="2025-01-01", adjustment_state="adjusted", raw_field_name="ocr_reconstructed_financial_row",
                            origin_evidence_ids=tuple(item.stable_id for item in origins),
                            source_locator=SourceLocator(provider="ocr", page=pages[0], bbox=(1, 2, 30, 40), record_id="row"))]
    class RecordingAnalyzer(FakeInsightAnalyzer):
        def __init__(self):
            super().__init__()
            self.calls = []
        def analyze(self, candidate, records, interests):
            self.calls.append((candidate.candidate_id, candidate.evidence_ids))
            if candidate.candidate_id == "income" and len(candidate.evidence_ids) > 1:
                if mode == "failure":
                    raise RuntimeError("private failure")
                if mode == "cancel":
                    stop.set()
            section = super().analyze(candidate, records, interests)
            if mode == "bad_evidence" and candidate.candidate_id == "income" and len(candidate.evidence_ids) > 1:
                section = replace(section, findings=tuple(replace(item, evidence_ids=("unrelated",)) for item in section.findings))
            return section
    analyzer = RecordingAnalyzer()
    pipeline, _ = _pipeline(tmp_path, insight_analyzer=analyzer)
    pipeline.structured_gateway = Gateway()
    pipeline.ocr_engine = Ocr()
    pipeline.insight_planner = InsightPlanner(lambda evidence, interests: [
        {"candidate_id": name, "title": name, "summary": "摘要", "interest_tags": ["现金流"],
         "evidence_ids": [next(record.stable_id for record in evidence.values() if record.fact_name == metric)],
         "materiality_score": 20, "clarity_score": 15}
        for name, metric in [("income", "total_revenue"), ("cash", "operating_cash_flow")]
    ])
    events = []
    result = pipeline.run(_request(), lambda *args: events.append(args), stop)
    assert [name for name, _ in analyzer.calls].count("income") == 2
    assert [name for name, _ in analyzer.calls].count("cash") == 1
    updates = [payload for kind, payload in events if kind == "section.updated"]
    if mode != "success":
        assert not updates
        assert result.stage == ("cancelled" if mode == "cancel" else "partial")
        if mode != "cancel":
            assert any(error.code == "ocr_theme_failed" for error in result.errors)
        assert len(next(section for section in result.sections if section.section_id == "income").findings[0].evidence_ids) == 1
        return
    assert len(updates) == 1 and updates[0]["section"]["section_id"] == "income"
    assert all(item in updates[0]["evidence_catalog"] for item in updates[0]["section"]["findings"][0]["evidence_ids"])
    persisted = load_analysis_document(tmp_path / "analysis-1.json")
    assert persisted.to_dict()["sections"] == result.to_dict()["sections"]


def test_evidence_catalog_preserves_reconstructed_row_origins():
    from financial_report_fetcher.analysis_result import EvidenceReference
    row = replace(_record("row"), origin_evidence_ids=("a" * 64, "b" * 64))
    catalog = ProgressiveAnalysisPipeline._catalog([row])
    assert catalog[row.stable_id].to_dict()["origin_evidence_ids"] == ["a" * 64, "b" * 64]
    assert EvidenceReference.from_dict(catalog[row.stable_id].to_dict()).origin_evidence_ids == ("a" * 64, "b" * 64)


def test_evidence_catalog_preserves_currency_and_adjustment():
    from financial_report_fetcher.analysis_result import EvidenceReference
    row = replace(_record("row"), adjustment_state="reported")
    reference = ProgressiveAnalysisPipeline._catalog([row])[row.stable_id]
    assert reference.to_dict()["currency"] == "CNY"
    assert reference.to_dict()["adjustment_state"] == "reported"
    assert EvidenceReference.from_dict(reference.to_dict()).to_dict() == reference.to_dict()


def test_pdf_support_links_only_exactly_matching_instant_financial_cells():
    anchor = replace(_record("assets"), fact_name="total_assets", raw_field_name="total_assets",
                     unit="yuan", period_basis="instant")
    cell = replace(_record("cell", source_type=SourceType.PDF_TEXT, page=81), fact_name="pdf_current_period_cell_81_1",
                   unit="yuan", raw_field_name="current_period_pdf_cell", verification_state=VerificationState.UNKNOWN_SCOPE,
                   text="本期表头：2025年12月31日\n数据行：资产总计 100",
                   source_locator=SourceLocator(provider="pdf", page=81, bbox=(10, 20, 30, 40), record_id="cell"))
    links = ProgressiveAnalysisPipeline._matching_pdf_support([anchor], [cell])
    assert links == {anchor.stable_id: (cell.stable_id,)}
    assert not ProgressiveAnalysisPipeline._matching_pdf_support([replace(anchor, value=Decimal("101"))], [cell])
    assert not ProgressiveAnalysisPipeline._matching_pdf_support([replace(anchor, period_basis=None)], [cell])
    assert not ProgressiveAnalysisPipeline._matching_pdf_support([anchor], [replace(cell, text="本期表头：2025年12月31日\n数据行：负债合计 100")])
    assert not ProgressiveAnalysisPipeline._matching_pdf_support([anchor], [replace(cell, source_locator=replace(cell.source_locator, provider="other"))])
    assert not ProgressiveAnalysisPipeline._matching_pdf_support([anchor], [replace(cell, source_locator=replace(cell.source_locator, page=True))])


def test_pdf_support_is_persisted_and_pushed_without_changing_financial_state(tmp_path):
    class AssetGateway:
        def fetch(self, company_code, period, report_id):
            return StructuredFetchResult([replace(_record("assets"), fact_name="total_assets", raw_field_name="total_assets",
                                                  unit="yuan", period_basis="instant")], ["fake"], {})
    cell = replace(_record("cell", source_type=SourceType.PDF_TEXT, page=81), fact_name="pdf_current_period_cell_81_1",
                   unit="yuan", raw_field_name="current_period_pdf_cell", verification_state=VerificationState.UNKNOWN_SCOPE,
                   text="本期表头：2025年12月31日\n数据行：资产总计 100",
                   source_locator=SourceLocator(provider="pdf", page=81, bbox=(10, 20, 30, 40), record_id="cell"))
    pipeline, _ = _pipeline(tmp_path)
    pipeline.structured_gateway = AssetGateway()
    pipeline.visualization_cell_records = lambda *_: [cell]
    events = []
    result = pipeline.run(_request(), lambda *args: events.append(args), Event())
    anchor = next(ref for ref in result.evidence_catalog.values() if ref.fact_name == "total_assets")
    assert anchor.pdf_support_ids == (cell.stable_id,)
    assert anchor.verification_state is VerificationState.SINGLE_SOURCE
    assert cell.stable_id in result.evidence_catalog
    assert result.evidence_summary.total == len(result.evidence_catalog)
    assert any(kind == "evidence.updated" for kind, _ in events)
    persisted = load_analysis_document(tmp_path / "analysis-1.json")
    assert next(ref for ref in persisted.evidence_catalog.values() if ref.fact_name == "total_assets").pdf_support_ids == (cell.stable_id,)


@pytest.mark.parametrize("raw_name, mode", [("total_revenue", "match"), ("营业收入", "ambiguous"), (None, "ambiguous"), ("total_revenue", "conflict")])
def test_ocr_financial_row_reconstruction_drives_verified_topic_update(tmp_path, raw_name, mode):
    from tests.unit.test_ocr_financial_rows import _records
    class Gateway:
        def fetch(self, company_code, period, report_id):
            record = replace(_record("income"), fact_name="total_revenue", unit="yuan", raw_field_name=raw_name, period_basis="single_quarter", period_start="2025-10-01",
                             adjustment_state="adjusted", source_locator=SourceLocator(
                                 provider="tushare", section="income", record_id="income:600900.SH:20251231:3"))
            return StructuredFetchResult([record], ["tushare"], {})
    class Ocr:
        def enrich(self, pdf_path, report_id, pages):
            records = [replace(item, report_id=report_id) for item in _records()]
            records[2] = replace(records[2], text="调整后")
            if mode == "conflict":
                records[-1] = replace(records[-1], text="120", value=Decimal("120"))
            return records
    pipeline, _ = _pipeline(tmp_path)
    pipeline.structured_gateway = Gateway()
    pipeline.ocr_engine = Ocr()
    events = []
    result = pipeline.run(_request(), lambda *args: events.append(args), Event())
    rows = [ref for ref in result.evidence_catalog.values() if ref.fact_name == "total_revenue" and ref.source_type is SourceType.OCR_TABLE]
    if mode == "ambiguous":
        assert not rows
        assert not any(kind == "section.updated" for kind, _ in events)
        return
    if mode == "conflict":
        assert len(rows) == 1 and rows[0].verification_state is VerificationState.CONFLICT
        assert not any(kind == "section.updated" for kind, _ in events)
        assert any(error.code == "evidence_conflict" for error in result.errors)
        assert result.quick.conclusions == []
        return
    assert len(rows) == 1 and rows[0].verification_state is VerificationState.VERIFIED
    assert len(rows[0].origin_evidence_ids) == 6
    assert all(item in result.evidence_catalog for item in rows[0].origin_evidence_ids)
    assert any(kind == "section.updated" for kind, _ in events)


def test_ocr_row_cannot_self_verify_against_text_from_same_pdf():
    from financial_report_fetcher.evidence.ocr_financial_rows import reconstruct_ocr_financial_rows
    from tests.unit.test_ocr_financial_rows import _records
    rows = reconstruct_ocr_financial_rows(_records(), report_id="r1", period="2025-12-31")
    row = rows[0]
    pdf_text = replace(row, source_type=SourceType.PDF_TEXT, raw_field_name="营业总收入",
                       origin_evidence_ids=(), source_locator=SourceLocator(provider="pdf", page=1, record_id="pdf"))
    assert not ProgressiveAnalysisPipeline._reconstructed_row_matches_sources(row, [pdf_text])
    same_provider = replace(pdf_text, source_type=SourceType.STRUCTURED,
                            source_locator=SourceLocator(provider=row.source_locator.provider, record_id="same"))
    assert not ProgressiveAnalysisPipeline._reconstructed_row_matches_sources(row, [same_provider])


@pytest.mark.parametrize("change", [
    {"entity_scope": EntityScope.UNKNOWN}, {"period": "2024-12-31", "period_start": "2024-01-01"},
    {"report_id": "other-report"}, {"period_basis": None, "period_start": None},
    {"extraction_confidence": 0.4}, {"value": None}, {"adjustment_state": None},
    {"raw_field_name": None}, {"verification_state": VerificationState.SINGLE_SOURCE}, {"origin_evidence_ids": ()},
    {"source_locator": SourceLocator(provider="ocr", page=1, record_id="no-box")},
    {"source_locator": SourceLocator(provider="ocr", page=1, bbox=(0, 0, float("nan"), 10), record_id="bad")},
])
def test_ambiguous_ocr_evidence_never_triggers_theme_update(change):
    original = replace(_record("anchor"), period_basis="cumulative", period_start="2025-01-01", adjustment_state="reported")
    candidate = InsightCandidate("income", "收入", "摘要", (), (original.stable_id,), 20, 15)
    origins = [replace(_record(f"block-{i}", source_type=SourceType.OCR_TABLE, page=1), entity_scope=EntityScope.UNKNOWN,
                       fact_name="ocr_table_cell", value=None, period="unknown",
                       source_locator=SourceLocator(provider="ocr", page=1, bbox=(i, i, i+10, i+10), record_id=f"block-{i}"))
               for i in range(3)]
    base = replace(_record("ocr", source_type=SourceType.OCR_TABLE, page=1),
                   period_basis="cumulative", period_start="2025-01-01", adjustment_state="reported",
                   raw_field_name="ocr_reconstructed_financial_row", verification_state=VerificationState.VERIFIED,
                   origin_evidence_ids=tuple(item.stable_id for item in origins),
                   source_locator=SourceLocator(provider="ocr", page=1, bbox=(1, 2, 30, 40), record_id="row"))
    assert not ProgressiveAnalysisPipeline._matching_ocr_evidence(candidate, {original.stable_id: original}, [*origins, replace(base, **change)], original.report_id, original.period)


def test_ocr_theme_update_rejects_matching_evidence_from_wrong_report():
    anchor = replace(_record("anchor"), report_id="different-report", period_basis="cumulative", period_start="2025-01-01", adjustment_state="reported")
    candidate = InsightCandidate("income", "收入", "摘要", (), (anchor.stable_id,), 20, 15)
    ocr = replace(anchor, source_type=SourceType.OCR_TABLE, raw_field_name="ocr_reconstructed_financial_row",
                  verification_state=VerificationState.VERIFIED,
                  source_locator=SourceLocator(provider="ocr", page=1, bbox=(1, 2, 30, 40), record_id="row"))
    assert not ProgressiveAnalysisPipeline._matching_ocr_evidence(candidate, {anchor.stable_id: anchor}, [ocr], "requested-report", "2025-12-31")


def test_ocr_theme_update_rejects_missing_origin_blocks():
    anchor = replace(_record("anchor"), period_basis="cumulative", period_start="2025-01-01", adjustment_state="reported")
    candidate = InsightCandidate("income", "收入", "摘要", (), (anchor.stable_id,), 20, 15)
    ocr = replace(anchor, source_type=SourceType.OCR_TABLE, raw_field_name="ocr_reconstructed_financial_row",
                  origin_evidence_ids=("a" * 64, "b" * 64, "c" * 64), verification_state=VerificationState.VERIFIED,
                  source_locator=SourceLocator(provider="ocr", page=1, bbox=(1, 2, 30, 40), record_id="row"))
    assert not ProgressiveAnalysisPipeline._matching_ocr_evidence(candidate, {anchor.stable_id: anchor}, [ocr], anchor.report_id, anchor.period)


def test_pipeline_persists_visualizations_and_emits_ready_event(tmp_path):
    visualizer = FakeStructureVisualizer()
    pipeline, _ = _pipeline(tmp_path, structure_visualizer=visualizer)
    events = []

    result = pipeline.run(_request(), lambda kind, data: events.append((kind, data)), Event())

    assert result.schema_version == 4
    assert result.visualizations.cards[0].id == "cash_flow_structure"
    assert any(name == "visualizations.ready" for name, _payload in events)
    assert visualizer.calls[0][2]["cash_flow_structure"] in {
        section.section_id for section in result.sections
    }
    assert load_analysis_document(tmp_path / "analysis-1.json").schema_version == 4


def test_pipeline_does_not_upgrade_or_emit_for_unavailable_visualizations(tmp_path):
    unavailable = VisualizationBundle(version=1, cards=(VisualizationCard(
        id="cash_flow_structure", topic_id="cash-risk", title="现金流结构",
        kind="cash_flow", status="unavailable", unavailable_reason="披露不足", rows=(),
    ),))
    pipeline, _ = _pipeline(tmp_path, structure_visualizer=FakeStructureVisualizer(result=unavailable))
    events = []

    result = pipeline.run(_request(), lambda kind, data: events.append((kind, data)), Event())

    assert result.schema_version == 3
    assert result.visualizations is None
    assert not any(name == "visualizations.ready" for name, _payload in events)
    assert load_analysis_document(tmp_path / "analysis-1.json").schema_version == 3


def test_visualization_failure_does_not_interrupt_analysis(tmp_path):
    pipeline, _ = _pipeline(tmp_path, structure_visualizer=FakeStructureVisualizer(fail=True))
    events = []

    result = pipeline.run(_request(), lambda kind, data: events.append((kind, data)), Event())

    assert result.stage == "partial"
    assert result.visualizations is None
    assert any(error.code == "visualization_failed" for error in result.errors)
    assert not any(name == "visualizations.ready" for name, _payload in events)
    assert result.sections


def test_visualization_evidence_is_extracted_only_after_quick_result(tmp_path):
    pipeline, _ = _pipeline(tmp_path, structure_visualizer=FakeStructureVisualizer())
    events = []
    extract = pipeline.visualization_cell_records
    def recording_extract(document, period):
        assert any(kind == "quick.ready" for kind, _ in events)
        return extract(document, period)
    pipeline.visualization_cell_records = recording_extract
    result = pipeline.run(_request(), lambda *args: events.append(args), Event())
    assert result.quick is not None and any(kind == "visualizations.ready" for kind, _ in events)


def test_visualization_evidence_failure_preserves_quick_and_detailed_results(tmp_path):
    pipeline, _ = _pipeline(tmp_path, structure_visualizer=FakeStructureVisualizer())
    def broken_extract(document, period):
        raise RuntimeError("private visualization error")
    pipeline.visualization_cell_records = broken_extract
    result = pipeline.run(_request(), lambda *_: None, Event())
    assert result.stage == "partial" and result.quick is not None and result.sections
    assert any(error.code == "visualization_failed" for error in result.errors)
    assert "private visualization error" not in json.dumps(result.to_dict(), ensure_ascii=False)


def test_visualization_topic_mapping_uses_dynamic_first_matching_detail(tmp_path):
    pipeline, _ = _pipeline(tmp_path)
    candidates = [
        InsightCandidate("dynamic-first", "现金流质量", "经营活动现金流改善", (), (), 0, 0),
        InsightCandidate("dynamic-second", "现金流风险", "筹资活动减少", (), (), 0, 0),
        InsightCandidate("dynamic-profit", "盈利能力", "营业收入提升", (), (), 0, 0),
        InsightCandidate("unmatched", "治理", "公司治理", (), (), 0, 0),
    ]

    assert pipeline.visualization_topic_ids(candidates) == {
        "cash_flow_structure": "dynamic-first",
        "profit_structure": "dynamic-profit",
    }


def test_current_period_cells_are_sampled_only_by_the_structure_visualizer(tmp_path):
    """单元格证据只服务结构图：快速结论与主题 AI 的证据采样不得引入表格行。"""
    quick = RecordingQuickAnalyzer()
    analyzer = RecordingInsightAnalyzer()
    visualizer = ReferencingStructureVisualizer()
    pipeline, _ = _pipeline(
        tmp_path,
        structure_visualizer=visualizer,
        extractor=CellExtractor(),
        quick_analyzer=quick,
        insight_analyzer=analyzer,
    )

    pipeline.run(_request(), lambda kind, data: None, Event())

    assert quick.record_sets and analyzer.record_sets
    for records in [*quick.record_sets, *analyzer.record_sets]:
        assert not [
            record for record in records
            if record.raw_field_name == "current_period_pdf_cell"
        ]
    assert [
        record.raw_field_name for record in visualizer.calls[0]
    ] == ["current_period_pdf_cell", "current_period_pdf_cell"]


def test_evidence_catalog_only_gains_cells_referenced_by_validated_rows(tmp_path):
    """未被卡片行引用的单元格不得进入目录，避免无用的表格证据膨胀。"""
    visualizer = ReferencingStructureVisualizer(row_evidence_index=0)
    pipeline, _ = _pipeline(
        tmp_path, structure_visualizer=visualizer, extractor=CellExtractor()
    )

    events = []
    result = pipeline.run(_request(), lambda kind, data: events.append((kind, data)), Event())

    cells = visualizer.calls[0]
    assert len(cells) == 2
    referenced, unreferenced = cells[0], cells[1]
    catalog = result.to_dict()["evidence_catalog"]
    cell_entries = [
        evidence_id for evidence_id, reference in catalog.items()
        if reference["fact_name"].startswith("pdf_current_period_cell")
    ]
    assert cell_entries == [referenced.stable_id]
    assert catalog[referenced.stable_id]["source_type"] == "pdf_text"
    assert catalog[referenced.stable_id]["source_locator"]["page"] == 1
    assert unreferenced.stable_id not in catalog
    event = next(payload for kind, payload in events if kind == "visualizations.ready")
    assert referenced.stable_id in event["evidence_catalog"]


def test_quick_result_is_persisted_and_emitted_before_ocr_and_deep_sections(tmp_path):
    pipeline, _ = _pipeline(tmp_path)
    events = []

    result = pipeline.run(_request(), lambda kind, data: events.append((kind, data)), Event())

    quick_index = next(i for i, event in enumerate(events) if event[0] == "quick.ready")
    ocr_index = next(i for i, event in enumerate(events) if event[0] == "extraction.page_started")
    section_index = next(i for i, event in enumerate(events) if event[0] == "section.ready")
    assert quick_index < ocr_index
    assert quick_index < section_index
    assert events[quick_index][1]["evidence_catalog"]
    assert result.quick.conclusions
    saved = load_analysis_document(tmp_path / "analysis-1.json")
    assert saved.stage == "completed"
    assert json.loads((tmp_path / "analysis-1.json").read_text())["schema_version"] == 3
    assert result.performance["interest_count"] == 1
    assert result.performance["quick_ready_ms"] >= 0
    assert result.performance["total_ms"] >= result.performance["quick_ready_ms"]
    assert len(result.performance["section_ready_ms"]) == 2


def test_one_theme_failure_yields_partial_and_keeps_ready_section(tmp_path):
    pipeline, analyzer = _pipeline(tmp_path)
    analyzer.fail_ids.add("cash-risk")
    events = []

    result = pipeline.run(_request(), lambda kind, data: events.append((kind, data)), Event())

    assert result.stage == "partial"
    assert [section.section_id for section in result.sections] == ["growth-quality"]
    assert any(error.item_id == "cash-risk" for error in result.errors)
    assert events[-1][0] == "job.partial"


def test_cancel_preserves_quick_result_and_emits_cancelled(tmp_path):
    pipeline, _ = _pipeline(tmp_path)
    stop = Event()
    events = []

    def emit(kind, payload):
        events.append((kind, payload))
        if kind == "quick.ready":
            stop.set()

    result = pipeline.run(_request(), emit, stop)

    assert result.stage == "cancelled"
    assert result.quick is not None
    assert events[-1][0] == "job.cancelled"


def test_ocr_can_be_disabled_without_delaying_quick_or_deep_results(tmp_path):
    pipeline, _ = _pipeline(tmp_path)
    pipeline.config = AnalysisConfig(detail_score_threshold=70, ocr_enabled=False)
    events = []

    result = pipeline.run(_request(), lambda kind, data: events.append((kind, data)), Event())

    assert pipeline.ocr_engine.calls == []
    assert not any(kind == "extraction.page_started" for kind, _ in events)
    assert result.stage == "completed"


def test_legacy_analysis_document_loads_without_rewriting(tmp_path):
    path = tmp_path / "legacy.json"
    raw = {"meta": {"company": "旧报告"}, "dimensions": [{"id": "risk"}]}
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    loaded = load_analysis_document(path)

    assert loaded.legacy is True
    assert loaded.to_dict() == raw
    assert json.loads(path.read_text(encoding="utf-8")) == raw


def test_ocr_operating_revenue_matches_only_operating_revenue_source():
    from tests.unit.test_ocr_financial_rows import _records
    from financial_report_fetcher.evidence.ocr_financial_rows import reconstruct_ocr_financial_rows
    records = _records()
    records[4] = replace(records[4], text='营业收入')
    row = reconstruct_ocr_financial_rows(records, report_id='r1', period='2025-12-31')[0]
    source = replace(row, source_type=SourceType.STRUCTURED, raw_field_name='revenue',
                     origin_evidence_ids=(), source_locator=SourceLocator(provider='tushare', section='income',
                         record_id='income:600900.SH:20251231:2'), report_id='600900:2025-12-31:annual')
    row = replace(row, report_id=source.report_id)
    assert ProgressiveAnalysisPipeline._reconstructed_row_matches_sources(row, [source])
    assert not ProgressiveAnalysisPipeline._reconstructed_row_matches_sources(row, [replace(source, raw_field_name='total_revenue')])


def test_annual_ocr_income_row_only_matches_independent_same_period_source():
    from tests.unit.test_ocr_financial_rows import _records
    from financial_report_fetcher.evidence.ocr_financial_rows import reconstruct_ocr_financial_rows
    parts = _records()
    parts[3] = replace(parts[3], text='2025年度')
    row = reconstruct_ocr_financial_rows(parts, report_id='r1', period='2025-12-31')[0]
    independent = replace(row, source_type=SourceType.STRUCTURED, raw_field_name='营业总收入',
                          origin_evidence_ids=(), source_locator=SourceLocator(provider='akshare', section='利润表', record_id='row'))
    assert ProgressiveAnalysisPipeline._reconstructed_row_matches_sources(row, [independent])
    assert not ProgressiveAnalysisPipeline._reconstructed_row_matches_sources(row, [replace(independent, period_basis="reported_period", period_start=None)])
    assert not ProgressiveAnalysisPipeline._reconstructed_row_matches_sources(row, [replace(independent, adjustment_state='adjusted')])
