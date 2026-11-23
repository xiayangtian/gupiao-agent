"""可选的 PP-StructureV3 定向 OCR 增强。"""

from __future__ import annotations

import hashlib
import importlib
import json
import gc
import math
import os
import re
import select
import signal
import subprocess
import threading
import tempfile
import time
from dataclasses import dataclass
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Mapping, Protocol, Sequence

from .models import (
    EntityScope,
    EvidenceRecord,
    SourceLocator,
    SourceType,
    VerificationState,
)


class OcrUnavailable(RuntimeError):
    """本地 OCR 依赖不可用。"""


class OcrCancelled(RuntimeError):
    """用户停止了当前 OCR 页面。"""


class OcrWorkerExited(RuntimeError):
    """独立 OCR 进程在返回完整结果前退出。"""


class IsolatedPaddleBackend:
    """用持久本机子进程隔离 OCR 依赖；协议只传 PDF 路径和页码。"""

    _MAX_RESPONSE = 2 * 1024 * 1024

    def __init__(self, python_path, *, worker_path=None, cache_dir=None, timeout=300):
        if timeout <= 0:
            raise ValueError("OCR 超时必须大于零")
        self._python = str(python_path)
        self._worker_path = Path(worker_path) if worker_path is not None else None
        self._root = Path(__file__).resolve().parents[2]
        self._cache_dir = Path(cache_dir) if cache_dir is not None else self._root / ".venv-ocr" / "cache"
        self._timeout = float(timeout)
        self._process = None
        self._buffer = b""
        self._lock = threading.RLock()

    @property
    def process_id(self):
        process = self._process
        return process.pid if process is not None and process.poll() is None else None

    def _start(self):
        if self.process_id is not None:
            return
        self._close_unlocked()
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        env = {
            "PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONUNBUFFERED": "1",
            "PADDLE_PDX_CACHE_HOME": str(self._cache_dir), "PADDLE_PDX_MODEL_SOURCE": "BOS",
            "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True", "HF_HUB_DISABLE_TELEMETRY": "1",
            "HF_HOME": str(self._cache_dir / "huggingface"), "MODELSCOPE_CACHE": str(self._cache_dir / "modelscope"),
            "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2",
        }
        if os.environ.get("TMPDIR"):
            env["TMPDIR"] = os.environ["TMPDIR"]
        command = ([self._python, "-u", str(self._worker_path)] if self._worker_path else
                   [self._python, "-u", "-m", "financial_report_fetcher.evidence.ocr_worker"])
        try:
            self._process = subprocess.Popen(command, cwd=str(self._root), env=env,
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, close_fds=True,
                                             start_new_session=True)
        except OSError as exc:
            raise OcrUnavailable("独立 OCR 环境无法启动") from exc

    def _response(self, stop_event=None, deadline=None):
        deadline = deadline if deadline is not None else time.monotonic() + self._timeout
        process = self._process
        while b"\n" not in self._buffer:
            if stop_event is not None and stop_event.is_set():
                raise OcrCancelled("OCR 页面识别已停止")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("OCR 页面识别超时")
            ready, _, _ = select.select([process.stdout], [], [], min(remaining, 0.2) if stop_event is not None else remaining)
            if not ready:
                continue
            chunk = os.read(process.stdout.fileno(), min(65536, self._MAX_RESPONSE + 1 - len(self._buffer)))
            if not chunk:
                raise OcrWorkerExited("独立 OCR 进程意外退出")
            self._buffer += chunk
            if len(self._buffer) > self._MAX_RESPONSE:
                raise RuntimeError("OCR 响应超过大小限制")
        line, self._buffer = self._buffer.split(b"\n", 1)
        try:
            payload = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("OCR 返回数据格式无效") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("OCR 返回数据格式无效")
        return payload

    def extract_page(self, pdf_path: str, page_number: int) -> list[OcrBlock]:
        return self.extract_page_cancellable(pdf_path, page_number, None)

    @contextmanager
    def _request_lock(self, stop_event):
        if stop_event is None:
            self._lock.acquire()
        else:
            while not self._lock.acquire(timeout=0.2):
                if stop_event.is_set():
                    raise OcrCancelled("OCR 页面识别已停止")
        try:
            yield
        finally:
            self._lock.release()

    def extract_page_cancellable(self, pdf_path: str, page_number: int, stop_event) -> list[OcrBlock]:
        if not isinstance(pdf_path, str) or not pdf_path or len(pdf_path) > 4096:
            raise ValueError("OCR PDF 路径无效")
        if isinstance(page_number, bool) or not isinstance(page_number, int) or page_number < 1:
            raise ValueError("OCR 页码必须从 1 开始")
        with self._request_lock(stop_event):
            if stop_event is not None and stop_event.is_set():
                raise OcrCancelled("OCR 页面识别已停止")
            self._start()
            try:
                request = json.dumps({"pdf_path": pdf_path, "page": page_number}, ensure_ascii=False).encode("utf-8") + b"\n"
                self._process.stdin.write(request)
                self._process.stdin.flush()
                deadline = time.monotonic() + self._timeout
                partial = None
                while True:
                    try:
                        response = self._response(stop_event, deadline)
                    except TimeoutError:
                        if partial is None:
                            raise
                        self._close_unlocked()
                        return [*partial, OcrBlock(page_number, "chart_timeout", "图表解析超时", 0.0, None, "chart-timeout")]
                    except OcrWorkerExited:
                        if partial is None:
                            raise
                        self._close_unlocked()
                        return [*partial, OcrBlock(page_number, "chart_unavailable", "图表解析未完成", 0.0, None, "chart-unavailable")]
                    if stop_event is not None and stop_event.is_set():
                        raise OcrCancelled("OCR 页面识别已停止")
                    if response.get("ok") is not True:
                        if partial is not None:
                            self._close_unlocked()
                            return [*partial, OcrBlock(page_number, "chart_unavailable", "图表解析未完成", 0.0, None, "chart-unavailable")]
                        message = str(response.get("message") or "OCR 页面识别失败")[:300]
                        if response.get("kind") == "unavailable":
                            raise OcrUnavailable(message)
                        raise RuntimeError(message)
                    raw = response.get("blocks")
                    if not isinstance(raw, list) or len(raw) > 10000:
                        raise RuntimeError("OCR 返回块数量无效")
                    blocks = [OcrBlock(**item) for item in raw]
                    if any(block.page_number != page_number for block in blocks):
                        raise RuntimeError("OCR 返回页码不一致")
                    if response.get("partial") is True:
                        if partial is not None:
                            raise RuntimeError("OCR 返回重复的中间结果")
                        partial = blocks
                        continue
                    return blocks
            except OcrUnavailable:
                raise
            except Exception:
                self._close_unlocked()
                raise

    def _close_unlocked(self):
        process, self._process = self._process, None
        self._buffer = b""
        if process is None:
            return
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=3)
        for stream in (process.stdin, process.stdout):
            if stream:
                stream.close()

    def close(self):
        with self._lock:
            self._close_unlocked()


