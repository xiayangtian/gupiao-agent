"""快速结论先行、主题逐步可见的证据化财报分析管线。"""

from __future__ import annotations

import hashlib
import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import perf_counter
from typing import Any, Callable, Sequence

from .analysis_config import AnalysisConfig
from .analysis_interests import INTEREST_SEARCH_TERMS, canonical_interest
from .evidence.document import DocumentTextFragment
from .evidence.ocr import OcrCancelled, OcrUnavailable
from .evidence.ocr_financial_rows import reconstruct_ocr_financial_rows
from .evidence.resolver import period_basis_for_record
from .evidence.structured import StructuredFetchResult
from .analysis_result import (
    AnalysisDocument,
    AnalysisError,
    EvidenceReference,
    EvidenceSummary,
    FilteredTopic,
    QuickResult,
    save_analysis_document,
)
from .evidence.models import (
    EntityScope,
    EvidenceRecord,
    SourceLocator,
    SourceType,
    VerificationState,
)
from .visualizations import VisualizationBundle
from .insights import (
    InsightCandidate,
    InsightScorer,
    RankedInsights,
    filter_and_rank,
    sanitize_section,
)


EventEmitter = Callable[[str, dict[str, Any]], None]


_PARENT_SHEET_PATTERN = re.compile(
    r"母公司\s*(资产负债表|利润表|现金流量表|所有者权益变动表)"
)
_CONSOLIDATED_SHEET_TITLE = re.compile(r"(?m)^\s*合并\s*(资产负债表|利润表|现金流量表)\s*$")
_CURRENT_PERIOD_CELL_FIELD = "current_period_pdf_cell"
_NUMERIC_CELL_PATTERN = re.compile(r"[-−]?\d[\d,，]*(?:\.\d+)?")
_PERIOD_NUMBER_PATTERN = re.compile(r"\d+")
# 表头与数据行的最大垂直距离，避免跨页/跨大段空白误配。
_MAX_HEADER_ROW_DISTANCE = 500
# 只有这些明确的报表表头才可定义行名列。没有可识别的标签列时宁可不生成
# 结构图证据，也不能把本期列左侧的上期/附注列误传给模型。
_ROW_LABEL_HEADERS = frozenset({"项目", "项目名称", "科目"})
_UNSAFE_PERIOD_HEADER = re.compile(r"增加|减少|变动|计入|转入|转出|摊销|折旧|减值|发生")
_STRICT_STATEMENT_LABELS = frozenset({
    "货币资金", "营业收入", "营业总收入", "营业成本", "营业总成本", "营业利润", "利润总额", "净利润",
    "资产总计", "负债合计", "所有者权益合计", "股东权益合计", "经营活动产生的现金流量净额",
    "投资活动产生的现金流量净额", "筹资活动产生的现金流量净额",
})
_CONTINUED_STATEMENT_LABELS = {
    "资产负债表": frozenset({"货币资金", "资产总计", "负债合计", "所有者权益合计", "股东权益合计"}),
    "利润表": frozenset({"营业收入", "营业总收入", "营业成本", "营业总成本", "营业利润", "利润总额", "净利润"}),
    "现金流量表": frozenset({"经营活动产生的现金流量净额", "投资活动产生的现金流量净额", "筹资活动产生的现金流量净额"}),
}
_FULL_DATE_HEADER = re.compile(r"\d{4}年\d{1,2}月\d{1,2}日")
_ANNUAL_HEADER = re.compile(r"(\d{4})年度")


def _combine_split_date_headers(line: Sequence[Any], annual_context: bool = False) -> list[Any]:
    """只在明确的项目/附注/双日期表头中合并被拆分的日期片段。"""
    ordered = sorted(line, key=lambda item: float(item.x))
    if not {"项目", "附注"}.issubset({item.text.strip() for item in ordered}):
        return ordered
    combined: list[Any] = []
    index = 0
    while index < len(ordered):
        first = ordered[index]
        if re.fullmatch(r"\d{4}", first.text.strip()):
            if (annual_context and index + 1 < len(ordered)
                    and ordered[index + 1].text.strip() == "年度"
                    and float(ordered[index + 1].x) - float(first.x) <= 35):
                combined.append(DocumentTextFragment(first.text.strip() + "年度", float(first.x), float(first.y)))
                index += 2
                continue
            parts = [first.text.strip()]
            end = index + 1
            while end < len(ordered) and end - index <= 8:
                item = ordered[end]
                token = item.text.strip()
                if not re.fullmatch(r"\d+|[年月日]", token) or float(item.x) - float(ordered[end - 1].x) > 35:
                    break
                parts.append(token)
                end += 1
                if token == "日":
                    break
            date_text = "".join(parts)
            if _FULL_DATE_HEADER.fullmatch(date_text):
                combined.append(DocumentTextFragment(date_text, float(first.x), float(first.y)))
                index = end
                continue
        combined.append(first)
        index += 1
    if sum(bool(_FULL_DATE_HEADER.fullmatch(item.text.strip())
                or (annual_context and _ANNUAL_HEADER.fullmatch(item.text.strip()))) for item in combined) != 2:
        return ordered
    return combined

_TOPIC_STRONG_KEYWORDS = {
    "profit_structure": ("营业收入", "营业成本", "净利润", "利润总额", "毛利"),
    "balance_sheet_structure": ("资产负债", "发放贷款", "客户存款"),
    "cash_flow_structure": ("现金流", "经营活动", "投资活动", "筹资活动"),
}
_TOPIC_KEYWORDS = {
    "profit_structure": ("收入", "营收", "盈利", "利润", "成本", "毛利"),
    "balance_sheet_structure": ("资产负债", "资产", "负债", "权益", "资本", "贷款", "存款"),
    "cash_flow_structure": ("现金流", "经营活动", "投资活动", "筹资活动"),
}


def _page_entity_scope(text: str) -> EntityScope:
    """从页面标题推断财报页主体：母公司报表页归母公司，其余归合并。"""
    parent = _PARENT_SHEET_PATTERN.search(text)
    if parent and (_CONSOLIDATED_SHEET_TITLE.search(text) or "公司负责人" in text[:parent.start()]):
        return EntityScope.UNKNOWN
    if parent:
        return EntityScope.PARENT
    return EntityScope.CONSOLIDATED


def _normalized_period_digits(text: str) -> str:
    """把 2025年6月30日 / 2025-06-30 / 2025/6/30 归一到可比较的数字串。"""
    groups = _PERIOD_NUMBER_PATTERN.findall(text or "")
    if not groups:
        return ""
    parts = [groups[0].zfill(4)]
    parts.extend(group.zfill(2) for group in groups[1:3])
    return "".join(parts)


def _nearest_header_row_above(row: int, header_rows: set[int]) -> int | None:
    """PDF 纵坐标向上增长：最近的上方表头行是大于该行的最小值。"""
    candidates = [header_row for header_row in header_rows if header_row > row]
    return min(candidates) if candidates else None


@dataclass(frozen=True)
class AnalysisPipelineRequest:
    analysis_id: str
    report_id: str
    company_code: str
    company_name: str
    period: str
    pdf_path: str
    interests: tuple[str, ...] = ()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def analysis_output_stem(analysis_id: str) -> str:
    """把 analysis_id 转为可用的输出文件名（不含扩展名）。"""
    safe_id = "".join(
        character if character.isalnum() or character in "-_" else "_"
        for character in analysis_id
    ).strip("_")
    if not safe_id:
        raise ValueError("analysis_id 不能生成空文件名")
    return safe_id


