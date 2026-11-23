"""渐进式分析管线的 AI 适配器；模型生成内容，程序约束证据引用。"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Mapping, Sequence

from .analysis_config import AnalysisConfig
from .analysis_interests import INTEREST_SEARCH_TERMS, canonical_interest
from .analysis_pipeline import ProgressiveAnalysisPipeline
from .analysis_result import QuickConclusion, QuickResult
from .financial_calculations import derive_financial_ratios
from .visualizations import (
    CARD_SPECS,
    CURRENT_PERIOD_CELL_FIELD,
    VisualizationBundle,
    validate_visualization_payload,
)
from .evidence.document import DocumentExtractor
from .evidence.models import EntityScope, EvidenceRecord, SourceType, VerificationState
from .evidence.ocr import PaddleStructureEngine
from .evidence.resolver import (EvidenceResolver, has_incompatible_period_bases,
                                period_basis_for_record, single_quarter_statement_unmarked)
from .evidence.structured import build_structured_gateway
from .insights import (
    InsightCandidate,
    InsightFinding,
    InsightPlanner,
    InsightScorer,
    InsightSection,
)


# 结构化证据全量保留；文本类证据封顶抽样，防止输入过大导致模型输出被截断。
_TEXT_KEYWORD_PATTERN = re.compile(
    r"(资产负债表|利润表|现金流量表|所有者权益变动表|经营情况|主营业务)"
)
TEXT_EVIDENCE_LIMIT = 40
TEXT_EVIDENCE_CHARS = 240
STRUCTURED_TEXT_CHARS = 300
MAX_PLANNER_CANDIDATES = 8
_CALCULATION_LABELS = {
    "net_profit_margin": ("净利率", "净利润率"),
    "parent_net_profit_margin": ("归母净利率", "归母净利润率"),
    "operating_cash_to_profit": ("现金流与净利润", "现金流/净利润", "现金流净利润比"),
}
_RATIO_PATTERN = re.compile(r"(?<![\d.])(-?\d+(?:\.\d+)?)\s*([%％倍])")
_REVENUE_AMOUNT_PATTERN = re.compile(
    r"(营业总收入|营业收入)\s*(?:(?:为|约|达|达到|[:：])\s*){0,2}"
    r"([-+]?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?)\s*(亿元|万元|元)"
)


def _has_calculation_label(text: str, metric: str) -> bool:
    labels = _CALCULATION_LABELS.get(metric, ())
    if metric == "net_profit_margin":
        return any(re.search(r"(?<!归母)(?<!母公司)" + re.escape(label), text) for label in labels)
    return any(label in text for label in labels)


def _direct_ratio_disclosure(text: str, evidence_ids: Sequence[str], evidence: Mapping[str, EvidenceRecord]) -> bool:
    ratios = list(_RATIO_PATTERN.finditer(text))
    metrics = {metric for metric in _CALCULATION_LABELS if _has_calculation_label(text, metric)}
    if len(ratios) != 1 or len(metrics) != 1:
        return False
    stated = Decimal(ratios[0].group(1))
    unit = "%" if ratios[0].group(2) == "％" else ratios[0].group(2)
    quantum = Decimal(1).scaleb(stated.as_tuple().exponent)
    claim_years = set(re.findall(r"(\d{4})年", text))
    for evidence_id in evidence_ids:
        record = evidence.get(evidence_id)
        if record is None or record.source_type not in {SourceType.PDF_TEXT, SourceType.OCR_TEXT}:
            continue
        if claim_years and claim_years != {record.period[:4]}:
            continue
        content = record.text or ""
        for disclosed in _RATIO_PATTERN.finditer(content):
            nearby = content[max(0, disclosed.start() - 50):disclosed.end() + 20]
            years = set(re.findall(r"(\d{4})年", nearby))
            disclosed_unit = "%" if disclosed.group(2) == "％" else disclosed.group(2)
            try:
                if (len(list(_RATIO_PATTERN.finditer(nearby))) == 1
                        and _has_calculation_label(nearby, next(iter(metrics)))
                        and (not years or years == {record.period[:4]})
                        and disclosed_unit == unit
                        and Decimal(disclosed.group(1)).quantize(quantum, rounding=ROUND_HALF_UP) == stated):
                    return True
            except InvalidOperation:
                continue
    return False


def _unsupported_single_ratio(text: str, evidence_ids: Sequence[str], calculations: Sequence[dict],
                              evidence: Mapping[str, EvidenceRecord]) -> bool:
    """仅核对单指标、单数值的直接比率陈述；变化率与复杂句保守跳过。"""
    if any(word in text for word in ("同比", "环比", "增长", "下降", "提升", "下滑", "变化", "百分点")):
        return False
    ratios = list(_RATIO_PATTERN.finditer(text))
    calculation_metrics = {item["metric"] for item in calculations}
    if (len(ratios) == 1 and "归母净利润" in text
            and _has_calculation_label(text, "net_profit_margin")
            and not any(label in text for label in ("归母净利率", "归母净利润率", "全部净利润", "总净利润"))
            and {"net_profit_margin", "parent_net_profit_margin"}.issubset(calculation_metrics)):
        return True
    metrics = {metric for metric in _CALCULATION_LABELS if _has_calculation_label(text, metric)}
    if len(ratios) != 1 or len(metrics) != 1:
        return False
    match = ratios[0]
    unit = "%" if match.group(2) == "％" else match.group(2)
    candidates = [item for item in calculations if item["metric"] in metrics and item["unit"] == unit]
    stated = Decimal(match.group(1))
    quantum = Decimal(1).scaleb(stated.as_tuple().exponent)
    try:
        if _direct_ratio_disclosure(text, evidence_ids, evidence):
            return bool(candidates) and not all(
                Decimal(item["value"]).quantize(quantum, rounding=ROUND_HALF_UP) == stated for item in candidates
            )
        if not candidates:
            return True
        return not any(Decimal(item["value"]).quantize(quantum, rounding=ROUND_HALF_UP) == stated
                       and set(item["evidence_ids"]).issubset(evidence_ids) for item in candidates)
    except InvalidOperation:
        return True


def _missing_calculation_inputs(text: str, evidence_ids: Sequence[str], calculations: Sequence[dict],
                                evidence: Mapping[str, EvidenceRecord]) -> bool:
    """识别与本次计算一致的指标数值，要求引用全部输入。"""
    if _direct_ratio_disclosure(text, evidence_ids, evidence):
        return False
    matched: dict[tuple[str, str, str], list[dict]] = {}
    for calculation in calculations:
        if not _has_calculation_label(text, calculation["metric"]):
            continue
        for match in _RATIO_PATTERN.finditer(text):
            unit = "%" if match.group(2) == "％" else match.group(2)
            try:
                stated = Decimal(match.group(1))
                quantum = Decimal(1).scaleb(stated.as_tuple().exponent)
                same = (unit == calculation["unit"]
                        and Decimal(calculation["value"]).quantize(quantum, rounding=ROUND_HALF_UP) == stated)
            except InvalidOperation:
                same = False
            if same:
                key = (calculation["metric"], calculation["value"], calculation["unit"])
                matched.setdefault(key, []).append(calculation)
    return any(not any(set(item["evidence_ids"]).issubset(evidence_ids) for item in candidates)
               for candidates in matched.values())


def _safely_retained_missing_inputs(text: str, evidence_ids: Sequence[str], calculations: Sequence[dict],
                                    evidence: Mapping[str, EvidenceRecord]) -> bool:
    """仅保留唯一可复算且数值相符、但引用缺失输入的简单比率。"""
    if any(word in text for word in ("同比", "环比", "增长", "下降", "提升", "下滑", "变化", "百分点")):
        return False
    ratios = list(_RATIO_PATTERN.finditer(text))
    metrics = {metric for metric in _CALCULATION_LABELS if _has_calculation_label(text, metric)}
    if len(ratios) != 1 or len(metrics) != 1:
        return False
    metric = next(iter(metrics))
    if metric == "net_profit_margin" and "归母净利润" in text and not any(
        label in text for label in ("全部净利润", "总净利润")
    ):
        return False
    unit = "%" if ratios[0].group(2) == "％" else ratios[0].group(2)
    candidates = [item for item in calculations if item["metric"] == metric and item["unit"] == unit]
    if not candidates:
        required = {
            "net_profit_margin": {"revenue", "net_profit"},
            "parent_net_profit_margin": {"revenue", "parent_net_profit"},
            "operating_cash_to_profit": {"operating_cash_flow", "net_profit"},
        }[metric]
        expected_unit = "倍" if metric == "operating_cash_to_profit" else "%"
        cited = [evidence[item] for item in evidence_ids if item in evidence]
        years = set(re.findall(r"(\d{4})年", text))
        return (unit == expected_unit and bool(cited)
                and all(item.source_type is SourceType.STRUCTURED for item in cited)
                and all(item.entity_scope is not EntityScope.UNKNOWN for item in cited)
                and len({(item.report_id, item.entity_scope, item.period) for item in cited}) == 1
                and (not years or (len(years) == 1 and all(item.period[:4] in years for item in cited)))
                and any(item.fact_name in required and item.value is not None and item.value.is_finite()
                        and item.currency == "CNY" and item.unit in {"元", "yuan"} for item in cited))
    years = set(re.findall(r"(\d{4})年", text))
    if years and (len(candidates) != 1 or any(
        item not in evidence or evidence[item].period[:4] not in years
        for item in candidates[0]["evidence_ids"]
    ) or len(years) != 1):
        return False
    return (len(candidates) == 1
            and bool(set(evidence_ids) & set(candidates[0]["evidence_ids"]))
            and _missing_calculation_inputs(text, evidence_ids, candidates, evidence))


def _ratio_calculation_year_mismatch(text: str, evidence_ids: Sequence[str], calculations: Sequence[dict]) -> bool:
    """仅拦截单一年份、单指标直接比率与已引用公式期间明确不一致。"""
    if any(word in text for word in ("同比", "环比", "增长", "下降", "提升", "下滑", "变化", "百分点")):
        return False
    years = set(re.findall(r"(\d{4})年", text))
    ratios = list(_RATIO_PATTERN.finditer(text))
    metrics = {metric for metric in _CALCULATION_LABELS if _has_calculation_label(text, metric)}
    if len(years) != 1 or len(ratios) != 1 or len(metrics) != 1:
        return False
    unit = "%" if ratios[0].group(2) == "％" else ratios[0].group(2)
    candidates = [item for item in calculations if item["metric"] in metrics and item["unit"] == unit
                  and set(item["evidence_ids"]).issubset(evidence_ids)]
    return bool(candidates) and all(item.get("period", "")[:4] not in years for item in candidates)


def _revenue_label_mismatch(text: str, records: Sequence[EvidenceRecord]) -> bool:
    """仅对语义明确的结构化和重组 OCR 财务事实检查收入类型。"""
    if not records or any(
        record.source_type is not SourceType.STRUCTURED
        and not (record.source_type is SourceType.OCR_TABLE
                 and record.raw_field_name == "ocr_reconstructed_financial_row")
        for record in records
    ):
        return False
    total = "营业总收入" in text
    operating = bool(re.search(r"营业收入", text))
    names = {record.fact_name for record in records}
    if not names.intersection({"revenue", "total_revenue"}):
        return False
    return ((operating and not total and "revenue" not in names)
            or (total and not operating and "total_revenue" not in names))


def _revenue_amount_mismatch(text: str, records: Sequence[EvidenceRecord]) -> bool:
    """只核对紧邻收入名称的单一明确金额，按显示精度比较人民币元。"""
    if not records or any(
        record.source_type is not SourceType.STRUCTURED
        and not (record.source_type is SourceType.OCR_TABLE
                 and record.raw_field_name == "ocr_reconstructed_financial_row")
        for record in records
    ):
        return False
    matches = list(_REVENUE_AMOUNT_PATTERN.finditer(text))
    for match in matches:
        label, raw, unit = match.groups()
        years = set(re.findall(r"(\d{4})年", text[max(0, match.start() - 12):match.start()]))
        if len(years) > 1:
            continue
        metric = "total_revenue" if label == "营业总收入" else "revenue"
        if sum(item.group(1) == label for item in matches) != 1:
            continue
        comparable = [record for record in records if record.fact_name == metric and record.unit in {"yuan", "元"}
                      and record.currency == "CNY" and record.value is not None and record.value.is_finite()]
        if years and comparable and all(record.period[:4] not in years for record in comparable):
            return True
        candidates = [record for record in comparable if not years or record.period[:4] in years]
        if not candidates:
            continue
        try:
            stated = Decimal(raw.replace(",", "").replace("，", ""))
            quantum = Decimal(1).scaleb(stated.as_tuple().exponent)
            scale = {"亿元": Decimal("100000000"), "万元": Decimal("10000"), "元": Decimal("1")}[unit]
            if all((record.value / scale).quantize(quantum, rounding=ROUND_HALF_UP) != stated for record in candidates):
                return True
        except (InvalidOperation, OverflowError):
            continue
    return False
STRUCTURE_VISUALIZATION_PROMPT = (
    "你是财报结构数据抽取器。仅根据输入的 PDF 原文页证据输出 JSON；"
    "禁止计算、估算、补全或使用未输入证据。每行必须是本报告期合并口径的原始披露，"
    "金额统一为亿元。仅输出获允许的卡片和指标，引用输入 evidence_id；"
    "未披露或无法确认时省略该行。cards 中每项包含 id、kind、rows；"
    "rows 每项包含 metric_id、label、value、unit、direction、evidence_ids、period、"
    "entity_scope、page、excerpt。"
)


def _page_order(record) -> int:
    locator = record.source_locator
    page = getattr(locator, "page", None) if locator is not None else None
    return page if isinstance(page, int) else 10 ** 9


def _recover_truncated_json(content: str) -> dict[str, Any] | None:
    """输出可能被截断：先尝试完整对象带尾随文字，再回溯到最后一个完整对象前缀。"""
    stripped = content.rstrip()
    if not stripped:
        return None
    try:
        parsed, _end = json.JSONDecoder().raw_decode(stripped)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    attempts = 0
    for end in range(len(stripped) - 1, -1, -1):
        if stripped[end] != "}":
            continue
        candidate = stripped[: end + 1]
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            attempts += 1
            if attempts >= 20:
                break
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _parse_json(text: str) -> dict[str, Any]:
    content = text.strip()
    if content.startswith("```"):
        lines = content.splitlines()
        content = "\n".join(lines[1:-1])
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        recovered = _recover_truncated_json(content)
        if recovered is None:
            raise
        data = recovered
    if not isinstance(data, dict):
        raise ValueError("AI 分析结果必须是 JSON 对象")
    return data


def _evidence_payload(
    records: Sequence[EvidenceRecord], terms: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """按当前关注点选择同页片段，保留固定输入预算和原始证据身份。"""
    search_terms = tuple(
        keyword
        for term in terms if isinstance(term, str) and len(term.strip()) >= 2
        for keyword in INTEREST_SEARCH_TERMS.get(canonical_interest(term), (term.strip(),))
    )

    def excerpt(record: EvidenceRecord) -> str:
        content = record.text or ""
        if record.source_type is SourceType.STRUCTURED:
            return content[:STRUCTURED_TEXT_CHARS]
        positions: list[int] = []
        for term in search_terms:
            position = content.find(term)
            if position >= 0 and all(abs(position - existing) >= 80 for existing in positions):
                positions.append(position)
            if len(positions) == 3:
                break
        if not positions:
            return content[:TEXT_EVIDENCE_CHARS]
        positions.sort()
        separator = " … "
        width = (TEXT_EVIDENCE_CHARS - len(separator) * (len(positions) - 1)) // len(positions)
        excerpts = []
        for position in positions:
            start = max(0, position - width // 3)
            excerpts.append(content[start:start + width])
        return separator.join(excerpts)

    selected: list[EvidenceRecord] = []
    text_records: list[EvidenceRecord] = []
    for record in records:
        if record.source_type is SourceType.STRUCTURED:
            selected.append(record)
        else:
            text_records.append(record)
    if text_records:
        # 关注点命中的页优先保留；其余按页码抽样，保持输入规模可控。
        text_records.sort(key=lambda record: (
            0 if _TEXT_KEYWORD_PATTERN.search(record.text or "") else 1,
            _page_order(record),
            record.stable_id,
        ))
        if len(text_records) <= TEXT_EVIDENCE_LIMIT:
            selected.extend(text_records)
        else:
            relevant = [record for record in text_records
                        if any(term in (record.text or "") for term in search_terms)]
            # 多个关注点先各保留一个命中页，避免前一个高频词占满预算。
            picked = set()
            for term in dict.fromkeys(search_terms):
                match = next((record for record in relevant if term in (record.text or "")), None)
                if match is not None:
                    picked.add(match)
                if len(picked) == TEXT_EVIDENCE_LIMIT:
                    break
            for record in relevant:
                if len(picked) == TEXT_EVIDENCE_LIMIT:
                    break
                picked.add(record)
            remaining = [record for record in text_records if record not in picked]
            slots = TEXT_EVIDENCE_LIMIT - len(picked)
            if slots:
                step = len(remaining) / slots
                picked.update(remaining[int(index * step)] for index in range(slots))
            selected.extend(sorted(picked, key=lambda record: (_page_order(record), record.stable_id)))

    return [
        {
            "evidence_id": record.stable_id,
            "fact_name": record.fact_name,
            "fact_label": {"revenue": "营业收入", "total_revenue": "营业总收入"}.get(record.fact_name, ""),
            "value": None if record.value is None else str(record.value),
            "unit": record.unit,
            "currency": record.currency,
            "period": record.period,
            "period_basis": period_basis_for_record(record),
            "period_start": record.period_start,
            "entity_scope": record.entity_scope.value,
            "verification_state": record.verification_state.value,
            "source_type": record.source_type.value,
            "text": excerpt(record),
        }
        for record in selected
    ]


def _ask_json(ai_client, *, system: str, prompt: dict[str, Any], max_tokens: int) -> dict[str, Any]:
    # DeepSeek 的 JSON Output 校验要求实际 prompt 中出现 "json"；不能仅依赖
    # 某个调用方的 system prompt，以免主题规划等阶段遗漏后被 API 以 400 拒绝。
    request_prompt = {
        "output_format": "json_object",
        "output_instruction": "Return valid JSON only.",
        **prompt,
    }
    last_error: Exception | None = None
    for _attempt in range(2):
        text = ai_client.ask(
            json.dumps(request_prompt, ensure_ascii=False),
            system=system,
            temperature=0.1,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
            thinking={"type": "disabled"},
        )
        if not text.strip():
            last_error = ValueError("AI 返回了空内容")
            continue
        try:
            return _parse_json(text)
        except (json.JSONDecodeError, ValueError) as exc:
            last_error = exc

    raise ValueError(
        "AI 连续两次未返回有效 JSON，请稍后重试或更换模型"
    ) from last_error


def _visualization_pdf_evidence(
    records: Sequence[EvidenceRecord], period: str
) -> list[EvidenceRecord]:
    """只保留当前期、合并口径且可由 PDF 页码定位的原文证据。"""
    return [
        record for record in records
        if record.source_type is SourceType.PDF_TEXT
        and record.entity_scope is EntityScope.CONSOLIDATED
        and record.period == period
        and record.raw_field_name == CURRENT_PERIOD_CELL_FIELD
        and record.source_locator.bbox is not None
        and isinstance(record.source_locator.page, int)
        and not isinstance(record.source_locator.page, bool)
        and record.source_locator.page > 0
    ]


class AiStructureVisualizer:
    """从当前期合并 PDF 页证据提取受白名单约束的结构可视化数据。"""

    def __init__(self, ai_client):
        self.ai_client = ai_client

    def analyze(
        self,
        records: Sequence[EvidenceRecord],
        period: str,
        topic_ids: Mapping[str, str],
    ) -> VisualizationBundle:
        selected_topics = {
            card_id: topic_id.strip()
            for card_id, topic_id in topic_ids.items()
            if card_id in CARD_SPECS and isinstance(topic_id, str) and topic_id.strip()
        }
        if not selected_topics:
            return VisualizationBundle(version=1, cards=())

        pdf_records = _visualization_pdf_evidence(records, period)
        allowed_evidence = {record.stable_id: record for record in pdf_records}
        if not allowed_evidence:
            return VisualizationBundle(version=1, cards=())

        try:
            data = _ask_json(
                self.ai_client,
                system=STRUCTURE_VISUALIZATION_PROMPT,
                prompt={
                    "report_period": period,
                    "cards": [
                        {
                            "id": card_id,
                            "kind": CARD_SPECS[card_id]["kind"],
                            "topic_id": topic_id,
                            "allowed_metric_ids": sorted(
                                CARD_SPECS[card_id]["core"] | CARD_SPECS[card_id]["optional"]
                            ),
                        }
                        for card_id, topic_id in selected_topics.items()
                    ],
                    "evidence": [
                        {
                            "evidence_id": record.stable_id,
                            "page": record.source_locator.page,
                            "period": record.period,
                            "text": (record.text or "")[:TEXT_EVIDENCE_CHARS],
                        }
                        for record in pdf_records
                    ],
                },
                max_tokens=2400,
            )
        except Exception:
            # 结构图是正文分析的可选增强；任意 AI 服务/解析失败均安全降级。
            return VisualizationBundle(version=1, cards=())

        raw_cards = data.get("cards", ())
        if not isinstance(raw_cards, Sequence) or isinstance(raw_cards, (str, bytes)):
            return VisualizationBundle(version=1, cards=())
        cards = []
        for raw_card in raw_cards:
            if not isinstance(raw_card, Mapping):
                continue
            card_id = raw_card.get("id")
            if not isinstance(card_id, str) or card_id not in selected_topics:
                continue
            card = dict(raw_card)
            # topic_id 由主题规划决定，模型无权重新绑定卡片到其他主题。
            card["topic_id"] = selected_topics[card_id]
            cards.append(card)
        return validate_visualization_payload(
            {"cards": cards}, period=period, allowed_pdf_evidence=allowed_evidence
        )


class AiQuickAnalyzer:
    def __init__(self, ai_client, max_conclusions: int = 3):
        self.ai_client = ai_client
        self.max_conclusions = max_conclusions

    def analyze(
        self, records: Sequence[EvidenceRecord], interests: Sequence[str]
    ) -> QuickResult:
        calculations = derive_financial_ratios(records)
        data = _ask_json(
            self.ai_client,
            system=(
                "你是财报快速分析器。只基于给定证据输出 JSON；不得补全未披露数据。"
                "格式为 conclusions 数组，每项包含 conclusion_id、claim、key_data、"
                "significance、evidence_ids。使用程序计算值时必须引用该计算的全部 evidence_ids；"
                "净利润与归母净利润及其比率必须区分，明确各自口径，不得混用。"
                "营业收入与营业总收入为不同指标，不得混用。"
                "单季度与报告期数据不得混同，引用单季度数值时必须写明季度；"
                "period_basis 为 unknown 时不得推断累计或单季口径。"
                "优先用户关注方向，最多输出指定数量。"
            ),
            prompt={
                "interests": list(interests),
                "max_conclusions": self.max_conclusions,
                "evidence": _evidence_payload(records, interests),
                "calculations": calculations,
            },
            max_tokens=1800,
        )
        evidence = {record.stable_id: record for record in records}
        conclusions: list[QuickConclusion] = []
        for raw in data.get("conclusions", ()):
            if not isinstance(raw, Mapping):
                continue
            ids = tuple(dict.fromkeys(
                str(item) for item in raw.get("evidence_ids", ()) if str(item) in evidence
            ))
            cited = [evidence[item] for item in ids]
            if not cited or any(
                item.verification_state in {
                    VerificationState.CONFLICT,
                    VerificationState.UNKNOWN_SCOPE,
                }
                for item in cited
            ):
                continue
            # 快速结论没有跨主体/报告比较契约，不能把不同口径拼成同一判断。
            if (any(item.entity_scope is EntityScope.UNKNOWN for item in cited)
                    or len({item.entity_scope for item in cited}) != 1
                    or len({item.report_id for item in cited}) != 1
                    or has_incompatible_period_bases(cited)):
                continue
            conclusion_id = str(raw.get("conclusion_id", "")).strip()
            claim = str(raw.get("claim", "")).strip()
            if not conclusion_id or not claim:
                continue
            statement = " ".join((claim, str(raw.get("key_data", "")), str(raw.get("significance", ""))))
            missing_inputs = _safely_retained_missing_inputs(statement, ids, calculations, evidence)
            if (single_quarter_statement_unmarked(statement, cited)
                    or _revenue_label_mismatch(statement, cited)
                    or _revenue_amount_mismatch(statement, cited)
                    or _ratio_calculation_year_mismatch(statement, ids, calculations)
                    or (_unsupported_single_ratio(statement, ids, calculations, evidence) and not missing_inputs)):
                continue
            state = (
                VerificationState.VERIFIED
                if all(item.verification_state is VerificationState.VERIFIED for item in cited)
                else VerificationState.SINGLE_SOURCE
            )
            conclusions.append(QuickConclusion(
                conclusion_id=conclusion_id,
                claim=claim,
                key_data=str(raw.get("key_data", "")).strip(),
                significance=str(raw.get("significance", "")).strip(),
                evidence_ids=ids,
                verification_state=state,
                claim_verification_reason="insufficient_inputs" if missing_inputs else "",
            ))
            if len(conclusions) == self.max_conclusions:
                break
        return QuickResult(conclusions=conclusions)

    def correct(self, quick: QuickResult, records: Sequence[EvidenceRecord]):
        return ()


class AiTopicGenerator:
    def __init__(self, ai_client):
        self.ai_client = ai_client

    def __call__(
        self,
        evidence: Mapping[str, EvidenceRecord],
        interests: Sequence[str],
    ) -> list[dict[str, Any]]:
        data = _ask_json(
            self.ai_client,
            system=(
                "你是财报主题规划器。不要使用固定主题模板；根据本次证据动态提出候选。"
                "营业收入与营业总收入为不同指标，不得混用。"
                "输出 candidates 数组，每项包含 candidate_id、title、summary、interest_tags、"
                "evidence_ids、tab_label(最多 6 个汉字，不含编号与标点)、"
                "materiality_score(0-20)、clarity_score(0-15)。"
            ),
            prompt={
                "interests": list(interests),
                "max_candidates": MAX_PLANNER_CANDIDATES,
                "evidence": _evidence_payload(list(evidence.values()), interests),
            },
            max_tokens=3000,
        )
        known = set(evidence)
        candidates: list[dict[str, Any]] = []
        for raw in data.get("candidates", ()):
            if not isinstance(raw, Mapping):
                continue
            item = dict(raw)
            item["evidence_ids"] = [
                str(value) for value in raw.get("evidence_ids", ()) if str(value) in known
            ]
            if item["evidence_ids"]:
                candidates.append(item)
        return candidates


def _section_state(records: Sequence[EvidenceRecord]) -> VerificationState:
    states = {record.verification_state for record in records}
    for state in (
        VerificationState.CONFLICT,
        VerificationState.UNKNOWN_SCOPE,
        VerificationState.SINGLE_SOURCE,
        VerificationState.VERIFIED,
    ):
        if state in states:
            return state
    return VerificationState.SINGLE_SOURCE


class AiInsightAnalyzer:
    def __init__(self, ai_client, scorer: InsightScorer):
        self.ai_client = ai_client
        self.scorer = scorer

    def analyze(
        self,
        candidate: InsightCandidate,
        records: Sequence[EvidenceRecord],
        interests: Sequence[str],
    ) -> InsightSection:
        evidence = {record.stable_id: record for record in records}
        cited_records = [evidence[item] for item in candidate.evidence_ids if item in evidence]
        calculations = derive_financial_ratios(cited_records)
        data = _ask_json(
            self.ai_client,
            system=(
                "你是财报深度分析器。只分析给定动态主题并引用证据 ID。"
                "使用程序计算值时必须引用该计算的全部 evidence_ids。"
                "净利润与归母净利润及其比率必须区分，明确各自口径，不得混用。"
                "营业收入与营业总收入为不同指标，不得混用。"
                "单季度与报告期数据不得混同，引用单季度数值时必须写明季度；"
                "period_basis 为 unknown 时不得推断累计或单季口径。"
                "输出 findings 数组，每项包含 claim、significance、evidence_ids、"
                "highlight_spans(最多2项)、risk_state；未披露内容不要输出。"
            ),
            prompt={
                "topic": {
                    "id": candidate.candidate_id,
                    "title": candidate.title,
                    "summary": candidate.summary,
                },
                "interests": list(interests),
                "evidence": _evidence_payload(cited_records, (candidate.title, *interests)),
                "calculations": calculations,
            },
            max_tokens=2600,
        )
        findings: list[InsightFinding] = []
        for raw in data.get("findings", ()):
            if not isinstance(raw, Mapping):
                continue
            ids = tuple(dict.fromkeys(
                str(item) for item in raw.get("evidence_ids", ())
                if str(item) in evidence and str(item) in candidate.evidence_ids
            ))
            claim = str(raw.get("claim", "")).strip()
            significance = str(raw.get("significance", "")).strip()
            if not ids or not claim or not significance:
                continue
            statement = f"{claim} {significance}"
            missing_inputs = _safely_retained_missing_inputs(statement, ids, calculations, evidence)
            if (single_quarter_statement_unmarked(statement, [evidence[item] for item in ids])
                    or _revenue_label_mismatch(statement, [evidence[item] for item in ids])
                    or _revenue_amount_mismatch(statement, [evidence[item] for item in ids])
                    or _ratio_calculation_year_mismatch(statement, ids, calculations)
                    or (_unsupported_single_ratio(statement, ids, calculations, evidence) and not missing_inputs)):
                continue
            verified_risk = (
                raw.get("risk_state") == "verified_risk"
                and not missing_inputs
                and all(evidence[item].verification_state is VerificationState.VERIFIED for item in ids)
            )
            findings.append(InsightFinding(
                claim=claim,
                significance=significance,
                evidence_ids=ids,
                highlight_spans=tuple(
                    str(item).strip() for item in raw.get("highlight_spans", ())
                    if str(item).strip()
                )[:2],
                risk_state="unverified" if missing_inputs else ("verified_risk" if verified_risk else "neutral"),
                claim_verification_reason="insufficient_inputs" if missing_inputs else "",
            ))
        return InsightSection(
            section_id=candidate.candidate_id,
            title="主题分析" if (re.search(r"\d|全年|年度|年报", candidate.title)
                                 and single_quarter_statement_unmarked(candidate.title, cited_records)) else candidate.title,
            summary="" if (re.search(r"\d|全年|年度|年报", candidate.summary)
                            and single_quarter_statement_unmarked(candidate.summary, cited_records)) else candidate.summary,
            findings=tuple(findings),
            score=self.scorer.score(candidate, evidence, interests),
            verification_state=_section_state(cited_records),
            tab_label=candidate.tab_label,
        )


def build_progressive_pipeline(
    ai_client,
    output_dir: str,
    config: AnalysisConfig | None = None,
) -> ProgressiveAnalysisPipeline:
    resolved_config = config or AnalysisConfig.load()
    scorer = InsightScorer()
    return ProgressiveAnalysisPipeline(
        structured_gateway=build_structured_gateway(resolved_config),
        document_extractor=DocumentExtractor(min_chars=resolved_config.ocr_min_chars),
        ocr_engine=PaddleStructureEngine(),
        resolver=EvidenceResolver(resolved_config.numeric_relative_tolerance),
        insight_planner=InsightPlanner(AiTopicGenerator(ai_client)),
        insight_scorer=scorer,
        quick_analyzer=AiQuickAnalyzer(
            ai_client, max_conclusions=resolved_config.max_quick_conclusions
        ),
        insight_analyzer=AiInsightAnalyzer(ai_client, scorer),
        structure_visualizer=AiStructureVisualizer(ai_client),
        output_dir=output_dir,
        config=resolved_config,
    )