@dataclass(frozen=True)
class OcrBlock:
    page_number: int
    label: str
    text: str
    confidence: float
    bbox: tuple[float, float, float, float] | None
    block_id: str

    def __post_init__(self) -> None:
        if self.page_number < 1:
            raise ValueError("OcrBlock.page_number 必须从 1 开始")
        if not self.label.strip() or not self.block_id.strip():
            raise ValueError("OcrBlock.label 和 block_id 不能为空")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("OcrBlock.confidence 必须在 0 到 1 之间")
        if self.bbox is not None:
            if len(self.bbox) != 4:
                raise ValueError("OcrBlock.bbox 必须包含四个坐标")
            coords = tuple(float(value) for value in self.bbox)
            if not all(math.isfinite(value) for value in coords) or coords[0] > coords[2] or coords[1] > coords[3]:
                raise ValueError("OcrBlock.bbox 坐标无效")
            object.__setattr__(self, "bbox", coords)


class OcrBackend(Protocol):
    def extract_page(self, pdf_path: str, page_number: int) -> Sequence[OcrBlock]:
        """提取单个指定页面。"""


class OcrEngine(Protocol):
    def enrich(
        self,
        pdf_path: str,
        report_id: str,
        pages: Sequence[int],
    ) -> list[EvidenceRecord]:
        """把指定页面增强为统一证据。"""


def _plain_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if hasattr(value, "tolist"):
        value = value.tolist()
    return list(value) if isinstance(value, Iterable) and not isinstance(value, (str, bytes)) else []


