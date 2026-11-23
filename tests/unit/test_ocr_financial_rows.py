"""OCR 财务行必须有明确表头、口径和原始片段血缘。"""
from dataclasses import replace

import pytest

from financial_report_fetcher.evidence.models import EntityScope, SourceType
from financial_report_fetcher.evidence.ocr import OcrBlock, PaddleStructureEngine, normalize_paddle_result
from financial_report_fetcher.evidence.ocr_financial_rows import reconstruct_ocr_financial_rows


class Backend:
    def __init__(self, blocks):
        self.blocks = blocks
    def extract_page(self, path, page):
        return self.blocks


def _records():
    blocks = [
        OcrBlock(1, "title", "合并利润表", .95, (10, 10, 100, 20), "title"),
        OcrBlock(1, "text", "单位：人民币元", .95, (10, 25, 100, 35), "unit"),
        OcrBlock(1, "text", "未经调整", .95, (150, 40, 180, 50), "adjustment"),
        OcrBlock(1, "table_cell", "2025年10月1日至2025年12月31日", .95, (120, 60, 220, 70), "table-0-cell-0"),
        OcrBlock(1, "table_cell", "营业总收入", .95, (10, 80, 90, 90), "table-0-cell-1"),
        OcrBlock(1, "table_cell", "100", .95, (150, 80, 180, 90), "table-0-cell-2"),
    ]
    return PaddleStructureEngine(Backend(blocks)).enrich("sample.pdf", "r1", [1])


def test_reconstructs_only_explicit_current_quarter_row_with_auditable_origins():
    records = _records()
    rows = reconstruct_ocr_financial_rows(records, report_id="r1", period="2025-12-31")
    assert len(rows) == 1
    row = rows[0]
    assert row.fact_name == "total_revenue" and str(row.value) == "100"
    assert row.entity_scope is EntityScope.CONSOLIDATED
    assert row.period_basis == "single_quarter" and row.period_start == "2025-10-01"
    assert row.unit == "yuan" and row.currency == "CNY" and row.adjustment_state == "original"
    assert row.raw_field_name == "ocr_reconstructed_financial_row"
    assert set(row.origin_evidence_ids) == {item.stable_id for item in records}
    assert row.source_type is SourceType.OCR_TABLE and row.source_locator.page == 1


def test_paddle_result_normalization_preserves_scored_metadata_for_reconstruction():
    payload = {
        "overall_ocr_res": {
            "rec_texts": ["合并利润表", "单位：人民币元", "未经调整"],
            "rec_scores": [.95, .96, .97],
            "rec_boxes": [[10, 10, 100, 20], [10, 25, 100, 35], [150, 40, 180, 50]],
        },
        "parsing_res_list": [
            {"block_label": "title", "block_content": "合并利润表", "block_bbox": [10, 10, 100, 20]},
            {"block_label": "text", "block_content": "单位：人民币元", "block_bbox": [10, 25, 100, 35]},
            {"block_label": "text", "block_content": "未经调整", "block_bbox": [150, 40, 180, 50]},
        ],
        "table_res_list": [{"table_ocr_pred": {
            "rec_texts": ["2025年10月1日至2025年12月31日", "营业总收入", "100"],
            "rec_scores": [.96, .97, .98],
            "rec_boxes": [[120, 60, 220, 70], [10, 80, 90, 90], [150, 80, 180, 90]],
        }}],
    }
    blocks = normalize_paddle_result(payload, 1)
    records = PaddleStructureEngine(Backend(blocks)).enrich("sample.pdf", "r1", [1])
    rows = reconstruct_ocr_financial_rows(records, report_id="r1", period="2025-12-31")
    assert len(rows) == 1 and len(rows[0].origin_evidence_ids) == 6
    assert rows[0].extraction_confidence == pytest.approx(.95)


@pytest.mark.parametrize("index,change", [
    (0, {"text": "母公司利润表"}),
    (1, {"text": "单位：万元"}),
    (2, {"text": "调整情况不明"}),
    (3, {"text": "2025年12月31日"}),
    (3, {"text": "2024年10月1日至2024年12月31日"}),
    (4, {"text": "其他收入"}),
    (5, {"value": None, "extraction_confidence": 0.4}),
    (5, {"text": "100%", "unit": "percent"}),
    (5, {"text": "200"}),
    (5, {"source_locator": None}),
])
def test_ambiguous_or_unlocated_rows_are_not_promoted(index, change):
    records = _records()
    if change.get("source_locator", "present") is None:
        change = {"source_locator": replace(records[index].source_locator, bbox=None)}
    records[index] = replace(records[index], **change)
    assert reconstruct_ocr_financial_rows(records, report_id="r1", period="2025-12-31") == []


def test_competing_value_in_current_column_is_not_promoted():
    records = _records()
    extra = replace(records[-1], text="200", value=records[-1].value * 2,
                    source_locator=replace(records[-1].source_locator, record_id="table-0-cell-3"), content_hash="different")
    assert reconstruct_ocr_financial_rows([*records, extra], report_id="r1", period="2025-12-31") == []


def test_low_confidence_competing_cell_is_not_silently_ignored():
    records = _records()
    extra = replace(records[-1], text="200", value=None, extraction_confidence=.2,
                    source_locator=replace(records[-1].source_locator, record_id="table-0-cell-3"), content_hash="low-confidence")
    assert reconstruct_ocr_financial_rows([*records, extra], report_id="r1", period="2025-12-31") == []


