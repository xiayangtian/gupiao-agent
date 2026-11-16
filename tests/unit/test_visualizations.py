"""财务结构可视化 v4 数据契约测试。"""

from dataclasses import replace
from decimal import Decimal

import pytest

from financial_report_fetcher.evidence.models import (
    EntityScope,
    EvidenceRecord,
    SourceLocator,
    SourceType,
    VerificationState,
)
from financial_report_fetcher.visualizations import (
    VisualizationBundle,
    validate_visualization_payload,
)


@pytest.fixture
def pdf_record() -> EvidenceRecord:
    return EvidenceRecord(
        report_id="r1",
        entity_scope=EntityScope.CONSOLIDATED,
        fact_name="pdf_current_period_cell_12_1",
        value=None,
        unit=None,
        currency=None,
        period="2026-06-30",
        source_type=SourceType.PDF_TEXT,
        source_locator=SourceLocator(
            provider="pdf", page=12, bbox=(100, 500, 120, 700), record_id="current-period-cell-12-1"
        ),
        extraction_confidence=0.99,
        verification_state=VerificationState.UNKNOWN_SCOPE,
        content_hash="page-12-content",
        parser_version="pdf-v1",
        text="本期表头：2026年6月30日\n数据行：经营活动产生的现金流量净额 12.5",
        raw_field_name="current_period_pdf_cell",
    )


_CASH_LABELS = {
    "operating_cash_flow": "经营活动产生的现金流量净额",
    "investing_cash_flow": "投资活动产生的现金流量净额",
    "financing_cash_flow": "筹资活动产生的现金流量净额",
}


def _cash_record(base, metric_id, value):
    return replace(base, value=Decimal(str(value)), unit="亿元", currency="CNY",
                   text=f"本期表头：2026年6月30日\n数据行：{_CASH_LABELS[metric_id]} {value}",
                   content_hash=f"{metric_id}-{value}")


def _cash_row(metric_id, value, evidence_id, **overrides):
    row = {
        "metric_id": metric_id,
        "label": _CASH_LABELS.get(metric_id, metric_id),
        "value": value,
        "unit": "亿元",
        "direction": "inflow" if value > 0 else "outflow",
        "evidence_ids": [evidence_id],
    }
    row.update(overrides)
    return row


def _cash_payload(*rows):
    return {"cards": [{
        "id": "cash_flow_structure",
        "topic_id": "cash",
        "title": "现金流结构",
        "kind": "cash_flow",
        "rows": list(rows),
    }]}


def _validate(payload, pdf_record):
    records = pdf_record if isinstance(pdf_record, list) else [pdf_record]
    return validate_visualization_payload(
        payload,
        period="2026-06-30",
        allowed_pdf_evidence={record.stable_id: record for record in records},
    )


def test_validator_marks_two_current_period_consolidated_cashflow_rows_partial(pdf_record):
    operating = _cash_record(pdf_record, "operating_cash_flow", 12.5)
    investing = _cash_record(pdf_record, "investing_cash_flow", -8.0)
    bundle = _validate(_cash_payload(
        _cash_row("operating_cash_flow", 12.5, operating.stable_id),
        _cash_row("investing_cash_flow", -8.0, investing.stable_id),
    ), [operating, investing])

    card = bundle.cards[0]
    assert bundle.to_dict()["validation_version"] == 2
    assert card.status == "partial"
    assert [row.metric_id for row in card.rows] == [
        "operating_cash_flow", "investing_cash_flow",
    ]


def test_validator_marks_all_cashflow_core_rows_complete(pdf_record):
    operating = _cash_record(pdf_record, "operating_cash_flow", 12.5)
    investing = _cash_record(pdf_record, "investing_cash_flow", -8.0)
    financing = _cash_record(pdf_record, "financing_cash_flow", 3.0)
    bundle = _validate(_cash_payload(
        _cash_row("operating_cash_flow", 12.5, operating.stable_id),
        _cash_row("investing_cash_flow", -8.0, investing.stable_id),
        _cash_row("financing_cash_flow", 3.0, financing.stable_id),
    ), [operating, investing, financing])

    assert bundle.cards[0].status == "complete"


def test_validator_rejects_metric_and_value_not_supported_by_pdf_cell(pdf_record):
    pdf_record = _cash_record(pdf_record, "operating_cash_flow", 12.5)
    bundle = _validate(_cash_payload(
        _cash_row("operating_cash_flow", 999, pdf_record.stable_id),
        _cash_row("investing_cash_flow", -8, pdf_record.stable_id),
    ), pdf_record)
    assert bundle.cards[0].status == "unavailable"
    assert not bundle.cards[0].rows


