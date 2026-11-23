"""仅重组能从同页 OCR 原始片段明确核验的财务表格行。"""

from __future__ import annotations

import calendar
import hashlib
import math
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Sequence

from .models import EntityScope, EvidenceRecord, SourceLocator, SourceType, VerificationState

_CELL_ID = re.compile(r"^(table-\d+)-cell-\d+$")
_RANGE = re.compile(r"^(\d{4})年(\d{1,2})月(\d{1,2})日(?:至|到|-)(\d{4})年(\d{1,2})月(\d{1,2})日$")
_METRICS = {"营业收入": "revenue", "营业总收入": "total_revenue", "净利润": "net_profit", "归属于母公司所有者的净利润": "parent_net_profit"}


def _metric_for_label(text: str | None) -> str | None:
    label = re.sub(r"\s+", "", text or "")
    label = re.sub(r"^(?:[一二三四五六七八九十]+[、.]|其中[:：])", "", label, count=1)
    return _METRICS.get(label)


def _valid_box(record: EvidenceRecord) -> bool:
    box = record.source_locator.bbox
    return bool(box and all(math.isfinite(value) for value in box) and box[0] < box[2] and box[1] < box[3])


def _same_row(left: EvidenceRecord, right: EvidenceRecord) -> bool:
    a, b = left.source_locator.bbox, right.source_locator.bbox
    return abs((a[1] + a[3]) / 2 - (b[1] + b[3]) / 2) <= min(a[3] - a[1], b[3] - b[1]) / 2