def _timed_call(call, *args):
    started = perf_counter()
    return call(*args), round((perf_counter() - started) * 1000, 3)


class ProgressiveAnalysisPipeline:
    def __init__(
        self,
        *,
        structured_gateway,
        document_extractor,
        ocr_engine,
        resolver,
        insight_planner,
        insight_scorer: InsightScorer,
        quick_analyzer,
        insight_analyzer,
        output_dir: str,
        config: AnalysisConfig | None = None,
        structure_visualizer=None,
    ):
        self.structured_gateway = structured_gateway
        self.document_extractor = document_extractor
        self.ocr_engine = ocr_engine
        self.resolver = resolver
        self.insight_planner = insight_planner
        self.insight_scorer = insight_scorer
        self.quick_analyzer = quick_analyzer
        self.insight_analyzer = insight_analyzer
        self.structure_visualizer = structure_visualizer
        self.output_dir = Path(output_dir)
        self.config = config or AnalysisConfig()
        self.quick_executor = ThreadPoolExecutor(
            max_workers=self.config.quick_io_workers, thread_name_prefix="analysis-quick"
        )
        self.deep_executor = ThreadPoolExecutor(
            max_workers=self.config.deep_workers, thread_name_prefix="analysis-deep"
        )
        self.ocr_executor = ThreadPoolExecutor(
            max_workers=self.config.ocr_workers, thread_name_prefix="analysis-ocr"
        )

    def close(self):
        """服务关闭时释放 OCR 子进程与分析线程。"""
        close = getattr(self.ocr_engine, "close", None)
        if callable(close):
            close()
        for executor in (self.quick_executor, self.deep_executor, self.ocr_executor):
            executor.shutdown(wait=True, cancel_futures=True)

    @staticmethod
    def _structured_belongs_to_request(record, request):
        if record.report_id != request.report_id or record.period != request.period:
            return False
        locator = record.source_locator
        if locator.provider == "tushare":
            parts = (locator.record_id or "").split(":")
            return (len(parts) == 4 and parts[0] == locator.section
                    and parts[0] in {"income", "cashflow", "balancesheet"}
                    and parts[1].split(".")[0] == request.company_code.split(".")[0]
                    and parts[2] == request.period.replace("-", ""))
        return True

    def _paths(self, request: AnalysisPipelineRequest) -> tuple[Path, Path]:
        safe_id = analysis_output_stem(request.analysis_id)
        return self.output_dir / f"{safe_id}.json", self.output_dir / f"{safe_id}.md"

    def _save(self, document: AnalysisDocument, request: AnalysisPipelineRequest) -> None:
        document.updated_at = _now()
        save_analysis_document(document, *self._paths(request))

    @staticmethod
    def pdf_records(extracted, period: str) -> list[EvidenceRecord]:
        """页面级 PDF 文本证据；快速结论与主题 AI 只采样这里的内容。"""
        records: list[EvidenceRecord] = []
        for page in extracted.pages:
            text = page.text.strip()
            if not text:
                continue
            digest = hashlib.sha256(
                f"{extracted.pdf_hash}:{page.page_number}:{text}".encode("utf-8")
            ).hexdigest()
            records.append(EvidenceRecord(
                report_id=extracted.report_id,
                entity_scope=_page_entity_scope(text),
                fact_name=f"pdf_page_{page.page_number}",
                value=None,
                unit=None,
                currency=None,
                period=period,
                source_type=SourceType.PDF_TEXT,
                source_locator=SourceLocator(
                    provider="pdf", page=page.page_number, record_id=f"page-{page.page_number}"
                ),
                extraction_confidence=page.quality_score,
                verification_state=VerificationState.UNKNOWN_SCOPE,
                content_hash=digest,
                parser_version=extracted.parser_version,
                text=text,
            ))
        return records

    @classmethod
    def visualization_cell_records(cls, extracted, period: str) -> list[EvidenceRecord]:
        """结构图专用的本期单元格证据，只传给结构抽取器。

        表格行证据既不适合作为通用分析证据，也会稀释快速/主题 AI 的
        文本采样，因此与页面级证据分开产出。
        """
        unique: dict[str, EvidenceRecord] = {}
        previous = None
        for page in extracted.pages:
            text = page.text.strip()
            if previous is not None and page.page_number == previous.page_number + 1:
                for record in cls._continued_statement_cells(extracted, previous, page, period):
                    unique.setdefault(record.stable_id, record)
            previous = page
            if (not text or _page_entity_scope(text) is not EntityScope.CONSOLIDATED
                    or not _CONSOLIDATED_SHEET_TITLE.search(text)):
                continue
            for record in cls._current_period_cell_records(extracted, page, period):
                unique.setdefault(record.stable_id, record)
        return list(unique.values())

    @staticmethod
    def _continued_statement_cells(extracted, previous, page, period: str) -> list[EvidenceRecord]:
        """仅继承相邻上一页末尾尚未结束的明确合并报表表头。"""
        titles = list(_CONSOLIDATED_SHEET_TITLE.finditer(previous.text))
        if len(titles) != 1:
            return []
        statement = previous.text[titles[0].start():]
        if (re.search(r"公司负责人|母公司\s*(?:资产负债表|利润表|现金流量表)", statement)
                or re.search(r"公司负责人|(?m:^\s*(?:(?:合并|母公司)\s*)?(?:资产负债表|利润表|现金流量表|财务报表附注)\s*$)", page.text)
                or not re.search(r"单位\s*[：:]\s*元(?:\s|$)", statement)
                or not re.search(r"币种\s*[：:]\s*人民币", statement)):
            return []
        target = _normalized_period_digits(period)
        annual = bool(len(target) == 8 and target.endswith("1231")
                      and re.search(r"合并\s*(?:利润表|现金流量表)", statement)
                      and re.search(re.escape(target[:4]) + r"\s*年\s*1\s*[-—–至]\s*12\s*月", statement))
        def grouped(fragments):
            lines = {}
            for fragment in sorted(fragments, key=lambda item: float(item.y), reverse=True):
                y = float(fragment.y)
                row = next((key for key in lines if abs(key - y) <= 1), None)
                lines.setdefault(y if row is None else row, []).append(fragment)
            return lines
        headers = []
        for line in grouped(previous.fragments).values():
            line = _combine_split_date_headers(line, annual)
            if not {"项目", "附注"}.issubset({f.text.strip() for f in line}):
                continue
            dates = [f for f in line if _FULL_DATE_HEADER.fullmatch(f.text.strip()) or (annual and _ANNUAL_HEADER.fullmatch(f.text.strip()))]
            if len(dates) != 2:
                continue
            def digits(f):
                match = _ANNUAL_HEADER.fullmatch(f.text.strip()) if annual else None
                return match.group(1) + "1231" if match else _normalized_period_digits(f.text)
            if digits(dates[0]) == target and digits(dates[1]) < target:
                headers.append((line, dates))
        if len(headers) != 1:
            return []
        header, dates = headers[0]
        compact_statement = re.sub(r"\s+", "", statement)
        if any(re.sub(r"\s+", "", item.text) not in compact_statement for item in dates):
            return []
        label_x = next(float(f.x) for f in header if f.text.strip() == "项目")
        note_x = next(float(f.x) for f in header if f.text.strip() == "附注")
        current_x, prior_x = (float(f.x) for f in dates)
        if not label_x < note_x < current_x < prior_x:
            return []
        boundary = (current_x + prior_x) / 2
        # 标题坐标并非数值左边界，仍需在上一页看到实际双列数据作为锚点。
        anchor = False
        for row, line in grouped(previous.fragments).items():
            if row >= float(dates[0].y):
                continue
            numbers = [f for f in line if _NUMERIC_CELL_PATTERN.fullmatch(f.text.strip())]
            left = [f for f in numbers if (note_x + current_x) / 2 < float(f.x) < boundary and abs(float(f.x) - current_x) <= 30]
            right = [f for f in numbers if float(f.x) > boundary and abs(float(f.x) - prior_x) <= 30]
            if len(left) == len(right) == 1:
                anchor = True
                break
        if not anchor:
            return []
        allowed_labels = _CONTINUED_STATEMENT_LABELS[titles[0].group(1)]
        records = []
        for row, line in grouped(page.fragments).items():
            labels = [f for f in line if 0 <= float(f.x) < (label_x + note_x) / 2
                      and re.sub(r"^(?:其中[：:]|[一二三四五六七八九十]+[、.])\s*", "", f.text.strip()) in allowed_labels]
            current = [f for f in line if (note_x + current_x) / 2 < float(f.x) < boundary]
            prior = [f for f in line if float(f.x) > boundary]
            if (len(labels) != 1 or len(current) != 1 or len(prior) != 1
                    or not all(_NUMERIC_CELL_PATTERN.fullmatch(f.text.strip()) for f in (current[0], prior[0]))
                    or abs(float(current[0].x) - current_x) > 30 or abs(float(prior[0].x) - prior_x) > 30):
                continue
            line_text = f"{labels[0].text} {current[0].text}"
            digest = hashlib.sha256(f"{extracted.pdf_hash}:{previous.page_number}:{dates[0].text}:{dates[1].text}:{page.page_number}:{row}:{line_text}".encode()).hexdigest()
            index = len(records) + 1
            records.append(EvidenceRecord(report_id=extracted.report_id, entity_scope=EntityScope.CONSOLIDATED,
                fact_name=f"pdf_current_period_cell_{page.page_number}_{index}",
                value=Decimal(current[0].text.strip().replace(",", "").replace("，", "").replace("−", "-")),
                unit="yuan", currency="CNY", period=period, source_type=SourceType.PDF_TEXT,
                source_locator=SourceLocator(provider="pdf", page=page.page_number, section=f"表头第{previous.page_number}页",
                    bbox=(float(current[0].x), float(current[0].y), float(current[0].x) + 1, float(current[0].y) + 1),
                    record_id=f"continued-current-period-cell-{page.page_number}-{index}"),
                extraction_confidence=min(previous.quality_score, page.quality_score), verification_state=VerificationState.UNKNOWN_SCOPE,
                content_hash=digest, parser_version=f"{extracted.parser_version}-continued-cell-v1",
                text=f"本期表头（第{previous.page_number}页）：{dates[0].text}\n数据行：{line_text}", raw_field_name=_CURRENT_PERIOD_CELL_FIELD))
        return records

    @staticmethod
    def _current_period_cell_records(extracted, page, period: str) -> list[EvidenceRecord]:
        """把有坐标表头明确标记为本期的同列数值转为独立 PDF 证据。"""
        fragments = tuple(getattr(page, "fragments", ()) or ())
        if not fragments:
            return []
        target = _normalized_period_digits(period)
        annual_context = bool(
            target.endswith("1231") and len(target) == 8
            and re.search(r"合并\s*(?:利润表|现金流量表)", page.text)
            and re.search(re.escape(target[:4]) + r"\s*年\s*1\s*[-—–至]\s*12\s*月", page.text)
        )

        def header_period(text: str) -> str:
            annual = _ANNUAL_HEADER.fullmatch(text.strip()) if annual_context else None
            return annual.group(1) + "1231" if annual else _normalized_period_digits(text)

        lines: dict[int, list[Any]] = {}
        for fragment in fragments:
            text = getattr(fragment, "text", "")
            if not isinstance(text, str) or not text.strip():
                continue
            lines.setdefault(round(float(getattr(fragment, "y", 0.0)) / 2), []).append(fragment)
        lines = {row: _combine_split_date_headers(line, annual_context) for row, line in lines.items()}
        headers = [
            (fragment, sorted(line, key=lambda item: float(item.x)))
            for line in lines.values() for fragment in line
            if not _UNSAFE_PERIOD_HEADER.search(fragment.text)
            and (fragment.text.strip() in {"本期", "本期金额", "本期数", "期末余额", "期末数"}
                 or (target and header_period(fragment.text) == target))
        ]
        if not headers:
            return []
        # 表头行本身不是数据行；同一页存在多张报表时，数据行只能归
        # 最近的上方表头，不能跨越中间表头行绑定到上一张报表。
        header_rows = {round(float(header.y) / 2) for header, _line in headers}
        nearest_header_row = {
            row: _nearest_header_row_above(row, header_rows) for row in lines
        }
        records: list[EvidenceRecord] = []
        for header, header_line in headers:
            header_row = round(float(header.y) / 2)
            # 两个相邻表头的中点才是可审计的列边界。没有左右边界（例如
            # PDF 只提取到一个日期表头）或表头坐标重叠时，绝不猜测列宽。
            try:
                header_index = next(
                    index for index, item in enumerate(header_line) if item is header
                )
            except StopIteration:
                continue
            if header_index == 0 or header_index == len(header_line) - 1:
                continue
            left_header = header_line[header_index - 1]
            right_header = header_line[header_index + 1]
            left_x = float(left_header.x)
            header_x = float(header.x)
            right_x = float(right_header.x)
            if not left_x < header_x < right_x:
                continue
            left_boundary = (left_x + header_x) / 2
            right_boundary = (header_x + right_x) / 2
            if not left_boundary < header_x < right_boundary:
                continue
            header_y = float(header.y)
            for line_y, line in lines.items():
                if line_y in header_rows or nearest_header_row[line_y] != header_row:
                    continue
                # PDF 坐标向上增长：表头下方的数据行 y 必须更小，且限制在合理距离内。
                y = line_y * 2
                if not 0 < header_y - y <= _MAX_HEADER_ROW_DISTANCE:
                    continue
                cells = [
                    fragment for fragment in line
                    if left_boundary < float(fragment.x) < right_boundary
                ]
                if not any(_NUMERIC_CELL_PATTERN.search(fragment.text) for fragment in cells):
                    continue
                # 用同一表头行中明确的“项目/科目”等标签表头定义行名列，而不是
                # 把本期列左侧全部片段当作行名：相邻的上期数值列也可能位于左侧。
                label_headers = [
                    (index, item) for index, item in enumerate(header_line)
                    if item.text.strip() in _ROW_LABEL_HEADERS and float(item.x) < header_x
                ]
                if len(label_headers) != 1:
                    continue
                label_index, label_header = label_headers[0]
                if label_index == len(header_line) - 1:
                    continue
                label_x = float(label_header.x)
                next_label_x = float(header_line[label_index + 1].x)
                if not label_x < next_label_x:
                    continue
                # 行名列左边界取表格已知最左列（或与左侧已知列的中点），
                # 不能用反射列宽猜测，否则表格左侧的标记会被并入行名。
                label_left_boundary = (
                    label_x if label_index == 0
                    else (float(header_line[label_index - 1].x) + label_x) / 2
                )
                label_right_boundary = (label_x + next_label_x) / 2
                if not label_left_boundary <= label_x < label_right_boundary:
                    continue

                label_cells = [
                    fragment for fragment in line
                    if label_left_boundary <= float(fragment.x) < label_right_boundary
                ]
                # 某些 PDF 的列标题居中、行名左对齐；只有双日期和附注列明确，
                # 且该行存在唯一受控科目及上期数值时，才允许标题左侧的行名。
                date_headers = [item for item in header_line if _FULL_DATE_HEADER.fullmatch(item.text.strip())
                                or (annual_context and _ANNUAL_HEADER.fullmatch(item.text.strip()))]
                if (not label_cells and len(date_headers) == 2 and date_headers[0] is header
                        and header_period(date_headers[0].text) > header_period(date_headers[1].text)
                        and re.search(r"单位\s*[：:]\s*元(?:\s|$)", page.text)
                        and re.search(r"币种\s*[：:]\s*人民币", page.text)
                        and any(item.text.strip() == "附注" for item in header_line)):
                    named = [item for item in line if re.sub(r"^(?:其中[：:]|[一二三四五六七八九十]+[、.])\s*", "", item.text.strip()) in _STRICT_STATEMENT_LABELS
                             and 0 <= float(item.x) < label_x]
                    prior_x = float(date_headers[1].x)
                    prior_values = [item for item in line if float(item.x) >= (header_x + prior_x) / 2
                                    and _NUMERIC_CELL_PATTERN.fullmatch(item.text.strip())]
                    current_values = [item for item in cells if _NUMERIC_CELL_PATTERN.fullmatch(item.text.strip())]
                    if len(named) == 1 and len(prior_values) == 1 and len(current_values) == 1 and len(cells) == 1:
                        label_cells = named
                current_cells = [
                    fragment for fragment in line
                    if left_boundary < float(fragment.x) < right_boundary
                ]
                if (not label_cells or not any(re.search(r"[\u4e00-\u9fffA-Za-z]", item.text) for item in label_cells)
                        or len(current_cells) != 1
                        or not _NUMERIC_CELL_PATTERN.fullmatch(current_cells[0].text.strip())):
                    continue
                # 证据摘录只能由明确的标签列和本期列构成；上期/附注列的数值、
                # 破折号或任何文本都不能进入模型上下文。
                line_text = " ".join(
                    fragment.text for fragment in sorted(
                        [*label_cells, *current_cells], key=lambda item: item.x
                    )
                )
                evidence_text = f"本期表头：{header.text}\n数据行：{line_text}"
                unit_match = re.search(r"单位\s*[：:]\s*(亿元|万元|元)(?:\s|$)", page.text)
                unit = {"元": "yuan", "万元": "万元", "亿元": "亿元"}.get(unit_match.group(1)) if unit_match else None
                currency = "CNY" if re.search(r"币种\s*[：:]\s*人民币", page.text) else None
                value = Decimal(current_cells[0].text.strip().replace(",", "").replace("，", "").replace("−", "-"))
                digest = hashlib.sha256(
                    f"{extracted.pdf_hash}:{page.page_number}:{header.x}:{header.y}:{line_text}".encode("utf-8")
                ).hexdigest()
                cell_index = len(records) + 1
                records.append(EvidenceRecord(
                    report_id=extracted.report_id,
                    entity_scope=EntityScope.CONSOLIDATED,
                    fact_name=f"pdf_current_period_cell_{page.page_number}_{cell_index}",
                    value=value,
                    unit=unit,
                    currency=currency,
                    period=period,
                    source_type=SourceType.PDF_TEXT,
                    source_locator=SourceLocator(
                        provider="pdf", page=page.page_number,
                        bbox=(left_boundary, float(y), right_boundary, float(header_y)),
                        record_id=f"current-period-cell-{page.page_number}-{cell_index}",
                    ),
                    extraction_confidence=page.quality_score,
                    verification_state=VerificationState.UNKNOWN_SCOPE,
                    content_hash=digest,
                    parser_version=f"{extracted.parser_version}-current-period-cell-v1",
                    text=evidence_text,
                    raw_field_name=_CURRENT_PERIOD_CELL_FIELD,
                ))
        return records

    @staticmethod
    def _referenced_cell_evidence(
        visualizations: VisualizationBundle,
        cell_records: Sequence[EvidenceRecord],
    ) -> list[EvidenceRecord]:
        """返回卡片行真正引用的单元格证据，保持产出顺序稳定。"""
        referenced = {
            evidence_id
            for card in visualizations.cards
            for row in card.rows
            for evidence_id in row.evidence_ids
        }
        return [record for record in cell_records if record.stable_id in referenced]

    @staticmethod
    def _catalog_label(record: EvidenceRecord) -> str:
        if record.source_type in {
            SourceType.PDF_TEXT, SourceType.OCR_TEXT, SourceType.OCR_TABLE, SourceType.CHART,
        } and record.source_locator.page:
            return f"PDF · 第 {record.source_locator.page} 页"
        return record.fact_name

    @staticmethod
    def _catalog_excerpt(record: EvidenceRecord) -> str:
        return re.sub(r"\s+", " ", record.text or "").strip()[:240]

    @classmethod
    def _catalog(cls, records: Sequence[EvidenceRecord]) -> dict[str, EvidenceReference]:
        return {
            record.stable_id: EvidenceReference(
                record.entity_scope,
                record.period,
                None if record.value is None else str(record.value),
                record.unit,
                record.source_type,
                record.source_locator,
                record.verification_state,
                fact_name=record.fact_name,
                label=cls._catalog_label(record),
                excerpt=cls._catalog_excerpt(record),
                period_start=record.period_start if period_basis_for_record(record) != "invalid" else None,
                period_basis=period_basis_for_record(record) if period_basis_for_record(record) not in {"unknown", "invalid"} else None,
                origin_evidence_ids=record.origin_evidence_ids,
                currency=record.currency,
                adjustment_state=record.adjustment_state,
            )
            for record in records
        }

    @staticmethod
    def _summary(records: Sequence[EvidenceRecord]) -> EvidenceSummary:
        states = [record.verification_state for record in records]
        return EvidenceSummary(
            total=len(records),
            verified=states.count(VerificationState.VERIFIED),
            single_source=states.count(VerificationState.SINGLE_SOURCE),
            conflicts=states.count(VerificationState.CONFLICT),
            unknown_scope=states.count(VerificationState.UNKNOWN_SCOPE),
        )

    def _new_document(
        self,
        request: AnalysisPipelineRequest,
        quick: QuickResult,
        records: Sequence[EvidenceRecord],
    ) -> AnalysisDocument:
        timestamp = _now()
        return AnalysisDocument(
            schema_version=3,
            analysis_id=request.analysis_id,
            report_id=request.report_id,
            interests=list(request.interests),
            stage="fast_ready",
            quick=quick,
            sections=[],
            observations=[],
            filtered_topics=[],
            evidence_catalog=self._catalog(records),
            evidence_summary=self._summary(records),
            errors=[],
            created_at=timestamp,
            updated_at=timestamp,
            company_code=request.company_code,
            company_name=request.company_name,
            period=request.period,
            source_file=request.pdf_path,
            financial_validation_version=2,
        )

    @staticmethod
    def visualization_topic_ids(
        candidates: Sequence[InsightCandidate],
    ) -> dict[str, str]:
        """将动态主题按披露语义映射到结构卡片，不依赖候选 ID 或完整标题。"""
        topic_ids: dict[str, str] = {}
        for candidate in candidates:
            text = "\n".join((
                candidate.title,
                candidate.summary,
                *candidate.interest_tags,
            )).casefold()
            strong_matches = {
                card_id for card_id, keywords in _TOPIC_STRONG_KEYWORDS.items()
                if any(keyword.casefold() in text for keyword in keywords)
            }
            matches = strong_matches or {
                card_id for card_id, keywords in _TOPIC_KEYWORDS.items()
                if any(keyword.casefold() in text for keyword in keywords)
            }
            if len(matches) != 1:
                continue
            card_id = next(iter(matches))
            topic_ids.setdefault(card_id, candidate.candidate_id)
        return topic_ids

    def _rank(
        self,
        candidates: Sequence[InsightCandidate],
        records: Sequence[EvidenceRecord],
        interests: Sequence[str],
    ) -> tuple[RankedInsights, dict[str, Any]]:
        evidence = {record.stable_id: record for record in records}
        scored = [
            (candidate, self.insight_scorer.score(candidate, evidence, interests))
            for candidate in candidates
        ]
        ranked = filter_and_rank(
            scored,
            detail_threshold=self.config.detail_score_threshold,
            observation_threshold=self.config.observation_score_threshold,
            limit=self.config.max_detailed_sections,
        )
        return ranked, {candidate.candidate_id: score for candidate, score in scored}

    @staticmethod
    def _matching_pdf_support(records, cells):
        """仅把口径、原文字段和金额完全匹配的时点报表行作为 PDF 对照。"""
        allowed = {
            "total_assets": ("资产总计", {"total_assets", "资产总计"}),
            "total_liabilities": ("负债合计", {"total_liab", "负债合计"}),
        }
        links = {}
        for record in records:
            spec = allowed.get(record.fact_name)
            if (not spec or record.source_type is not SourceType.STRUCTURED
                    or record.entity_scope is not EntityScope.CONSOLIDATED
                    or record.verification_state not in {VerificationState.VERIFIED, VerificationState.SINGLE_SOURCE}
                    or period_basis_for_record(record) != "instant" or record.unit != "yuan"
                    or record.currency != "CNY" or record.value is None or not record.value.is_finite()
                    or record.raw_field_name not in spec[1]):
                continue
            matched = []
            for cell in cells:
                loc = cell.source_locator
                if (cell.report_id != record.report_id or cell.period != record.period
                        or cell.entity_scope is not EntityScope.CONSOLIDATED or cell.source_type is not SourceType.PDF_TEXT
                        or cell.raw_field_name != _CURRENT_PERIOD_CELL_FIELD or cell.unit != "yuan" or cell.currency != "CNY"
                        or cell.value is None or not cell.value.is_finite() or cell.value != record.value
                        or loc.provider != "pdf" or isinstance(loc.page, bool) or not isinstance(loc.page, int) or loc.page < 1
                        or not loc.bbox or not all(math.isfinite(item) for item in loc.bbox)
                        or loc.bbox[0] >= loc.bbox[2] or loc.bbox[1] >= loc.bbox[3]):
                    continue
                text = re.fullmatch(r"本期表头(?:（第\d+页）)?：([^\n]+)\n数据行：\s*(?:[一二三四五六七八九十]+[、.])?\s*"
                                    + re.escape(spec[0]) + r"\s+([-−]?\d[\d,，]*(?:\.\d+)?)\s*", cell.text or "")
                if not text or _normalized_period_digits(text.group(1)) != _normalized_period_digits(record.period):
                    continue
                try:
                    if Decimal(text.group(2).replace(",", "").replace("，", "").replace("−", "-")) != cell.value:
                        continue
                except Exception:
                    continue
                matched.append(cell.stable_id)
            if len(matched) == 1:
                links[record.stable_id] = (matched[0],)
        return links

    @staticmethod
    def _reconstructed_row_matches_sources(row, records):
        """重组指标只有与既有来源的原始字段语义一致时才允许交叉核验。"""
        fields = {
            "revenue": {"revenue", "营业收入"},
            "total_revenue": {"total_revenue", "营业总收入"},
            "net_profit": {"n_income", "净利润"},
            "parent_net_profit": {"n_income_attr_p", "归属于母公司所有者的净利润", "归属于母公司的净利润"},
        }.get(row.fact_name, set())
        comparable = [record for record in records
                      if record.report_id == row.report_id and record.fact_name == row.fact_name
                      and record.entity_scope == row.entity_scope and record.period == row.period
                      and record.unit == row.unit and record.currency == row.currency
                      and record.adjustment_state == row.adjustment_state
                      and period_basis_for_record(record) == period_basis_for_record(row)
                      and record.period_start == row.period_start]
        return bool(fields and comparable and all(
            record.source_type is SourceType.STRUCTURED and record.source_locator.provider
            and record.source_locator.provider != row.source_locator.provider and record.raw_field_name in fields
            for record in comparable
        ))

    @staticmethod
    def _matching_ocr_evidence(candidate, original, enriched, report_id, period):
        """只为可证明同一财务事实的定位 OCR 行触发主题更新。"""
        anchors = [original[item] for item in candidate.evidence_ids if item in original]
        available = {**original, **{record.stable_id: record for record in enriched}}
        matched = []
        for record in enriched:
            box = record.source_locator.bbox
            basis = period_basis_for_record(record)
            if (record.report_id != report_id or record.period != period
                    or record.source_type is not SourceType.OCR_TABLE or record.entity_scope is EntityScope.UNKNOWN
                    or record.value is None or not record.value.is_finite() or record.extraction_confidence < 0.8
                    or record.verification_state is not VerificationState.VERIFIED
                    or record.raw_field_name != "ocr_reconstructed_financial_row" or not record.period_start
                    or basis not in {"single_quarter", "cumulative", "reported_period"}
                    or not record.source_locator.page or not record.source_locator.record_id or not box
                    or not all(math.isfinite(coordinate) for coordinate in box)
                    or box[0] >= box[2] or box[1] >= box[3]
                    or not record.unit or not record.currency or not record.adjustment_state):
                continue
            if len(record.origin_evidence_ids) < 3:
                continue
            origins = [available.get(item) for item in record.origin_evidence_ids]
            if any(
                origin is None or origin.stable_id == record.stable_id or origin.origin_evidence_ids
                or origin.source_type not in {SourceType.OCR_TEXT, SourceType.OCR_TABLE}
                or origin.report_id != report_id or origin.source_locator.page != record.source_locator.page
                or origin.source_locator.provider != record.source_locator.provider or origin.extraction_confidence < 0.8
                or not origin.source_locator.bbox
                or not all(math.isfinite(coordinate) for coordinate in origin.source_locator.bbox)
                or origin.source_locator.bbox[0] >= origin.source_locator.bbox[2]
                or origin.source_locator.bbox[1] >= origin.source_locator.bbox[3]
                for origin in origins
            ):
                continue
            for anchor in anchors:
                if (anchor.verification_state is not VerificationState.CONFLICT
                        and anchor.value is not None and anchor.value.is_finite()
                        and anchor.report_id == record.report_id and anchor.fact_name == record.fact_name
                        and anchor.entity_scope == record.entity_scope and anchor.period == record.period
                        and period_basis_for_record(anchor) == basis and anchor.period_start == record.period_start
                        and anchor.unit == record.unit and anchor.currency == record.currency
                        and anchor.adjustment_state == record.adjustment_state):
                    matched.append(record.stable_id)
                    break
        return tuple(dict.fromkeys(matched))

    def _enrich_ocr(
        self,
        request: AnalysisPipelineRequest,
        pages: Sequence[int],
        emit: EventEmitter,
        stop_event: Event,
    ) -> tuple[list[EvidenceRecord], list[AnalysisError]]:
        records: list[EvidenceRecord] = []
        errors: list[AnalysisError] = []
        unavailable: str | None = None
        consecutive_timeouts = 0
        for page in pages:
            if stop_event.is_set():
                break
            if consecutive_timeouts >= 2:
                errors.append(AnalysisError(
                    stage="ocr", item_id=str(page), code="OCR_TIMEOUT_SKIPPED",
                    message="连续识别超时，本页未处理，请结合原文核对。", retryable=True,
                ))
                emit("extraction.page_completed", {"phase": "ocr", "page": page, "status": "skipped"})
                continue
            emit("extraction.page_started", {"phase": "ocr", "page": page})
            try:
                if unavailable is not None:
                    raise OcrUnavailable(unavailable)
                cancellable = getattr(self.ocr_engine, "enrich_cancellable", None)
                page_records = (cancellable(request.pdf_path, request.report_id, [page], stop_event)
                                if callable(cancellable) else self.ocr_engine.enrich(request.pdf_path, request.report_id, [page]))
            except OcrCancelled:
                if stop_event.is_set():
                    break
                raise
            except Exception as exc:
                consecutive_timeouts = consecutive_timeouts + 1 if isinstance(exc, TimeoutError) else 0
                if isinstance(exc, OcrUnavailable):
                    unavailable = str(exc)
                code = "OCR_UNAVAILABLE" if isinstance(exc, OcrUnavailable) else "OCR_PAGE_FAILED"
                errors.append(AnalysisError(
                    stage="ocr", item_id=str(page), code=code,
                    message=str(exc), retryable=True,
                ))
                emit("extraction.page_completed", {
                    "phase": "ocr", "page": page, "status": "failed", "error": str(exc)
                })
                continue
            chart_timeout = any(record.source_locator.section == "chart_timeout" for record in page_records)
            consecutive_timeouts = consecutive_timeouts + 1 if chart_timeout else 0
            chart_failed = any(record.source_locator.section in {"chart_unavailable", "chart_timeout"} for record in page_records)
            if chart_failed:
                page_records = [record for record in page_records if record.source_locator.section not in {"chart_unavailable", "chart_timeout"}]
                errors.append(AnalysisError(
                    stage="ocr", item_id=str(page), code="OCR_CHART_FAILED",
                    message="检测到图表，但图表解析未完成。", retryable=True,
                ))
            uncertain_numbers = any(
                record.source_type is SourceType.OCR_TABLE and record.value is None
                and re.fullmatch(r"[-+]?\d+(?:\.\d+)?%?", (record.text or "").strip().replace(",", ""))
                for record in page_records
            )
            if uncertain_numbers:
                errors.append(AnalysisError(
                    stage="ocr", item_id=str(page), code="OCR_LOW_CONFIDENCE",
                    message="表格中有数值识别置信度不足，请结合原文核对。", retryable=True,
                ))
            if not page_records and not chart_failed:
                errors.append(AnalysisError(
                    stage="ocr", item_id=str(page), code="OCR_NO_CONTENT",
                    message="未识别到页面内容，该页需要人工核验。", retryable=True,
                ))
                emit("extraction.page_completed", {
                    "phase": "ocr", "page": page, "status": "empty", "error": "未识别到页面内容"
                })
                continue
            records.extend(page_records)
            emit("extraction.page_completed", {"phase": "ocr", "page": page,
                                                "status": "partial" if chart_failed or uncertain_numbers else "completed"})
        if records and not stop_event.is_set():
            try:
                records.extend(reconstruct_ocr_financial_rows(records, report_id=request.report_id, period=request.period))
            except Exception:
                errors.append(AnalysisError(
                    "ocr", None, "ocr_row_reconstruction_failed", "OCR 表格行重组未完成，已保留原始识别内容。", True,
                ))
        return records, errors

    def _finish_cancelled(
        self, document: AnalysisDocument, request: AnalysisPipelineRequest, emit: EventEmitter
    ) -> AnalysisDocument:
        document.stage = "cancelled"
        self._save(document, request)
        emit("job.cancelled", {"analysis": document.to_dict()})
        return document

    def run(
        self,
        request: AnalysisPipelineRequest,
        emit: EventEmitter,
        stop_event: Event,
    ) -> AnalysisDocument:
        started_at = perf_counter()
        emit("job.stage_changed", {"stage": "fast_processing"})
        structured_future = self.quick_executor.submit(
            _timed_call,
            self.structured_gateway.fetch,
            request.company_code,
            request.period,
            request.report_id,
        )
        document_future = self.quick_executor.submit(
            _timed_call, self.document_extractor.extract, request.pdf_path, request.report_id
        )
        pdf_failed = False
        try:
            try:
                structured, structured_fetch_ms = structured_future.result()
            except Exception:
                structured = StructuredFetchResult([], [], {"gateway": "数据来源不可用"})
                structured_fetch_ms = round((perf_counter() - started_at) * 1000, 3)
            structured_records = [record for record in structured.records if self._structured_belongs_to_request(record, request)]
            structured_identity_failed = len(structured_records) != len(structured.records)
            try:
                extracted, pdf_extract_ms = document_future.result()
                if extracted.report_id != request.report_id:
                    raise ValueError("PDF 证据报告标识不一致")
            except Exception:
                if not structured_records:
                    raise
                extracted, pdf_extract_ms = None, round((perf_counter() - started_at) * 1000, 3)
                pdf_failed = True
            resolved = self.resolver.resolve([
                *structured_records, *(self.pdf_records(extracted, request.period) if extracted is not None else ())
            ])
            quick = self.quick_analyzer.analyze(resolved.records, request.interests)
            initial_conflict_ids = {
                record.stable_id for record in resolved.records
                if record.verification_state is VerificationState.CONFLICT
            }
            if initial_conflict_ids:
                quick.conclusions = [conclusion for conclusion in quick.conclusions
                                     if not initial_conflict_ids.intersection(conclusion.evidence_ids)]
        except Exception as exc:
            emit("job.failed", {"stage": "fast_processing", "error": str(exc)})
            raise

        document = self._new_document(request, quick, resolved.records)
        if pdf_failed:
            document.errors.append(AnalysisError(
                stage="pdf", item_id=None, code="PDF_EXTRACTION_FAILED",
                message="PDF 内容未能读取，已保留其他可用数据。", retryable=True,
            ))
        if initial_conflict_ids:
            document.errors.append(AnalysisError(
                stage="evidence", item_id=None, code="EVIDENCE_CONFLICT",
                message="部分财务证据存在冲突，相关结论需重新核验。", retryable=True,
            ))
        if not structured_records:
            document.errors.append(AnalysisError(
                stage="structured", item_id=None, code="STRUCTURED_NO_DATA",
                message="未取得结构化财务数据，已使用其他可用证据。", retryable=True,
            ))
        for provider in structured.failures:
            document.errors.append(AnalysisError(
                stage="structured", item_id=str(provider), code="STRUCTURED_SOURCE_FAILED",
                message="结构化财务数据来源不可用，已保留其他可用证据。", retryable=True,
            ))
        if structured_identity_failed:
            document.errors.append(AnalysisError(
                stage="structured", item_id="identity", code="STRUCTURED_SOURCE_FAILED",
                message="部分结构化数据与所选报告不匹配，已排除。", retryable=True,
            ))
        document.performance = {
            "structured_fetch_ms": structured_fetch_ms,
            "pdf_extract_ms": pdf_extract_ms,
            "quick_ready_ms": round((perf_counter() - started_at) * 1000, 3),
            "ocr_ms": 0.0,
            "section_ready_ms": [],
            "total_ms": 0.0,
            "cache_hit": bool(
                getattr(structured, "cache_hit", False)
                or getattr(extracted, "cache_hit", False)
            ),
            "interest_count": len(request.interests),
        }
        self._save(document, request)
        emit("job.stage_changed", {"stage": "fast_ready"})
        emit("quick.ready", {
            "quick": quick.to_dict(),
            "evidence_catalog": document.to_dict()["evidence_catalog"],
            "errors": [error.to_dict() for error in document.errors],
        })
        if stop_event.is_set():
            document.performance["total_ms"] = round((perf_counter() - started_at) * 1000, 3)
            return self._finish_cancelled(document, request, emit)

        document.stage = "deep_processing"
        self._save(document, request)
        emit("job.stage_changed", {"stage": "deep_processing"})
        ocr_pages: list[int] = []
        visual_pages = []
        if self.config.ocr_enabled and extracted is not None:
            for page in extracted.pages:
                if not page.needs_ocr:
                    continue
                if page.char_count < self.config.ocr_min_chars or page.abnormal_char_ratio > 0.08:
                    ocr_pages.append(page.page_number)
                else:
                    visual_pages.append(page)
            keywords = tuple(keyword for interest in request.interests
                             for keyword in INTEREST_SEARCH_TERMS.get(canonical_interest(interest), (interest,)))
            visual_pages.sort(key=lambda page: (
                0 if any(keyword and keyword in page.text for keyword in keywords) else 1,
                page.page_number,
            ))
            ocr_pages.extend(page.page_number for page in visual_pages[:self.config.ocr_max_visual_pages])
            skipped_pages = visual_pages[self.config.ocr_max_visual_pages:]
            for page in skipped_pages:
                document.errors.append(AnalysisError(
                    "ocr", str(page.page_number), "OCR_VISUAL_PAGE_LIMIT",
                    "图片页面超过本次增强上限，需结合原文核对。", True,
                ))
            if skipped_pages:
                self._save(document, request)
            for page in skipped_pages:
                emit("extraction.page_completed", {"phase": "ocr", "page": page.page_number, "status": "skipped"})
        ocr_future = self.ocr_executor.submit(
            _timed_call, self._enrich_ocr, request, ocr_pages, emit, stop_event
        )

        evidence = {record.stable_id: record for record in resolved.records}
        try:
            candidates = self.insight_planner.plan(evidence, request.interests)
            ranked, scores = self._rank(candidates, resolved.records, request.interests)
        except Exception:
            document.errors.append(AnalysisError(
                "deep_processing", None, "theme_planning_failed",
                "详细主题规划未完成，已保留快速结论。", True,
            ))
            self._save(document, request)
            emit("job.stage_changed", {"stage": "deep_processing", "errors": [error.to_dict() for error in document.errors]})
            candidates = ()
            ranked, scores = self._rank((), resolved.records, request.interests)
        visualization_future = None
        cell_records = []
        cells_loaded = False
        topic_ids = self.visualization_topic_ids(ranked.details)
        if self.structure_visualizer is not None and topic_ids and extracted is not None:
            try:
                cells_loaded = True
                cell_records = self.visualization_cell_records(extracted, request.period)
                visualization_future = self.deep_executor.submit(
                    self.structure_visualizer.analyze,
                    cell_records,
                    request.period,
                    topic_ids,
                )
            except Exception:
                document.errors.append(AnalysisError(
                    "deep_processing", None, "visualization_failed", "结构图分析未完成。", True
                ))
                self._save(document, request)
                emit("job.stage_changed", {"stage": "deep_processing", "errors": [error.to_dict() for error in document.errors]})
        document.observations = list(ranked.observations)
        for candidate in ranked.filtered:
            score = scores[candidate.candidate_id]
            reason = "；".join(score.disqualifiers) or "证据或重要性评分不足"
            document.filtered_topics.append(FilteredTopic(candidate.candidate_id, candidate.title, reason))
            emit("theme.filtered", {"candidate_id": candidate.candidate_id, "reason": reason})

        futures = {}
        order = {candidate.candidate_id: index for index, candidate in enumerate(ranked.details)}
        for candidate in ranked.details:
            if stop_event.is_set():
                break
            emit("theme.started", {"candidate_id": candidate.candidate_id})
            futures[self.deep_executor.submit(
                self.insight_analyzer.analyze,
                candidate,
                resolved.records,
                request.interests,
            )] = candidate
        for future in as_completed(futures):
            candidate = futures[future]
            if stop_event.is_set():
                break
            try:
                section = sanitize_section(future.result())
            except Exception as exc:
                document.errors.append(AnalysisError(
                    "deep_processing", candidate.candidate_id, "theme_failed", str(exc), True
                ))
                continue
            if not section.is_detailed_eligible:
                if section.score.disqualifiers:
                    reason = "；".join(section.score.disqualifiers)
                    document.filtered_topics.append(FilteredTopic(candidate.candidate_id, candidate.title, reason))
                else:
                    reason = "有效披露不足 3 条"
                    document.observations.append(candidate)
                emit("theme.filtered", {
                    "candidate_id": candidate.candidate_id,
                    "reason": reason,
                })
                continue
            document.sections.append(section)
            document.sections.sort(key=lambda item: order[item.section_id])
            document.performance["section_ready_ms"].append(
                round((perf_counter() - started_at) * 1000, 3)
            )
            self._save(document, request)
            section_payload = next(
                item for item in document.to_dict()["sections"]
                if item["section_id"] == section.section_id
            )
            emit("section.ready", {"section": section_payload})

        visualization_evidence: list[EvidenceRecord] = []
        if visualization_future is not None:
            try:
                visualizations = visualization_future.result()
            except Exception:
                document.errors.append(AnalysisError(
                    "deep_processing", None, "visualization_failed", "结构图分析未完成。", True
                ))
            else:
                if any(card.status in {"complete", "partial"} for card in visualizations.cards):
                    # 只有卡片行真正引用的单元格才进入证据目录，未使用的表格行
                    # 既不参与通用分析证据，也不扩大持久化体积。
                    visualization_evidence = self._referenced_cell_evidence(
                        visualizations, cell_records
                    )
                    catalog_records = [*resolved.records, *visualization_evidence]
                    document.evidence_catalog = self._catalog(catalog_records)
                    document.evidence_summary = self._summary(catalog_records)
                    document.schema_version = 4
                    document.visualizations = visualizations
                    self._save(document, request)
                    emit("visualizations.ready", {
                        "visualizations": visualizations.to_dict(),
                        "evidence_catalog": document.to_dict()["evidence_catalog"],
                        "evidence_summary": document.to_dict()["evidence_summary"],
                    })

        (ocr_records, ocr_errors), ocr_ms = ocr_future.result()
        document.performance["ocr_ms"] = ocr_ms
        document.errors.extend(ocr_errors)
        if stop_event.is_set():
            document.performance["total_ms"] = round((perf_counter() - started_at) * 1000, 3)
            return self._finish_cancelled(document, request, emit)
        final_records = resolved.records
        if ocr_records:
            ocr_records = [record for record in ocr_records
                           if record.raw_field_name != "ocr_reconstructed_financial_row"
                           or self._reconstructed_row_matches_sources(record, resolved.records)]
            merged = self.resolver.resolve([*resolved.records, *ocr_records])
            final_records = merged.records
            catalog_records = [*merged.records, *visualization_evidence]
            document.evidence_catalog = self._catalog(catalog_records)
            document.evidence_summary = self._summary(catalog_records)
            conflict_ids = {
                record.stable_id for record in merged.records
                if record.verification_state is VerificationState.CONFLICT
            }
            if conflict_ids - initial_conflict_ids:
                if document.quick is not None:
                    document.quick.conclusions = [
                        item for item in document.quick.conclusions
                        if not conflict_ids.intersection(item.evidence_ids)
                    ]
                document.sections = [
                    section for section in document.sections
                    if not conflict_ids.intersection(
                        next((candidate.evidence_ids for candidate in candidates
                              if candidate.candidate_id == section.section_id), ())
                    ) and not any(conflict_ids.intersection(finding.evidence_ids)
                                  for finding in section.findings)
                ]
                document.observations = [
                    item for item in document.observations
                    if not conflict_ids.intersection(item.evidence_ids)
                ]
                document.errors.append(AnalysisError(
                    "ocr", None, "evidence_conflict",
                    "OCR 补充证据存在冲突，相关结论已移除，需重新核验。", True,
                ))
            new_ocr_ids = {record.stable_id for record in ocr_records} - set(evidence)
            new_ocr_records = [record for record in merged.records if record.stable_id in new_ocr_ids]
            merged_by_id = {record.stable_id: record for record in merged.records}
            candidate_by_id = {candidate.candidate_id: candidate for candidate in candidates}
            for index, old_section in enumerate(document.sections):
                if stop_event.is_set():
                    break
                candidate = candidate_by_id.get(old_section.section_id)
                if candidate is None:
                    continue
                matched = self._matching_ocr_evidence(candidate, evidence, new_ocr_records, request.report_id, request.period)
                if not matched:
                    continue
                updated_candidate = replace(candidate, evidence_ids=tuple(dict.fromkeys((*candidate.evidence_ids, *matched))))
                try:
                    score = self.insight_scorer.score(updated_candidate, merged_by_id, request.interests)
                    if score.disqualifiers or score.total < self.config.detail_score_threshold:
                        continue
                    updated_section = sanitize_section(self.insight_analyzer.analyze(
                        updated_candidate, merged.records, request.interests,
                    ))
                    allowed = set(updated_candidate.evidence_ids)
                    if (updated_section.section_id != old_section.section_id or not updated_section.is_detailed_eligible
                            or not any(set(finding.evidence_ids).intersection(matched) for finding in updated_section.findings)
                            or any(not finding.evidence_ids or not set(finding.evidence_ids) <= allowed
                                   for finding in updated_section.findings)):
                        raise ValueError("更新后的主题缺少有效证据")
                    if stop_event.is_set():
                        break
                    document.sections[index] = replace(updated_section, score=score)
                    self._save(document, request)
                    snapshot = document.to_dict()
                    section_payload = next(item for item in snapshot["sections"] if item["section_id"] == old_section.section_id)
                    emit("section.updated", {"section": section_payload, "evidence_catalog": snapshot["evidence_catalog"]})
                except Exception:
                    document.errors.append(AnalysisError(
                        "ocr", candidate.candidate_id, "ocr_theme_failed", "补充证据更新主题失败，已保留原结果。", True,
                    ))
            if stop_event.is_set():
                document.performance["total_ms"] = round((perf_counter() - started_at) * 1000, 3)
                return self._finish_cancelled(document, request, emit)
            correct = getattr(self.quick_analyzer, "correct", None)
            if not conflict_ids and callable(correct) and document.quick is not None:
                corrections = list(correct(document.quick, merged.records) or ())
                for correction in corrections:
                    document.quick.corrections.append(correction)
                    self._save(document, request)
                    emit("quick.corrected", {"correction": correction.to_dict()})

        visible_ids = set()
        if document.quick is not None:
            visible_ids.update(item for conclusion in document.quick.conclusions for item in conclusion.evidence_ids)
        visible_ids.update(item for section in document.sections for finding in section.findings for item in finding.evidence_ids)
        support_candidates = [record for record in final_records if record.stable_id in visible_ids
                              and record.fact_name in {"total_assets", "total_liabilities"}]
        if support_candidates and extracted is not None and not stop_event.is_set():
            if not cells_loaded:
                try:
                    cell_records = self.visualization_cell_records(extracted, request.period)
                except Exception:
                    cell_records = []
            links = self._matching_pdf_support(support_candidates, cell_records)
            if links:
                for cell in cell_records:
                    if any(cell.stable_id in ids for ids in links.values()):
                        document.evidence_catalog.update(self._catalog([cell]))
                for evidence_id, pdf_ids in links.items():
                    if evidence_id in document.evidence_catalog:
                        document.evidence_catalog[evidence_id] = replace(document.evidence_catalog[evidence_id], pdf_support_ids=pdf_ids)
                document.evidence_summary = self._summary(tuple(document.evidence_catalog.values()))
                self._save(document, request)
                snapshot = document.to_dict()
                emit("evidence.updated", {"evidence_catalog": snapshot["evidence_catalog"], "evidence_summary": snapshot["evidence_summary"]})

        document.stage = "partial" if document.errors else "completed"
        document.performance["total_ms"] = round((perf_counter() - started_at) * 1000, 3)
        self._save(document, request)
        emit(f"job.{document.stage}", {"analysis": document.to_dict()})
        return document