def _bbox(value: Any) -> tuple[float, float, float, float] | None:
    points = _plain_list(value)
    if len(points) == 4 and all(isinstance(item, (int, float)) for item in points):
        coords = tuple(float(item) for item in points)
        return coords if all(math.isfinite(item) for item in coords) and coords[0] <= coords[2] and coords[1] <= coords[3] else None
    flattened: list[tuple[float, float]] = []
    for point in points:
        pair = _plain_list(point)
        if len(pair) >= 2:
            try:
                flattened.append((float(pair[0]), float(pair[1])))
            except (TypeError, ValueError):
                continue
    if not flattened:
        return None
    if not all(math.isfinite(coordinate) for point in flattened for coordinate in point):
        return None
    xs = [point[0] for point in flattened]
    ys = [point[1] for point in flattened]
    return min(xs), min(ys), max(xs), max(ys)


def _average_score(values: Any, default: float = 0.70) -> float:
    scores: list[float] = []
    for value in _plain_list(values):
        try:
            score = float(value)
        except (TypeError, ValueError):
            continue
        if 0.0 <= score <= 1.0:
            scores.append(score)
    return sum(scores) / len(scores) if scores else default


def normalize_paddle_result(payload: Mapping[str, Any], page_number: int) -> list[OcrBlock]:
    """把 PP-StructureV3 ``result.json`` 归一化为稳定的页面块。"""
    raw = payload.get("res") if isinstance(payload.get("res"), Mapping) else payload
    overall = raw.get("overall_ocr_res") or {}
    scored_texts: dict[str, list[tuple[tuple[float, float, float, float], float]]] = {}
    texts = _plain_list(overall.get("rec_texts"))
    scores = _plain_list(overall.get("rec_scores"))
    boxes = _plain_list(overall.get("rec_boxes"))
    for text, score, box in zip(texts, scores, boxes):
        key = re.sub(r"\s+", "", str(text))
        bbox = _bbox(box)
        try:
            confidence = float(score)
        except (TypeError, ValueError):
            continue
        if key and bbox and 0.0 <= confidence <= 1.0:
            scored_texts.setdefault(key, []).append((bbox, confidence))
    blocks: list[OcrBlock] = []

    table_results = raw.get("table_res_list") or []
    for table_index, table in enumerate(table_results):
        if not isinstance(table, Mapping):
            continue
        prediction = table.get("table_ocr_pred") or {}
        texts = _plain_list(prediction.get("rec_texts"))
        scores = _plain_list(prediction.get("rec_scores"))
        boxes = _plain_list(prediction.get("rec_boxes"))
        for cell_index, text in enumerate(texts):
            normalized_text = str(text).strip()
            if not normalized_text:
                continue
            confidence = _average_score(
                [scores[cell_index]] if cell_index < len(scores) else [],
                # 整页置信度不能证明单元格的识别质量，未知分数只能保留文本。
                default=0.0,
            )
            blocks.append(OcrBlock(
                page_number=page_number,
                label="table_cell",
                text=normalized_text,
                confidence=confidence,
                bbox=_bbox(boxes[cell_index]) if cell_index < len(boxes) else None,
                block_id=f"table-{table_index}-cell-{cell_index}",
            ))

    for block_index, block in enumerate(raw.get("parsing_res_list") or []):
        if not isinstance(block, Mapping):
            continue
        label = str(block.get("block_label") or "text").strip().lower()
        # 单元格结果可能只覆盖页面中的部分表格或部分单元格，不能据此丢弃
        # 页面解析给出的整表内容；两种表示均保留待后续定位和去重。
        text = str(block.get("block_content") or "").strip()
        if not text:
            continue
        bbox = _bbox(block.get("block_bbox"))
        matching_scores = []
        if bbox:
            for text_box, score in scored_texts.get(re.sub(r"\s+", "", text), ()):
                center_x = (text_box[0] + text_box[2]) / 2
                center_y = (text_box[1] + text_box[3]) / 2
                if bbox[0] <= center_x <= bbox[2] and bbox[1] <= center_y <= bbox[3]:
                    matching_scores.append(score)
        blocks.append(OcrBlock(
            page_number=page_number,
            label=label,
            text=text,
            confidence=min(matching_scores) if matching_scores else 0.70,
            bbox=bbox,
            block_id=str(block.get("block_id", block_index)),
        ))
    return blocks