def _is_exact_yuan_value(record: EvidenceRecord) -> bool:
    text = (record.text or "").strip()
    if record.unit is not None or not re.fullmatch(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", text):
        return False
    try:
        return record.value is not None and record.value.is_finite() and Decimal(text.replace(",", "")) == record.value
    except InvalidOperation:
        return False


def _quarter_range(text: str, period: str) -> tuple[str, str] | None:
    match = _RANGE.fullmatch(re.sub(r"\s+", "", text))
    if not match:
        return None
    try:
        start = date(*(int(value) for value in match.groups()[:3]))
        end = date(*(int(value) for value in match.groups()[3:]))
    except ValueError:
        return None
    if (end.isoformat() != period or end.month not in {3, 6, 9, 12}
            or end.day != calendar.monthrange(end.year, end.month)[1]
            or start != date(end.year, end.month - 2, 1)):
        return None
    return start.isoformat(), end.isoformat()


def _period_range(text: str, period: str) -> tuple[str, str, str] | None:
    quarter = _quarter_range(text, period)
    if quarter:
        return (*quarter, "single_quarter")
    normalized = re.sub(r"\s+", "", text)
    annual = re.fullmatch(r"(\d{4})年度", normalized)
    if annual and period == f"{annual.group(1)}-12-31":
        try:
            year = int(annual.group(1))
            return date(year, 1, 1).isoformat(), date(year, 12, 31).isoformat(), "cumulative"
        except ValueError:
            return None
    return None


def reconstruct_ocr_financial_rows(
    records: Sequence[EvidenceRecord], *, report_id: str, period: str,
) -> list[EvidenceRecord]:
    """保守支持明确标注人民币元和调整口径的单季度或年度合并利润表。

    所有片段必须是同一页、同一提供方的高置信度定位结果；不猜测缺失的表头、单位或口径。
    """
    pages = defaultdict(list)
    for record in records:
        loc = record.source_locator
        if (record.report_id == report_id and record.source_type in {SourceType.OCR_TEXT, SourceType.OCR_TABLE}
                and loc.page and loc.provider and not record.origin_evidence_ids):
            pages[(loc.page, loc.provider)].append(record)
    rows = []
    for (page, provider), raw_items in pages.items():
        if any((item.source_type is SourceType.OCR_TABLE
                or (item.text and re.search(r"利润表|调整|单位|币种", item.text)))
               and (item.extraction_confidence < 0.8 or not item.source_locator.record_id or not _valid_box(item))
               for item in raw_items):
            continue
        items = [item for item in raw_items if item.source_locator.record_id and _valid_box(item)
                 and item.extraction_confidence >= 0.8]
        texts = [item for item in items if item.source_type is SourceType.OCR_TEXT]
        titles = [item for item in texts if item.text and re.fullmatch(r"\s*合并\s*利润表\s*", item.text)]
        other_titles = [item for item in texts if item.text and re.search(r"(?:母公司|合并)\s*(?:利润表|现金流量表|资产负债表)", item.text)]
        units = [item for item in texts if item.text and re.fullmatch(r"\s*单位\s*[:：]\s*人民币元\s*", item.text)]
        unit_notes = [item for item in texts if item.text and re.match(r"\s*(?:金额)?单位\s*[:：]", item.text)]
        currency_notes = [item for item in texts if item.text and re.match(r"\s*币种\s*[:：]", item.text)]
        adjustments = [item for item in texts if item.text and re.fullmatch(r"\s*(?:未经调整|调整前|调整后)\s*", item.text)]
        conflicting_adjustments = [item for item in texts if item.text and item not in adjustments
                                   and re.search(r"调整后|经调整|调整前", item.text)]
        if (len(titles) != 1 or len(other_titles) != 1 or len(units) != 1 or len(unit_notes) != 1
                or len(currency_notes) > 1 or any(not re.fullmatch(r"\s*币种\s*[:：]\s*人民币\s*", item.text) for item in currency_notes)
                or len(adjustments) != 1 or conflicting_adjustments):
            continue
        title, unit, adjustment = titles[0], units[0], adjustments[0]
        groups = defaultdict(list)
        for item in items:
            match = _CELL_ID.fullmatch(item.source_locator.record_id or "")
            if item.source_type is SourceType.OCR_TABLE and match:
                groups[match.group(1)].append(item)
        if len(groups) != 1 or any(len(cells) > 500 for cells in groups.values()):
            continue
        for table_id, cells in groups.items():
            headers = [(item, _period_range(item.text or "", period)) for item in cells]
            headers = [(item, dates) for item, dates in headers if dates]
            if len(headers) != 1:
                continue
            header, (start, end, basis) = headers[0]
            if any(item.source_locator.bbox[3] > header.source_locator.bbox[1] for item in (title, unit, adjustment, *currency_notes)):
                continue
            header_box = header.source_locator.bbox
            adjustment_box = adjustment.source_locator.bbox
            if not header_box[0] <= (adjustment_box[0] + adjustment_box[2]) / 2 <= header_box[2]:
                continue
            if any(item is not header and item.text and re.search(r"\d{4}年", item.text)
                   and _same_row(header, item) and item.source_locator.bbox[0] < header_box[2]
                   and item.source_locator.bbox[2] > header_box[0] for item in cells):
                continue
            for label in cells:
                metric = _metric_for_label(label.text)
                if not metric:
                    continue
                if sum(_metric_for_label(item.text) == metric for item in cells) != 1:
                    continue
                label_box, header_box = label.source_locator.bbox, header.source_locator.bbox
                if label_box[1] <= header_box[3]:
                    continue
                candidates = [item for item in cells if item.value is not None and item.value.is_finite()
                              and _same_row(label, item) and item.source_locator.bbox[0] > label_box[2]
                              and header_box[0] <= (item.source_locator.bbox[0] + item.source_locator.bbox[2]) / 2 <= header_box[2]]
                row_labels = [item for item in cells if item is not label and item.value is None and _same_row(label, item)
                              and item.source_locator.bbox[0] < header_box[0]]
                if len(candidates) != 1 or row_labels:
                    continue
                value = candidates[0]
                if not _is_exact_yuan_value(value):
                    continue
                origins = (title, unit, adjustment, *currency_notes, header, label, value)
                origin_ids = tuple(item.stable_id for item in origins)
                if len(set(origin_ids)) != len(origin_ids):
                    continue
                box = (min(label_box[0], value.source_locator.bbox[0]), min(label_box[1], value.source_locator.bbox[1]),
                       max(label_box[2], value.source_locator.bbox[2]), max(label_box[3], value.source_locator.bbox[3]))
                rows.append(EvidenceRecord(
                    report_id=report_id, entity_scope=EntityScope.CONSOLIDATED, fact_name=metric,
                    value=value.value, unit="yuan", currency="CNY", period=end, source_type=SourceType.OCR_TABLE,
                    source_locator=SourceLocator(provider=provider, page=page, section="合并利润表",
                                                 bbox=box, record_id=f"{table_id}:{label.source_locator.record_id}"),
                    extraction_confidence=min(item.extraction_confidence for item in origins),
                    verification_state=VerificationState.SINGLE_SOURCE,
                    content_hash=hashlib.sha256("|".join(origin_ids).encode()).hexdigest(),
                    parser_version="ocr-financial-row-v4", text=f"{header.text}；{label.text}：{value.text}；单位：人民币元；{adjustment.text}",
                    adjustment_state="adjusted" if adjustment.text.strip() == "调整后" else "original", raw_field_name="ocr_reconstructed_financial_row",
                    period_start=start, period_basis=basis, origin_evidence_ids=origin_ids,
                ))
    return rows
