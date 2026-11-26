"""Deterministic, fail-closed verification of answer claims."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
import os
import re
from typing import Sequence

from webapp.chat_models import EvidenceArtifact, Fact, FactConflict, Scope, VerificationIssue, VerificationReport

_NUMBER_RE = re.compile(
    r"(?<![\d.])(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(元/股|亿元|万元|百分点|百分比|指数点|%|％|倍|股|只|点|家|元)"
)
_MONEY_SCALES = {"元": 1e-8, "万元": 1e-4, "亿元": 1.0}

# 普通数值观察模式放行候选；只有显式/其他硬阻断时使用简短提示。
BLOCKED_ANSWER_NOTICE = "回答未通过核验，请查看来源和范围。"
UNSUPPORTED_NUMERIC_NOTICE = "（数值未通过核验）"


def should_enforce_answer_verification(
    report: VerificationReport, *, has_authorized_evidence: bool,
    force_enforcement: bool = False,
) -> bool:
    """Keep scope/source failures blocking; numeric-claim blocking is opt-in.

    The full report remains available for diagnostics. In default observation
    mode, unsupported numeric claims alone do not suppress the candidate, even
    without authorized evidence. Scope, artifact-integrity, same-period factual
    contradictions, and unclassified failures remain fail-closed. Strict numeric-
    only mode is an explicit environment opt-in; legacy force flags cannot turn
    missing evidence into proof of falsity.
    """
    if report.status != "blocked":
        return False
    enforcement = os.getenv("CHAT_ANSWER_VERIFICATION_ENFORCEMENT", "0").strip().lower()
    if enforcement in {"1", "true", "yes", "on"}:
        return True
    if enforcement not in {"0", "false", "no", "off", ""}:
        return True
    blocking_issues = [issue for issue in report.issues if issue.severity in {"blocked", "error"}]
    if not blocking_issues:
        return True
    # ``force_enforcement`` is retained for call-site compatibility, but missing
    # numeric evidence is not proof that a claim is false. It must not suppress an
    # otherwise useful candidate; explicit hard failures below remain blocking.
    _ = force_enforcement
    return any(issue.code != "unsupported_numeric_claim" for issue in blocking_issues)


def has_authorized_retrieval_evidence(
    report_ids: Sequence[str], scope: Scope, *, retrieval_degraded: bool = False,
) -> bool:
    """Whether successful RAG hits identify only reports allowed by frozen Scope."""
    if retrieval_degraded or not report_ids or not scope.source_policy.local_pdf:
        return False
    if any(not isinstance(report_id, str) or not report_id.strip() for report_id in report_ids):
        return False
    # Whole-corpus scope has no explicit report allow-list to validate IDs against;
    # a report ID alone must not turn an arbitrary/unavailable record into evidence.
    if scope.mode == "whole_corpus":
        return False
    allowed_report_ids = set(scope.report_ids)
    return bool(allowed_report_ids) and set(report_ids).issubset(allowed_report_ids)


# 论断边界：以句末标点或换行切分。
_SENTENCE_END_RE = re.compile(r"[。！？!?；;\n]")
# 分句边界：指标词只在数值所在分句内判定；千分位逗号不能切分金额（否则指标词
# 会与数值分家）。
_CLAUSE_SEP_RE = re.compile(r"(?<!\d)[，,、：:]|(?<=\d)[，,、：:](?!\d)")

# Controlled aliases make numeric support metric-specific without requiring the
# model to use an internal metric key in Chinese prose.
_METRIC_ALIASES = {
    "revenue": ("revenue", "营业收入", "营收"),
    "total_revenue": ("total_revenue", "营业总收入", "总营收"),
    "net_profit": ("net_profit", "净利润"),
    "parent_net_profit": ("parent_net_profit", "归母净利润", "归属于母公司股东的净利润", "归属于母公司股东净利润", "归属于上市公司股东的净利润"),
    "operating_cash_flow": ("operating_cash_flow", "经营活动产生的现金流量净额", "经营活动现金流", "经营现金流"),
    "price": ("price", "价格", "股价", "现价"),
    "previous_close": ("previous_close", "昨收", "前收"),
    "price_change": ("price_change", "涨跌额", "涨跌金额"),
    "price_change_pct": ("price_change_pct", "涨跌幅"),
    "revenue_growth": ("revenue_growth", "revenue_yoy_growth", "营业收入", "营收"),
    "total_revenue_growth": ("total_revenue_growth", "营业总收入", "总营收"),
    "net_profit_growth": ("net_profit_growth", "净利润"),
    "parent_net_profit_growth": ("parent_net_profit_growth", "归母净利润", "归属于母公司股东的净利润", "归属于母公司股东净利润", "归属于上市公司股东的净利润"),
    "gross_margin": ("gross_margin", "毛利率"),
    "roe": ("roe", "净资产收益率", "ROE"),
    "index_close": ("index_close", "指数", "上证指数", "深证成指", "创业板指"),
    "index_close_delta": ("index_close_delta", "指数", "指数点"),
    "index_close_pct_change": ("index_close_pct_change", "指数涨跌幅", "涨跌幅"),
    "limit_up_count": ("limit_up_count", "涨停", "涨停家数"),
    "market_advancing_count": ("market_advancing_count", "上涨家数"),
    "market_declining_count": ("market_declining_count", "下跌家数"),
    "market_unchanged_count": ("market_unchanged_count", "平盘家数"),
    "market_limit_up_count": ("market_limit_up_count", "涨停家数", "涨停"),
    "market_limit_down_count": ("market_limit_down_count", "跌停家数", "跌停"),
    "market_total_turnover": ("market_total_turnover", "全 A 成交额", "成交额"),
    "market_total_volume": ("market_total_volume", "全 A 成交量", "成交量"),
    "market_volume_ratio": ("market_volume_ratio", "全 A 加权量比", "量比"),
    "market_security_sample_count": ("market_security_sample_count", "全 A 快照证券数", "快照证券数", "证券样本"),
    "market_classified_security_count": ("market_classified_security_count", "已分类证券数", "可分类证券数", "已分类"),
    "market_volume_sample_count": ("market_volume_sample_count", "成交量样本数", "成交量样本"),
    "market_turnover_sample_count": ("market_turnover_sample_count", "成交额样本数", "成交额样本"),
    "market_volume_ratio_sample_count": ("market_volume_ratio_sample_count", "量比有效样本数", "量比样本数"),
    "market_volume_ratio_active_count": ("market_volume_ratio_active_count", "有成交股票数", "有效成交股票"),
    "market_volume_ratio_coverage": ("market_volume_ratio_coverage", "量比样本覆盖率", "量比样本覆盖"),
}


def _metric_terms(metric: str) -> tuple[str, ...]:
    normalized = metric.strip().casefold()
    for aliases in _METRIC_ALIASES.values():
        if normalized in {alias.casefold() for alias in aliases}:
            return aliases
    return (metric,)


def _mentions_metric(metric: str, claim_text: str) -> bool:
    text = (claim_text or "").casefold()
    if metric.startswith("operating_cash_flow") and re.search(r"现金流[入出]|现金流量流[入出]", text):
        return False
    if metric in {"net_profit", "parent_net_profit", "net_profit_growth", "parent_net_profit_growth"} and re.search(r"扣非|扣除非经常性损益", text):
        return False
    total_revenue = any(term in text for term in ("营业总收入", "总营收", "total_revenue"))
    if (metric in {"revenue", "revenue_growth", "total_revenue", "total_revenue_growth"}
            and total_revenue and re.search(r"营业收入|(?<!总)营收", text)):
        return False
    if metric in {"revenue", "revenue_growth"} and total_revenue:
        return False
    parent_attributable = bool(re.search(r"归母|归属于(?:(?:上市公司)?母公司|上市公司股东)|parent_net_profit", text))
    parent_profit_pattern = r"归母净利润|归属于(?:(?:上市公司)?母公司(?:所有者|股东)?|上市公司股东)(?:的)?净利润|parent_net_profit(?:_growth)?"
    if (metric in {"net_profit", "net_profit_growth", "parent_net_profit", "parent_net_profit_growth"}
            and parent_attributable and "净利润" in re.sub(parent_profit_pattern, "", text)):
        return False
    if metric in {"net_profit", "net_profit_growth"} and parent_attributable:
        return False
    return any(term.casefold() in text for term in _metric_terms(metric) if term)


def _spans(text: str, separators: "re.Pattern[str]") -> tuple[tuple[int, int], ...]:
    """按分隔符切分文本，返回 (start, end) 区间并保留标点原文。"""
    spans: list[tuple[int, int]] = []
    start = 0
    for match in separators.finditer(text or ""):
        spans.append((start, match.end()))
        start = match.end()
    if start < len(text or ""):
        spans.append((start, len(text)))
    return tuple(spans)


def _iter_claims(text: str):
    """产生 (数值区间, 该数值所在分句文本)。

    指标词只在数值所在的分句内判定：同值同单位、同一篇回答里出现多个指标时，
    另一处指标词不得让该数值被误判为受支持。
    """
    for sentence_start, sentence_end in _spans(text, _SENTENCE_END_RE):
        sentence = text[sentence_start:sentence_end]
        for clause_start, clause_end in _spans(sentence, _CLAUSE_SEP_RE):
            clause = sentence[clause_start:clause_end]
            for match in _NUMBER_RE.finditer(clause):
                span = (sentence_start + clause_start + match.start(),
                        sentence_start + clause_start + match.end())
                claim_span = (clause_start + match.start(), clause_start + match.end())
                yield span, match.group(1), match.group(2), clause, sentence, claim_span


def _claim_spans(text: str) -> tuple[tuple[int, int], ...]:
    """回答中全部数值论断区间。"""
    return tuple(span for span, _number, _unit, _clause, _sentence, _claim_span in _iter_claims(text))


def _scoped_facts(facts: Sequence[Fact], scope: Scope) -> tuple[Fact, ...]:
    """只允许本范围内且派生链完整的事实支持论断。"""
    from webapp.chat_facts import (
        derive_growth, derive_index_change_pct, derive_index_delta, derive_percentage_point_delta,
    )

    by_id = {fact.id: fact for fact in facts if fact.id}
    valid = []
    for fact in facts:
        if fact.derived_from_ids:
            parents = [by_id.get(identifier) for identifier in fact.derived_from_ids]
            if any(parent is None for parent in parents):
                continue
            resolved = [parent for parent in parents if parent is not None]
            evidence = {identifier for parent in resolved for identifier in parent.evidence_ids}
            parent_metrics = {parent.metric for parent in resolved}
            metric_is_index_derived = (
                fact.metric == "index_close_delta" and "[index-point delta]" in fact.formula
                or fact.metric == "index_close_pct_change" and "[index-percent-change]" in fact.formula
            ) and parent_metrics == {"index_close"}
            if (fact.source_category == "unknown" or len(parent_metrics) != 1
                    or (fact.metric not in parent_metrics and not metric_is_index_derived)
                    or any(parent.source_category != fact.source_category
                           or parent.company_code != fact.company_code for parent in resolved)
                    or evidence != set(fact.evidence_ids)):
                continue
            current, baseline = resolved[0], resolved[1]
            if fact.unit == "百分点":
                expected = derive_percentage_point_delta(current, baseline)
            elif fact.metric == "index_close_delta":
                expected = derive_index_delta(current, baseline)
            elif fact.metric == "index_close_pct_change":
                expected = derive_index_change_pct(current, baseline)
            elif fact.unit == "百分比":
                relation = "yoy" if fact.formula.endswith("[yoy]") else "qoq" if fact.formula.endswith("[qoq]") else ""
                expected = derive_growth(current, baseline, relation=relation)
            else:
                expected = None
            if expected is None or fact != expected:
                continue
        valid.append(fact)
    if scope.mode == "whole_corpus":
        return tuple(valid)
    scoped_codes = {company.code for company in scope.companies}
    return tuple(fact for fact in valid if fact.company_code in scoped_codes)


def _claim_contradicts_fact(
    number: str, unit: str, clause: str, facts: Sequence[Fact], *,
    scope: Scope, requested_period: str | None = None, window: object | None = None,
    answer_intent: str | None = None,
) -> bool:
    """Detect a claim that disagrees with an available same-metric fact.

    Mere absence of support is observation-only. A same-scope, same-period fact
    with the same metric and unit but a different value is an affirmative
    contradiction and remains a hard block.
    """
    value = float(number.replace(",", "")) * _MONEY_SCALES.get(unit, 1.0)
    normalized_unit = "亿元" if unit in _MONEY_SCALES else (
        "百分比" if unit in {"%", "％"} else "点" if unit == "指数点" else unit
    )
    candidates = [fact for fact in _scoped_facts(facts, scope)
                  if fact.unit == normalized_unit and _mentions_metric(fact.metric, clause)
                  and fact.verification in {"verified", "reference"}]
    if answer_intent in {"market_quote", "market_trend", "market_recap"}:
        candidates = [fact for fact in candidates if fact.source_category in {"market", "mcp"}]
    elif answer_intent in {"financial_trend", "financial_report", "report_fact"}:
        candidates = [fact for fact in candidates if fact.source_category == "local_pdf"]
    date_match = re.search(r"(?<!\d)(20\d{2}-\d{2}-\d{2})(?!\d)", clause)
    period = requested_period if requested_period and re.fullmatch(r"\d{4}-\d{2}-\d{2}", requested_period) else None
    period = date_match.group(1) if date_match else period
    period_constrained = False
    if period:
        candidates = [fact for fact in candidates if fact.period == period]
        period_constrained = True
    elif window is not None:
        start, end = getattr(window, "start_date", None), getattr(window, "end_date", None)
        if start is not None and end is not None:
            candidates = [fact for fact in candidates if _date_in_window(fact.period, start, end)]
            period_constrained = True
    elif requested_period:
        date_range = re.fullmatch(r"(\d{4}-\d{2}-\d{2})至(\d{4}-\d{2}-\d{2})", requested_period)
        if date_range:
            start, end = date.fromisoformat(date_range.group(1)), date.fromisoformat(date_range.group(2))
            candidates = [fact for fact in candidates if _date_in_window(fact.period, start, end)]
            period_constrained = True
    if not period_constrained:
        return False
    # A generic claim such as "指数收盘点位" is ambiguous when the context
    # contains several different indices; only call it a contradiction when the
    # supporting candidate set refers to one entity.
    if len({fact.company_code for fact in candidates}) != 1:
        return False
    return all(abs(fact.value - value) > 1e-6 for fact in candidates)


def _claim_matches(
    number: str, unit: str, clause: str, facts: Sequence[Fact], *,
    requested_period: str | None = None, window: object | None = None,
    answer_intent: str | None = None,
) -> list[Fact]:
    value = float(number.replace(",", "")) * _MONEY_SCALES.get(unit, 1.0)
    normalized_unit = "亿元" if unit in _MONEY_SCALES else ("百分比" if unit in {"%", "％"} else "点" if unit == "指数点" else unit)
    period_match = re.search(r"(20\d{2})年", clause)
    target_year = period_match.group(1) if period_match else None
    date_match = re.search(r"(?<!\d)(20\d{2}-\d{2}-\d{2})(?!\d)", clause)
    matches = [
        fact for fact in facts
        if fact.unit == normalized_unit and abs(fact.value - value) <= 1e-6
        and _mentions_metric(fact.metric, clause)
    ]
    if answer_intent in {"financial_trend", "financial_report", "report_fact"}:
        matches = [fact for fact in matches if fact.source_category == "local_pdf"]
    elif answer_intent == "market_trend":
        matches = [fact for fact in matches if fact.source_category == "market"]
    elif answer_intent == "market_recap":
        matches = [fact for fact in matches if fact.source_category in {"market", "mcp"}]
        index_symbols = {
            "上证指数": "sh000001", "深证成指": "sz399001",
            "创业板指": "sz399006", "科创50指数": "sh000688",
        }
        named_index = next((symbol for name, symbol in index_symbols.items() if name in clause), None)
        if named_index is not None:
            matches = [fact for fact in matches if fact.company_code == named_index]
    elif answer_intent == "market_quote":
        matches = [fact for fact in matches if fact.source_category in {"market", "mcp"}]
    elif answer_intent == "general_web":
        matches = [fact for fact in matches if fact.source_category == "web"]
    if requested_period:
        date_range = re.fullmatch(r"(\d{4}-\d{2}-\d{2})至(\d{4}-\d{2}-\d{2})", requested_period)
        range_match = re.search(r"(20\d{2})\s*年?\s*(?:至|到|~|～|—|-)\s*(20\d{2})\s*年", requested_period)
        quarter_match = re.search(r"(20\d{2})\s*年?\s*(?:第\s*)?([1-4一二三四])\s*季度", requested_period)
        year = re.search(r"20\d{2}", requested_period)
        if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", requested_period):
            matches = [fact for fact in matches if fact.period == requested_period]
        elif date_range:
            start, end = date.fromisoformat(date_range.group(1)), date.fromisoformat(date_range.group(2))
            matches = [fact for fact in matches if _date_in_window(fact.period, start, end)]
        elif range_match:
            first, last = int(range_match.group(1)), int(range_match.group(2))
            matches = [fact for fact in matches if fact.period[:4].isdigit() and first <= int(fact.period[:4]) <= last]
        elif quarter_match:
            quarter = {"一": 1, "二": 2, "三": 3, "四": 4}.get(quarter_match.group(2), int(quarter_match.group(2)) if quarter_match.group(2).isdigit() else 0)
            matches = [fact for fact in matches if fact.period.startswith(quarter_match.group(1))
                       and fact.period_kind in {"single_quarter", "quarterly"}
                       and fact.period[5:7].isdigit() and (int(fact.period[5:7]) - 1) // 3 + 1 == quarter]
        elif year:
            matches = [fact for fact in matches if fact.period.startswith(year.group(0))]
        else:
            matches = []
    if date_match:
        matches = [fact for fact in matches if fact.period == date_match.group(1)]
    elif target_year:
        matches = [fact for fact in matches if fact.period.startswith(target_year)]
    parent_attributable = bool(re.search(r"归母|归属于(?:(?:上市公司)?母公司|上市公司股东)|parent_net_profit", clause, re.IGNORECASE))
    if "母公司" in clause and not parent_attributable:
        matches = [fact for fact in matches if fact.entity_scope == "parent"]
    elif "合并" in clause:
        matches = [fact for fact in matches if fact.entity_scope == "consolidated"]
    elif len({fact.entity_scope for fact in matches}) > 1:
        matches = []
    if (window is not None and answer_intent in {"market_trend", "market_recap"}
            and any(fact.source_category == "market" for fact in matches)):
        from webapp.execution_executor import market_kline_grain
        expected_kind = {"day": "daily", "week": "weekly", "month": "monthly"}.get(
            market_kline_grain(window)
        )
        if expected_kind is not None:
            matches = [fact for fact in matches
                       if fact.source_category != "market" or fact.period_kind == expected_kind]
    if window is not None:
        start = getattr(window, "start_date", None)
        end = getattr(window, "end_date", None)
        if start is not None and end is not None:
            in_window = [fact for fact in matches if _date_in_window(fact.period, start, end)]
            if (answer_intent == "market_recap" and start == end):
                fact_by_id = {fact.id: fact for fact in facts if fact.id}
                lineage_baseline_ids = {
                    parent.id
                    for derived in facts
                    if (derived.metric in {"index_close_delta", "index_close_pct_change"}
                        and derived.period == end.isoformat() and derived.period_kind == "daily")
                    for parent_id in derived.derived_from_ids
                    if (parent := fact_by_id.get(parent_id)) is not None
                    and parent.metric == "index_close" and parent.period < end.isoformat()
                    and parent.company_code == derived.company_code
                }
                in_window.extend(
                    fact for fact in matches
                    if fact.metric == "index_close" and fact.id in lineage_baseline_ids
                )
            matches = list({fact.id: fact for fact in in_window}.values())
        elif (start is None and end is not None
              and getattr(window, "kind", None) == "rolling_trading_days"):
            count = getattr(window, "trading_days", None) or 0
            def series_key(fact):
                return (fact.metric, fact.company_code, fact.entity_scope, fact.unit, fact.source_category)
            valid_periods: dict[tuple[str, str, str, str, str], set[str]] = defaultdict(set)
            for fact in facts:
                if (fact.period_kind == "daily" and _date_in_window(fact.period, date.min, end)):
                    valid_periods[series_key(fact)].add(fact.period)
            selected = {
                key: set(sorted(periods)[-count:]) if count > 0 else set()
                for key, periods in valid_periods.items()
            }
            matches = [fact for fact in matches if fact.period in selected.get(series_key(fact), set())]
        else:
            matches = []
    if len({fact.period for fact in matches}) > 1:
        return []
    return matches


def _date_in_window(period: str, start: object, end: object) -> bool:
    from datetime import date
    try:
        value = date.fromisoformat(period)
        return start <= value <= end
    except (TypeError, ValueError):
        return False


def _is_explicit_hypothetical(
    clause: str, sentence: str, claim_span: tuple[int, int],
) -> bool:
    """Accept an idiomatic unit basis or a cue preceding this claim, never a postposed cue."""
    if re.search(r"每赚\s*1\s*元", clause or ""):
        return True
    text = sentence or ""
    claim_start, claim_end = claim_span
    boundary = re.compile(r"而|但|不过|然而|实际上|现实中|当前|公司|营收|营业收入|净利润|现金流|增长|下降|披露")
    for marker in ("假设", "假定", "例如", "比如"):
        search_from = 0
        while (marker_start := text.find(marker, search_from)) >= 0:
            marker_end = marker_start + len(marker)
            if marker_start < claim_end and marker_end > claim_start:
                return True
            if marker_start >= claim_end:
                search_from = marker_end
                continue
            intervening = text[marker_end:claim_start]
            if not boundary.search(intervening):
                return True
            search_from = marker_end
    return False


def _unsupported_claims(
    text: str, facts: Sequence[Fact], scope: Scope, *,
    requested_period: str | None = None, window: object | None = None,
    answer_intent: str | None = None,
) -> tuple[tuple[int, int], ...]:
    """返回文本中没有任何本范围事实支持的数值论断区间。"""
    scoped = _scoped_facts(facts, scope)
    return tuple(
        span for span, number, unit, clause, sentence, claim_span in _iter_claims(text)
        if not _claim_matches(number, unit, clause, scoped, requested_period=requested_period,
                              window=window, answer_intent=answer_intent)
        and not (answer_intent in {"general_knowledge", "financial_knowledge"}
                 and _is_explicit_hypothetical(clause, sentence, claim_span))
    )


class ClaimVerifier:
    def verify(self, answer: str, scope: Scope, facts: Sequence[Fact], artifacts: Sequence[EvidenceArtifact], conflicts: Sequence[FactConflict], *, requested_period: str | None = None, window: object | None = None, answer_intent: str | None = None) -> VerificationReport:
        issues: list[VerificationIssue] = []
        supported: list[str] = []
        scoped_codes = {company.code for company in scope.companies}
        for fact in facts:
            if scope.mode != "whole_corpus" and fact.company_code not in scoped_codes:
                issues.append(VerificationIssue("scope_violation", "blocked", "事实超出本次问答范围。", fact.evidence_ids))
        for artifact in artifacts:
            if artifact.source == "pdf":
                invalid_url = artifact.pdf_url and not artifact.pdf_url.startswith("/api/history-pdf/")
                if artifact.page is None or artifact.page <= 0 or invalid_url or artifact.availability != "available":
                    issues.append(VerificationIssue("invalid_pdf_evidence", "blocked", "PDF 页码或链接不可核验。", artifact_ids=(artifact.report_id,)))
        scoped = _scoped_facts(facts, scope)
        for _span, number, unit, clause, sentence, claim_span in _iter_claims(answer or ""):
            matches = _claim_matches(number, unit, clause, scoped, requested_period=requested_period,
                                      window=window, answer_intent=answer_intent)
            if not matches:
                if answer_intent in {"general_knowledge", "financial_knowledge"} and _is_explicit_hypothetical(clause, sentence, claim_span):
                    continue
                if _claim_contradicts_fact(
                    number, unit, clause, facts, scope=scope, requested_period=requested_period,
                    window=window, answer_intent=answer_intent,
                ):
                    issues.append(VerificationIssue(
                        "contradicted_numeric_claim", "blocked", "数值与同范围、同期间的已取得事实冲突。",
                    ))
                else:
                    issues.append(VerificationIssue("unsupported_numeric_claim", "blocked", "回答中的数值没有可核验证据。"))
                continue
            for fact in matches:
                supported.extend(fact.evidence_ids)
                if fact.verification == "reference" and "外部参考" not in answer:
                    issues.append(VerificationIssue("external_reference_ambiguity", "partial", "外部数据必须标示为外部参考。", fact.evidence_ids))
                if fact.verification == "reference" and "已确认" in answer:
                    issues.append(VerificationIssue("reference_marked_verified", "partial", "外部参考不能表述为已确认事实。", fact.evidence_ids))
        for conflict in conflicts:
            if _mentions_metric(conflict.metric, answer) and "存在口径/时间差异" not in answer:
                ids = tuple(evidence_id for fact in conflict.facts for evidence_id in fact.evidence_ids)
                issues.append(VerificationIssue("undisclosed_conflict", "partial", "相关事实存在口径/时间差异，回答必须披露。", ids))
        if any(issue.severity == "blocked" for issue in issues):
            status = "blocked"
        elif issues:
            status = "partial"
        else:
            status = "passed"
        return VerificationReport(status=status, issues=tuple(issues), supported_fact_ids=tuple(dict.fromkeys(supported)))

    def degrade_blocked(self, answer: str, scope: Scope, facts: Sequence[Fact], *, requested_period: str | None = None, window: object | None = None, answer_intent: str | None = None) -> str:
        """blocked 回答的确定性降级：只替换不受支持的数值论断。

        受支持的论断、公司身份和上下文原样保留；所有数值论断均不受支持时只返回
        简短硬阻断提示，不输出旧版通用兜底句。
        """
        text = answer or ""
        unsupported = _unsupported_claims(text, facts, scope, requested_period=requested_period,
                                           window=window, answer_intent=answer_intent)
        if not unsupported:
            return text
        if len(unsupported) == len(_claim_spans(text)):
            return BLOCKED_ANSWER_NOTICE
        parts: list[str] = []
        cursor = 0
        for start, end in unsupported:
            parts.append(text[cursor:start])
            parts.append(UNSUPPORTED_NUMERIC_NOTICE)
            cursor = end
        parts.append(text[cursor:])
        return "".join(parts)