def test_overlapping_other_period_header_is_not_promoted():
    records = _records()
    other = replace(records[3], text="2024年10月1日至2024年12月31日",
                    source_locator=replace(records[3].source_locator, record_id="table-0-cell-3"), content_hash="other-header")
    assert reconstruct_ocr_financial_rows([*records, other], report_id="r1", period="2025-12-31") == []


def test_values_in_different_table_are_not_combined():
    records = _records()
    records[-1] = replace(records[-1], source_locator=replace(records[-1].source_locator, record_id="table-1-cell-2"))
    assert reconstruct_ocr_financial_rows(records, report_id="r1", period="2025-12-31") == []


def test_multiple_tables_on_page_are_not_assumed_to_share_title():
    records = _records()
    other = replace(records[-1], source_locator=replace(records[-1].source_locator, record_id="table-1-cell-0"),
                    content_hash="other-table")
    assert reconstruct_ocr_financial_rows([*records, other], report_id="r1", period="2025-12-31") == []


def test_duplicate_metric_rows_are_not_assumed_equivalent():
    records = _records()
    other = replace(records[4], source_locator=replace(records[4].source_locator, bbox=(10, 100, 90, 110),
                                                       record_id="table-0-cell-4"), content_hash="other-row")
    assert reconstruct_ocr_financial_rows([*records, other], report_id="r1", period="2025-12-31") == []


def test_oversized_table_is_left_as_raw_ocr_instead_of_unbounded_reconstruction():
    records = _records()
    extras = [replace(records[-1], text="其他", value=None,
                      source_locator=replace(records[-1].source_locator, record_id=f"table-0-cell-{i}", bbox=(10, 100+i*20, 90, 110+i*20)),
                      content_hash=f"extra-{i}") for i in range(3, 503)]
    assert reconstruct_ocr_financial_rows([*records, *extras], report_id="r1", period="2025-12-31") == []


def test_mixed_statements_on_page_are_not_combined():
    records = _records()
    other = replace(records[0], text="母公司利润表", content_hash="other-title",
                    source_locator=replace(records[0].source_locator, record_id="other-title"))
    assert reconstruct_ocr_financial_rows([*records, other], report_id="r1", period="2025-12-31") == []


@pytest.mark.parametrize("text", ["单位：万元", "币种：美元"])
def test_conflicting_unit_or_currency_note_prevents_promotion(text):
    records = _records()
    other = replace(records[1], text=text, content_hash="conflicting-unit",
                    source_locator=replace(records[1].source_locator, record_id="conflicting-unit"))
    assert reconstruct_ocr_financial_rows([*records, other], report_id="r1", period="2025-12-31") == []


def test_explicit_rmb_currency_note_is_kept_in_origins():
    records = _records()
    note = replace(records[1], text="币种：人民币", content_hash="currency",
                   source_locator=replace(records[1].source_locator, record_id="currency"))
    rows = reconstruct_ocr_financial_rows([*records, note], report_id="r1", period="2025-12-31")
    assert len(rows) == 1 and note.stable_id in rows[0].origin_evidence_ids


def test_adjustment_for_another_column_is_not_inferred_for_current_column():
    records = _records()
    records[2] = replace(records[2], source_locator=replace(records[2].source_locator, bbox=(10, 40, 50, 50)))
    assert reconstruct_ocr_financial_rows(records, report_id="r1", period="2025-12-31") == []


def test_explicit_adjusted_current_column_is_preserved():
    records = _records()
    records[2] = replace(records[2], text="调整后")
    rows = reconstruct_ocr_financial_rows(records, report_id="r1", period="2025-12-31")
    assert len(rows) == 1 and rows[0].adjustment_state == "adjusted"


def test_ocr_operating_revenue_is_separate_from_total_revenue():
    records = _records()
    records[4] = replace(records[4], text='营业收入')
    rows = reconstruct_ocr_financial_rows(records, report_id='r1', period='2025-12-31')
    assert len(rows) == 1
    assert rows[0].fact_name == 'revenue'
    assert rows[0].value == records[5].value


@pytest.mark.parametrize('label,expected', [('一、营业总收入','total_revenue'),('其中：营业收入','revenue')])
def test_ocr_income_row_preserves_exact_metric_with_common_prefix(label, expected):
    records = _records()
    records[4] = replace(records[4], text=label)
    rows = reconstruct_ocr_financial_rows(records, report_id='r1', period='2025-12-31')
    assert len(rows) == 1 and rows[0].fact_name == expected


@pytest.mark.parametrize('label', ['其他营业收入','其中：营业收入合计','二、其他营业收入'])
def test_ocr_income_label_does_not_overmatch_related_fields(label):
    records = _records()
    records[4] = replace(records[4], text=label)
    assert reconstruct_ocr_financial_rows(records, report_id='r1', period='2025-12-31') == []


def test_ocr_annual_header_yields_cumulative_year_only_for_year_end():
    records = _records()
    records[3] = replace(records[3], text='2025年度')
    rows = reconstruct_ocr_financial_rows(records, report_id='r1', period='2025-12-31')
    assert len(rows) == 1
    assert rows[0].period_basis == 'cumulative'
    assert rows[0].period_start == '2025-01-01'
    assert reconstruct_ocr_financial_rows(records, report_id='r1', period='2025-09-30') == []


@pytest.mark.parametrize('header', ['2024年度', '2025年前9个月', '2025年度（上年同期）'])
def test_ocr_annual_header_rejects_other_or_ambiguous_periods(header):
    records = _records()
    records[3] = replace(records[3], text=header)
    assert reconstruct_ocr_financial_rows(records, report_id='r1', period='2025-12-31') == []