class PaddleStructureBackend:
    """懒加载 PP-StructureV3，并用单页临时 PDF 保证定向处理。"""

    def __init__(self, pipeline=None, pipeline_factory=None):
        self._pipeline = pipeline
        self._pipeline_factory = pipeline_factory
        self._custom_pipeline = pipeline is not None and pipeline_factory is None
        self._chart_enabled = False
        self._chart_failed = False

    def _create_pipeline(self, chart: bool):
        if self._pipeline_factory is not None:
            return self._pipeline_factory(chart)
        try:
            module = importlib.import_module("paddleocr")
        except (ImportError, ModuleNotFoundError) as exc:
            raise OcrUnavailable(
                "本地 OCR 未安装，请执行 pip install -r requirements-ocr.txt"
            ) from exc
        return module.PPStructureV3(
            use_table_recognition=True,
            use_chart_recognition=chart,
            use_formula_recognition=False,
        )

    @property
    def pipeline(self):
        if self._pipeline is None:
            self._pipeline = self._create_pipeline(False)
        return self._pipeline

    @staticmethod
    def _predict(pipeline, path: Path, page_number: int) -> tuple[list[OcrBlock], int]:
        blocks = []
        chart_count = 0
        for result in pipeline.predict(str(path)):
            payload = result.json if hasattr(result, "json") else result
            if callable(payload):
                payload = payload()
            if not isinstance(payload, Mapping):
                raise RuntimeError("PP-StructureV3 返回了非对象结果")
            raw = payload.get("res") if isinstance(payload.get("res"), Mapping) else payload
            layout = raw.get("layout_det_res") or {}
            layout_count = sum(isinstance(item, Mapping) and str(item.get("label", "")).lower() == "chart"
                               for item in layout.get("boxes", ()))
            parsing_count = sum(isinstance(item, Mapping) and str(item.get("block_label", "")).lower() == "chart"
                                for item in raw.get("parsing_res_list", ()))
            chart_count += max(layout_count, parsing_count)
            blocks.extend(normalize_paddle_result(payload, page_number))
        return blocks, chart_count

    def extract_page(self, pdf_path: str, page_number: int) -> list[OcrBlock]:
        return self.extract_page_with_partial(pdf_path, page_number, None)

    def extract_page_with_partial(self, pdf_path: str, page_number: int, on_partial) -> list[OcrBlock]:
        pipeline = self.pipeline
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(pdf_path)
        if page_number < 1 or page_number > len(reader.pages):
            raise ValueError(f"OCR 页码超出 PDF 范围: {page_number}")
        with tempfile.TemporaryDirectory(prefix="gp-agent-ocr-") as directory:
            page_path = Path(directory) / f"page-{page_number}.pdf"
            writer = PdfWriter()
            writer.add_page(reader.pages[page_number - 1])
            with page_path.open("wb") as handle:
                writer.write(handle)
            blocks, chart_count = self._predict(pipeline, page_path, page_number)
            has_chart = chart_count > 0
            if has_chart and not self._chart_enabled and not self._custom_pipeline:
                if not self._chart_failed:
                    if on_partial is not None:
                        on_partial(blocks)
                    try:
                        self._pipeline = None
                        del pipeline
                        gc.collect()
                        chart_pipeline = self._create_pipeline(True)
                        chart_blocks, rerun_count = self._predict(chart_pipeline, page_path, page_number)
                        if not any(block.label == "chart" and block.text.strip() for block in chart_blocks):
                            raise RuntimeError("未获得图表解析结果")
                        self._pipeline = chart_pipeline
                        self._chart_enabled = True
                        if sum(block.label == "chart" and bool(block.text.strip()) for block in chart_blocks) < max(chart_count, rerun_count):
                            chart_blocks.append(OcrBlock(page_number, "chart_unavailable", "部分图表解析未完成", 0.0, None, "chart-unavailable"))
                        return chart_blocks
                    except Exception:
                        self._chart_failed = True
                        self._pipeline = None
                blocks.append(OcrBlock(page_number, "chart_unavailable", "图表解析未完成", 0.0, None, "chart-unavailable"))
            elif has_chart and self._chart_enabled and sum(block.label == "chart" and bool(block.text.strip()) for block in blocks) < chart_count:
                blocks.append(OcrBlock(page_number, "chart_unavailable", "图表解析未完成", 0.0, None, "chart-unavailable"))
            return blocks