def test_validator_checks_unit_conversion_and_rejects_mismatched_display_label(pdf_record):
    operating = replace(_cash_record(pdf_record, "operating_cash_flow", "1250000000"), unit="yuan")
    investing = replace(_cash_record(pdf_record, "investing_cash_flow", "-800000000"), unit="yuan")
    valid = _validate(_cash_payload(
        _cash_row("operating_cash_flow", 12.5, operating.stable_id),
        _cash_row("investing_cash_flow", -8, investing.stable_id),
    ), [operating, investing])
    assert valid.cards[0].status == "partial"
    wrong = _validate(_cash_payload(
        _cash_row("operating_cash_flow", 12.5, operating.stable_id, label="融资现金流"),
        _cash_row("investing_cash_flow", -8, investing.stable_id),
    ), [operating, investing])
    assert wrong.cards[0].status == "unavailable"


@pytest.mark.parametrize("row_overrides", [
    {"metric_id": "made_up_metric"},
    {"value": float("nan")},
    {"unit": "万元"},
    {"evidence_ids": ["missing"]},
])
def test_validator_rejects_invalid_rows_without_raising(pdf_record, row_overrides):
    row = _cash_row("operating_cash_flow", 1.0, pdf_record.stable_id)
    row.update(row_overrides)

    card = _validate(_cash_payload(row), pdf_record).cards[0]

    assert card.rows == ()
    assert card.status == "unavailable"
    assert card.unavailable_reason


def test_validator_rejects_duplicate_metrics(pdf_record):
    operating = _cash_record(pdf_record, "operating_cash_flow", 1.0)
    investing = _cash_record(pdf_record, "investing_cash_flow", -3.0)
    bundle = _validate(_cash_payload(
        _cash_row("operating_cash_flow", 1.0, operating.stable_id),
        _cash_row("operating_cash_flow", 2.0, operating.stable_id),
        _cash_row("investing_cash_flow", -3.0, investing.stable_id),
    ), [operating, investing])

    card = bundle.cards[0]
    assert card.status == "partial"
    assert [row.value for row in card.rows] == [1.0, -3.0]


@pytest.mark.parametrize("record", [
    pytest.param(lambda record: replace(record, source_type=SourceType.OCR_TEXT), id="not-pdf"),
    pytest.param(
        lambda record: replace(record, entity_scope=EntityScope.PARENT), id="parent-scope"
    ),
    pytest.param(lambda record: replace(record, period="2025-12-31"), id="wrong-period"),
    pytest.param(
        lambda record: replace(record, source_locator=SourceLocator(provider="pdf", record_id="no-page")),
        id="missing-page",
    ),
])
def test_validator_rejects_evidence_outside_pdf_current_consolidated_scope(pdf_record, record):
    invalid = record(pdf_record)
    bundle = validate_visualization_payload(
        _cash_payload(
            _cash_row("operating_cash_flow", 1.0, invalid.stable_id),
            _cash_row("investing_cash_flow", -1.0, invalid.stable_id),
        ),
        period="2026-06-30",
        allowed_pdf_evidence={invalid.stable_id: invalid},
    )

    assert bundle.cards[0].status == "unavailable"
    assert bundle.cards[0].rows == ()


def test_validator_rejects_same_page_prior_period_cell_even_if_model_declares_current(pdf_record):
    prior_cell = replace(
        pdf_record,
        fact_name="pdf_page_12",
        raw_field_name=None,
        source_locator=SourceLocator(provider="pdf", page=12, record_id="page-12"),
        text="上期表头：2025年6月30日\\n数据行：经营活动产生的现金流量净额 9.0",
    )
    card = validate_visualization_payload(
        _cash_payload(
            _cash_row("operating_cash_flow", 9.0, prior_cell.stable_id),
            _cash_row("investing_cash_flow", -3.0, prior_cell.stable_id),
        ),
        period="2026-06-30",
        allowed_pdf_evidence={prior_cell.stable_id: prior_cell},
    ).cards[0]
    assert card.status == "unavailable"
    assert card.rows == ()


def test_validator_requires_two_core_rows_to_draw(pdf_record):
    card = _validate(_cash_payload(
        _cash_row("operating_cash_flow", 1.0, pdf_record.stable_id),
    ), pdf_record).cards[0]

    assert card.status == "unavailable"
    assert "核心指标不足两个" in card.unavailable_reason


def test_validator_serializes_and_restores_immutable_contract(pdf_record):
    operating = _cash_record(pdf_record, "operating_cash_flow", 1.5)
    investing = _cash_record(pdf_record, "investing_cash_flow", -2.5)
    financing = _cash_record(pdf_record, "financing_cash_flow", Decimal("3.5"))
    bundle = _validate(_cash_payload(
        _cash_row("operating_cash_flow", 1.5, operating.stable_id),
        _cash_row("investing_cash_flow", -2.5, investing.stable_id),
        _cash_row("financing_cash_flow", Decimal("3.5"), financing.stable_id),
    ), [operating, investing, financing])

    restored = VisualizationBundle.from_dict(bundle.to_dict())

    assert restored == bundle
    assert restored.cards[0].rows[2].value == 3.5
    assert isinstance(restored.cards[0].rows, tuple)
