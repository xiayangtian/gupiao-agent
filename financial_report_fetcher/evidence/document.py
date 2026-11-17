"""PDF 逐页原生文本提取与定向 OCR 质量判定。"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class DocumentTextFragment:
    """PDF 原生文本片段及其页内起点，用于审计表格列归属。"""

    text: str
    x: float
    y: float


@dataclass(frozen=True)
class DocumentPage:
    page_number: int
    text: str
    char_count: int
    abnormal_char_ratio: float
    table_alignment_score: float
    visual_area_ratio: float
    quality_score: float
    needs_ocr: bool
    fragments: tuple[DocumentTextFragment, ...] = ()

    def __post_init__(self) -> None:
        if self.page_number < 1:
            raise ValueError("page_number 必须从 1 开始")
        for name in (
            "abnormal_char_ratio",
            "table_alignment_score",
            "visual_area_ratio",
            "quality_score",
        ):
            if not 0.0 <= getattr(self, name) <= 1.0:
                raise ValueError(f"{name} 必须在 0 到 1 之间")


@dataclass(frozen=True)
class DocumentExtraction:
    report_id: str
    pdf_hash: str
    pages: tuple[DocumentPage, ...]
    parser_version: str = "pypdf-page-v2"

    def __post_init__(self) -> None:
        if not self.report_id.strip():
            raise ValueError("report_id 不能为空")
        if len(self.pdf_hash) != 64:
            raise ValueError("pdf_hash 必须是 SHA-256 十六进制摘要")


def _table_alignment_score(text: str) -> float:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return 0.0
    aligned = 0
    for line in lines:
        cells = [cell for cell in re.split(r"\t+|\s{2,}|\|", line) if cell.strip()]
        if len(cells) >= 2 and any(character.isdigit() for character in line):
            aligned += 1
    return min(1.0, aligned / len(lines))


def score_page(
    page_number: int,
    text: str,
    visual_area_ratio: float,
    min_chars: int,
) -> DocumentPage:
    """根据文字密度、异常字符和视觉占比生成确定性 OCR 判定。"""
    if min_chars <= 0:
        raise ValueError("min_chars 必须大于 0")
    normalized_text = text or ""
    char_count = len(normalized_text.strip())
    abnormal_count = sum(
        character == "\ufffd"
        or (unicodedata.category(character) == "Cc" and character not in "\n\r\t")
        for character in normalized_text
    )
    abnormal_ratio = abnormal_count / max(len(normalized_text), 1)
    visual_ratio = max(0.0, min(1.0, float(visual_area_ratio)))
    table_score = _table_alignment_score(normalized_text)
    quality = max(
        0.0,
        min(
            1.0,
            0.55 * min(char_count / min_chars, 1.0)
            + 0.30 * (1.0 - abnormal_ratio)
            + 0.15 * (1.0 - visual_ratio),
        ),
    )
    needs_ocr = (
        char_count < min_chars
        or abnormal_ratio > 0.08
        or visual_ratio >= 0.08
    )
    return DocumentPage(
        page_number=page_number,
        text=normalized_text,
        char_count=char_count,
        abnormal_char_ratio=abnormal_ratio,
        table_alignment_score=table_score,
        visual_area_ratio=visual_ratio,
        quality_score=quality,
        needs_ocr=needs_ocr,
    )


def _default_visual_ratio(page: Any) -> float:
    """估计页面内最大栅格图片的可见面积；无法定位时不猜测面积。"""
    def resolve(value):
        return value.get_object() if hasattr(value, "get_object") else value

    try:
        box = tuple(float(value) for value in page.cropbox)
        page_area = (box[2] - box[0]) * (box[3] - box[1])
        resources = resolve(page.get("/Resources", {}))
        objects = resolve(resources.get("/XObject", {}))
        image_names = set()
        for name, item in objects.items():
            try:
                if str(resolve(item).get("/Subtype", "")) == "/Image":
                    image_names.add(str(name))
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
        if page_area <= 0 or not image_names:
            return 0.0
        largest = 0.0

        def visit(operator, operands, matrix, _text_matrix):
            nonlocal largest
            if operator != b"Do" or not operands or str(operands[0]) not in image_names:
                return
            try:
                a, b, c, d, e, f = (float(value) for value in matrix[:6])
                if not all(math.isfinite(value) for value in (a, b, c, d, e, f)):
                    return
                xs = (e, e + a, e + c, e + a + c)
                ys = (f, f + b, f + d, f + b + d)
                width, height = max(xs) - min(xs), max(ys) - min(ys)
                if width <= 0 or height <= 0:
                    return
                visible_width = max(0.0, min(max(xs), box[2]) - max(min(xs), box[0]))
                visible_height = max(0.0, min(max(ys), box[3]) - max(min(ys), box[1]))
                visible_fraction = visible_width * visible_height / (width * height)
                largest = max(largest, abs(a * d - b * c) * visible_fraction / page_area)
            except (TypeError, ValueError, OverflowError, IndexError):
                return

        page.extract_text(visitor_operand_before=visit)
        return min(1.0, largest)
    except Exception:
        # 布局不可读不应阻塞原文提取，低文字量检测仍会兜底。
        return 0.0


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class DocumentExtractor:
    """保留整份 PDF 的逐页原生文本，并标记需要视觉增强的页面。"""

    parser_version = "pypdf-page-v2"

    def __init__(
        self,
        *,
        reader_factory: Callable[[str], Any] | None = None,
        visual_ratio_estimator: Callable[[Any], float] | None = None,
        min_chars: int = 120,
    ):
        if min_chars <= 0:
            raise ValueError("min_chars 必须大于 0")
        self._reader_factory = reader_factory
        self._visual_ratio_estimator = visual_ratio_estimator or _default_visual_ratio
        self._min_chars = min_chars

    def _reader(self, pdf_path: str):
        if self._reader_factory is not None:
            return self._reader_factory(pdf_path)
        from pypdf import PdfReader

        return PdfReader(pdf_path)

    @staticmethod
    def _page_text_and_fragments(page: Any) -> tuple[str, tuple[DocumentTextFragment, ...]]:
        fragments: list[DocumentTextFragment] = []

        def visitor(text: str, cm: Any, tm: Any, _font: Any, _size: Any) -> None:
            if (not text or not text.strip() or not isinstance(tm, (list, tuple)) or len(tm) < 6
                    or not isinstance(cm, (list, tuple)) or len(cm) < 6):
                return
            try:
                x, y = float(tm[4]), float(tm[5])
                a, b, c, d, e, f = (float(value) for value in cm[:6])
                page_x, page_y = a * x + c * y + e, b * x + d * y + f
            except (TypeError, ValueError, OverflowError):
                return
            if math.isfinite(page_x) and math.isfinite(page_y):
                fragments.append(DocumentTextFragment(text.strip(), page_x, page_y))

        try:
            text = page.extract_text(visitor_text=visitor) or ""
        except TypeError:
            # 旧版 pypdf 不提供 visitor_text；没有坐标即不能生成结构图证据。
            return page.extract_text() or "", ()
        return text, tuple(fragments)

    def extract(self, pdf_path: str, report_id: str) -> DocumentExtraction:
        path = Path(pdf_path)
        reader = self._reader(str(path))
        pages = tuple(
            self._scored_page(index, page)
            for index, page in enumerate(reader.pages, start=1)
        )
        return DocumentExtraction(
            report_id=report_id,
            pdf_hash=_sha256_file(str(path)),
            pages=pages,
            parser_version=self.parser_version,
        )

    def _scored_page(self, page_number: int, page: Any) -> DocumentPage:
        text, fragments = self._page_text_and_fragments(page)
        scored = score_page(
            page_number=page_number,
            text=text,
            visual_area_ratio=self._visual_ratio_estimator(page),
            min_chars=self._min_chars,
        )
        return DocumentPage(
            page_number=scored.page_number,
            text=scored.text,
            char_count=scored.char_count,
            abnormal_char_ratio=scored.abnormal_char_ratio,
            table_alignment_score=scored.table_alignment_score,
            visual_area_ratio=scored.visual_area_ratio,
            quality_score=scored.quality_score,
            needs_ocr=scored.needs_ocr,
            fragments=fragments,
        )