def select_ocr_backend(project_root: Path | None = None) -> OcrBackend:
    """优先项目独立环境；未配置时保持原有可选进程内后端。"""
    root = Path(project_root) if project_root is not None else Path(__file__).resolve().parents[2]
    python_path = root / ".venv-ocr" / "bin" / "python"
    if os.name == "posix" and python_path.is_file() and os.access(python_path, os.X_OK):
        return IsolatedPaddleBackend(python_path, cache_dir=root / ".venv-ocr" / "cache")
    return PaddleStructureBackend()


def _numeric_value(text: str) -> tuple[Decimal | None, str | None]:
    normalized = text.strip().replace(",", "")
    match = re.fullmatch(r"([-+]?\d+(?:\.\d+)?)(%)?", normalized)
    if not match:
        return None, None
    try:
        value = Decimal(match.group(1))
    except InvalidOperation:
        return None, None
    return value, "percent" if match.group(2) else None


def _source_type(label: str) -> SourceType:
    normalized = label.lower()
    if normalized in {"table", "table_cell"}:
        return SourceType.OCR_TABLE
    if "chart" in normalized:
        return SourceType.CHART
    return SourceType.OCR_TEXT


def _block_hash(block: OcrBlock) -> str:
    payload = json.dumps(
        {
            "page": block.page_number,
            "label": block.label,
            "text": block.text,
            "confidence": block.confidence,
            "bbox": block.bbox,
            "block_id": block.block_id,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class PaddleStructureEngine:
    parser_version = "pp-structure-v3-normalize-v3"

    def __init__(self, backend: OcrBackend | None = None, min_confidence: float = 0.80):
        if not 0.0 <= min_confidence <= 1.0:
            raise ValueError("min_confidence 必须在 0 到 1 之间")
        self._backend = backend if backend is not None else select_ocr_backend()
        self._min_confidence = min_confidence

    def enrich(
        self,
        pdf_path: str,
        report_id: str,
        pages: Sequence[int],
    ) -> list[EvidenceRecord]:
        return self.enrich_cancellable(pdf_path, report_id, pages, None)

    def enrich_cancellable(
        self, pdf_path: str, report_id: str, pages: Sequence[int], stop_event,
    ) -> list[EvidenceRecord]:
        selected_pages: list[int] = []
        for raw_page in pages:
            page_number = int(raw_page)
            if page_number < 1:
                raise ValueError("OCR 页码必须从 1 开始")
            if page_number not in selected_pages:
                selected_pages.append(page_number)

        records: list[EvidenceRecord] = []
        for page_number in selected_pages:
            cancellable = getattr(self._backend, "extract_page_cancellable", None)
            blocks = (cancellable(pdf_path, page_number, stop_event) if callable(cancellable) and stop_event is not None
                      else self._backend.extract_page(pdf_path, page_number))
            for block in blocks:
                if block.page_number != page_number:
                    raise ValueError(f"OCR 返回页码 {block.page_number} 与请求页码 {page_number} 不一致")
                source_type = _source_type(block.label)
                value: Decimal | None = None
                unit: str | None = None
                if source_type is SourceType.OCR_TABLE and block.confidence >= self._min_confidence:
                    value, unit = _numeric_value(block.text)
                fact_name = {
                    SourceType.OCR_TABLE: "ocr_table_cell",
                    SourceType.CHART: "ocr_chart",
                    SourceType.OCR_TEXT: "ocr_text",
                }[source_type]
                records.append(EvidenceRecord(
                    report_id=report_id,
                    entity_scope=EntityScope.UNKNOWN,
                    fact_name=fact_name,
                    value=value,
                    unit=unit,
                    currency=None,
                    period="unknown",
                    source_type=source_type,
                    source_locator=SourceLocator(
                        provider="paddleocr",
                        page=page_number,
                        section=block.label,
                        bbox=block.bbox,
                        record_id=block.block_id,
                    ),
                    extraction_confidence=block.confidence,
                    verification_state=VerificationState.UNKNOWN_SCOPE,
                    content_hash=_block_hash(block),
                    parser_version=self.parser_version,
                    text=block.text,
                ))
        return records

    def close(self):
        close = getattr(self._backend, "close", None)
        if callable(close):
            close()
