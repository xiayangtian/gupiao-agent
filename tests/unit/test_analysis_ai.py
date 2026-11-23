import json
from dataclasses import replace
from decimal import Decimal

import pytest

from financial_report_fetcher.analysis_ai import (
    TEXT_EVIDENCE_LIMIT,
    AiInsightAnalyzer,
    AiQuickAnalyzer,
    AiStructureVisualizer,
    AiTopicGenerator,
    _evidence_payload,
    _parse_json,
)
from financial_report_fetcher.evidence.models import (
    EntityScope,
    EvidenceRecord,
    SourceLocator,
    SourceType,
    VerificationState,
)
from financial_report_fetcher.insights import InsightCandidate, InsightScorer


class FakeAi:
    def __init__(self, payload):
        self.payload = payload
        self.last_kwargs = None

    def ask(self, *args, **kwargs):
        self.last_prompt = args[0]
        self.last_kwargs = kwargs
        return json.dumps(self.payload, ensure_ascii=False)


class SequenceAi:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = 0

    def ask(self, *args, **kwargs):
        self.calls += 1
        return next(self.responses)


def _record(
    record_id,
    state=VerificationState.VERIFIED,
    *,
    source_type=SourceType.STRUCTURED,
    page=None,
    text=None,
    period="2025-12-31",
    entity_scope=EntityScope.CONSOLIDATED,
    current_period_cell=None,
):
    is_current_cell = source_type is SourceType.PDF_TEXT if current_period_cell is None else current_period_cell
    return EvidenceRecord(
        report_id="600900:2025-12-31:annual",
        entity_scope=entity_scope,
        fact_name="revenue",
        value=Decimal("100"),
        unit="元",
        currency="CNY",
        period=period,
        source_type=source_type,
        source_locator=SourceLocator(
            provider="fake", page=page,
            bbox=(1, 1, 2, 2) if is_current_cell and page is not None else None,
            record_id=record_id,
        ),
        extraction_confidence=0.9,
        verification_state=state,
        content_hash=record_id,
        parser_version="1",
        text=text,
        raw_field_name="current_period_pdf_cell" if is_current_cell else None,
    )


def _comparable_record(*args, **kwargs):
    return replace(_record(*args, **kwargs), period_basis="cumulative", period_start="2025-01-01", adjustment_state="adjusted")


def test_evidence_payload_keeps_structured_and_samples_oversized_text_records():
    """证据载荷：结构化全保留；文本记录超限时抽样子集并截断，避免输出被截断。"""
    structured = [_record(f"s{i}") for i in range(8)]
    text_records = []
    for index in range(120):
        text = "资产负债表：公司经营情况良好。" if index == 3 else f"第 {index} 页叙述内容。"
        text_records.append(_record(
            f"p{index}",
            source_type=SourceType.PDF_TEXT,
            page=index + 1,
            text=text + "字" * 300,
        ))

    payload = _evidence_payload([*text_records, *structured])
    text_items = [item for item in payload if item["source_type"] == "pdf_text"]
    structured_items = [item for item in payload if item["source_type"] == "structured"]

    assert len(structured_items) == 8, "结构化证据必须全部保留"
    assert len(text_items) <= TEXT_EVIDENCE_LIMIT
    assert all(len(item["text"]) <= 240 for item in text_items)
    # 含报表关键字的页应保留在抽样内，不会被长文本输入淹没。
    assert any(item["text"].startswith("资产负债表：") for item in text_items)


def test_evidence_payload_labels_tushare_single_quarter_and_unknown_period_basis():
    single = replace(_record("q"), source_locator=SourceLocator(
        provider="tushare", section="income", record_id="income:600900.SH:20251231:2"))
    unknown = _record("unknown")
    payload = _evidence_payload([single, unknown])
    assert [row["period_basis"] for row in payload] == ["single_quarter", "unknown"]


def test_evidence_payload_keeps_requested_relevant_text_beyond_page_prefix():
    record = _record("p1", source_type=SourceType.PDF_TEXT, page=1,
                     text="目录" * 200 + "经营现金流同比增长至 100 元" + "正文" * 200)
    payload = _evidence_payload([record], terms=("经营现金流",))
    assert "经营现金流同比增长至 100 元" in payload[0]["text"]
    assert len(payload[0]["text"]) <= 240
    assert payload[0]["evidence_id"] == record.stable_id


def test_evidence_excerpt_preserves_distant_distinct_interest_contexts():
    record = _record("p1", source_type=SourceType.PDF_TEXT, page=1,
                     text="开头" * 200 + "经营现金流为 100 元。" + "正文" * 300 + "信用减值损失为 20 元。")
    payload = _evidence_payload([record], terms=("经营现金流", "信用减值"))
    assert "经营现金流为 100 元" in payload[0]["text"]
    assert "信用减值损失为 20 元" in payload[0]["text"]
    assert len(payload[0]["text"]) <= 240


def test_evidence_sampling_retains_page_matching_requested_term():
    records = [_record(f"p{i}", source_type=SourceType.PDF_TEXT, page=i + 1,
                       text="一般文字" if i != 79 else "信用减值损失大幅变化") for i in range(80)]
    payload = _evidence_payload(records, terms=("信用减值",))
    assert records[79].stable_id in {item["evidence_id"] for item in payload}


def test_evidence_sampling_resolves_selected_interest_id_to_report_language():
    records = [_record(f"p{i}", source_type=SourceType.PDF_TEXT, page=i + 1,
                       text="一般文字" if i != 79 else "经营活动产生的现金流净额增长") for i in range(80)]
    payload = _evidence_payload(records, terms=("cash_flow",))
    assert records[79].stable_id in {item["evidence_id"] for item in payload}


def test_evidence_sampling_matches_common_financial_synonym():
    records = [_record(f"p{i}", source_type=SourceType.PDF_TEXT, page=i + 1,
                       text="一般文字" if i != 79 else "归属于母公司所有者的净利润") for i in range(80)]
    payload = _evidence_payload(records, terms=("earnings_quality",))
    assert records[79].stable_id in {item["evidence_id"] for item in payload}
    chinese_payload = _evidence_payload(records, terms=("盈利质量",))
    assert records[79].stable_id in {item["evidence_id"] for item in chinese_payload}


def test_evidence_sampling_represents_multiple_interests_before_filling_budget():
    records = [_record(f"p{i}", source_type=SourceType.PDF_TEXT, page=i + 1,
                       text="经营现金流" if i < 60 else "信用减值情况") for i in range(80)]
    selected = {item["evidence_id"] for item in _evidence_payload(records, terms=("经营现金流", "信用减值"))}
    assert len(selected) == TEXT_EVIDENCE_LIMIT
    assert records[0].stable_id in selected
    assert records[60].stable_id in selected


def test_evidence_sampling_is_stable_when_records_share_a_page():
    records = [_record(f"p{i}", source_type=SourceType.PDF_TEXT, page=1, text="现金流") for i in range(80)]
    forward = [row["evidence_id"] for row in _evidence_payload(records, terms=("cash_flow",))]
    backward = [row["evidence_id"] for row in _evidence_payload(list(reversed(records)), terms=("cash_flow",))]
    assert forward == backward


def test_parse_json_recovers_truncated_output_prefix():
    """解析对截断与尾随文字有回退；完全无法恢复时仍抛出解析错误。"""
    assert _parse_json('{"a": 1, "b": "完整"}') == {"a": 1, "b": "完整"}
    # 完整对象后带模型解释文字：raw_decode 应能取回对象。
    assert _parse_json('{"a": 1} 以上是根据财报得出的结论') == {"a": 1}

    with pytest.raises(json.JSONDecodeError):
        _parse_json('{"a": ')


def test_topic_generator_caps_candidates_and_sends_bounded_evidence():
    """主题规划器应限制候选数量、上调输出预算，并发送封顶后的证据。"""
    records = {
        **{f"s{i}": _record(f"s{i}") for i in range(5)},
        **{
            f"p{i}": _record(
                f"p{i}",
                source_type=SourceType.PDF_TEXT,
                page=i + 1,
                text="经营情况叙述。" + "字" * 200,
            )
            for i in range(60)
        },
    }
    ai = FakeAi({"candidates": []})

    AiTopicGenerator(ai)(records, interests=("cash_flow",))

    prompt = json.loads(ai.last_prompt)
    assert prompt["max_candidates"] == 8
    text_sent = [e for e in prompt["evidence"] if e["source_type"] == "pdf_text"]
    structured_sent = [e for e in prompt["evidence"] if e["source_type"] == "structured"]
    assert len(structured_sent) == 5
    assert len(text_sent) <= TEXT_EVIDENCE_LIMIT
    assert ai.last_kwargs["max_tokens"] >= 3000



def test_quick_analyzer_drops_unknown_and_conflicting_evidence_claims():
    verified = _record("verified")
    conflict = _record("conflict", VerificationState.CONFLICT)
    ai = FakeAi({"conclusions": [
        {"conclusion_id": "ok", "claim": "收入为 100", "key_data": "100 元",
         "significance": "重要", "evidence_ids": [verified.stable_id]},
        {"conclusion_id": "bad", "claim": "冲突值", "key_data": "120 元",
         "significance": "不应输出", "evidence_ids": [conflict.stable_id]},
        {"conclusion_id": "made-up", "claim": "臆测", "key_data": "999 元",
         "significance": "不应输出", "evidence_ids": ["missing"]},
    ]})

    result = AiQuickAnalyzer(ai).analyze([verified, conflict], interests=("cash_flow",))

    assert [item.conclusion_id for item in result.conclusions] == ["ok"]
    assert result.conclusions[0].verification_state is VerificationState.VERIFIED
    assert ai.last_kwargs["thinking"] == {"type": "disabled"}
    assert "json_object" in ai.last_prompt


def test_quick_analyzer_receives_computed_ratio_with_input_lineage():
    revenue = _comparable_record("revenue")
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("20"))
    ai = FakeAi({"conclusions": []})
    AiQuickAnalyzer(ai).analyze([revenue, profit], interests=())
    calculations = json.loads(ai.last_prompt)["calculations"]
    assert calculations[0]["metric"] == "net_profit_margin"
    assert set(calculations[0]["evidence_ids"]) == {revenue.stable_id, profit.stable_id}


def test_quick_calculated_ratio_marks_missing_input_evidence():
    revenue = _comparable_record("revenue")
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("20"))
    ai = FakeAi({"conclusions": [
        {"conclusion_id": "incomplete", "claim": "净利率为 20.0%", "key_data": "", "significance": "利润水平", "evidence_ids": [profit.stable_id]},
        {"conclusion_id": "supported", "claim": "净利率为 20%", "key_data": "", "significance": "利润水平", "evidence_ids": [profit.stable_id, revenue.stable_id]},
    ]})
    result = AiQuickAnalyzer(ai).analyze([revenue, profit], interests=())
    assert [item.conclusion_id for item in result.conclusions] == ["incomplete", "supported"]
    assert result.conclusions[0].claim_verification_reason == "insufficient_inputs"
    assert not result.conclusions[1].claim_verification_reason


def test_topic_calculated_ratio_marks_missing_input_evidence():
    revenue = _comparable_record("revenue")
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("20"))
    candidate = InsightCandidate("margin", "盈利质量", "摘要", (), (revenue.stable_id, profit.stable_id), 18, 12)
    ai = FakeAi({"findings": [
        {"claim": "净利率为 20%", "significance": "盈利水平", "evidence_ids": [profit.stable_id]},
        {"claim": "净利率为 20%", "significance": "盈利水平", "evidence_ids": [profit.stable_id, revenue.stable_id]},
    ]})
    section = AiInsightAnalyzer(ai, InsightScorer()).analyze(candidate, [revenue, profit], ())
    assert len(section.findings) == 2
    assert section.findings[0].claim_verification_reason == "insufficient_inputs"
    assert set(section.findings[1].evidence_ids) == {profit.stable_id, revenue.stable_id}


def test_parent_margin_does_not_require_total_profit_evidence():
    revenue = _comparable_record("revenue")
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("20"))
    parent = replace(_comparable_record("parent"), fact_name="parent_net_profit", value=Decimal("20"))
    ai = FakeAi({"conclusions": [{"conclusion_id": "parent", "claim": "归母净利率为20%",
                                   "significance": "盈利水平", "evidence_ids": [revenue.stable_id, parent.stable_id]}]})
    result = AiQuickAnalyzer(ai).analyze([revenue, profit, parent], ())
    assert [item.conclusion_id for item in result.conclusions] == ["parent"]


def test_equal_ratios_from_two_providers_need_only_one_complete_lineage():
    from financial_report_fetcher.evidence.models import SourceLocator

    revenue = _comparable_record("revenue")
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("20"))
    revenue2 = replace(_comparable_record("revenue2"), source_locator=SourceLocator(provider="other", record_id="r"))
    profit2 = replace(_comparable_record("profit2"), fact_name="net_profit", value=Decimal("20"),
                      source_locator=SourceLocator(provider="other", record_id="p"))
    ai = FakeAi({"conclusions": [{"conclusion_id": "valid", "claim": "净利率为20%", "significance": "盈利水平",
                                   "evidence_ids": [revenue.stable_id, profit.stable_id]}]})
    result = AiQuickAnalyzer(ai).analyze([revenue, profit, revenue2, profit2], ())
    assert [item.conclusion_id for item in result.conclusions] == ["valid"]


def test_topic_rounded_ratio_with_missing_input_is_retained_unverified():
    revenue = replace(_comparable_record("revenue"), value=Decimal("300"))
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("100"))
    candidate = InsightCandidate("margin", "盈利质量", "摘要", (), (revenue.stable_id, profit.stable_id), 18, 12)
    ai = FakeAi({"findings": [{"claim": "净利率约33.3%", "significance": "盈利水平", "evidence_ids": [profit.stable_id]}]})
    section = AiInsightAnalyzer(ai, InsightScorer()).analyze(candidate, [revenue, profit], ())
    assert len(section.findings) == 1
    assert section.findings[0].claim_verification_reason == "insufficient_inputs"


def test_wrong_explicit_profit_margin_is_removed_but_change_is_not_misread():
    revenue = _comparable_record("revenue")
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("20"))
    ids = [revenue.stable_id, profit.stable_id]
    ai = FakeAi({"conclusions": [
        {"conclusion_id": "wrong", "claim": "净利率为21%", "significance": "盈利水平", "evidence_ids": ids},
        {"conclusion_id": "change", "claim": "净利率同比下降1%", "significance": "盈利水平", "evidence_ids": ids},
    ]})
    result = AiQuickAnalyzer(ai).analyze([revenue, profit], ())
    assert [item.conclusion_id for item in result.conclusions] == ["change"]


def test_uncomputed_ratio_with_relevant_sources_is_retained_as_pending():
    income = SourceLocator(provider="tushare", section="income", record_id="income:600900.SH:20251231:1")
    cashflow = SourceLocator(provider="tushare", section="cashflow", record_id="cashflow:600900.SH:20251231:1")
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("20"), source_locator=income,
                     period_basis="reported_period")
    cash = replace(_record("cash"), fact_name="operating_cash_flow", value=Decimal("30"), source_locator=cashflow,
                   period_basis="reported_period")
    pdf = replace(_record("pdf", source_type=SourceType.PDF_TEXT, page=10),
                  value=None, text="报告披露现金流/净利润为1.5倍。")
    ai = FakeAi({"conclusions": [
        {"conclusion_id": "unproven", "claim": "现金流/净利润为1.5倍", "evidence_ids": [profit.stable_id, cash.stable_id]},
        {"conclusion_id": "disclosed", "claim": "现金流/净利润为1.5倍", "evidence_ids": [pdf.stable_id]},
    ]})
    conclusions = AiQuickAnalyzer(ai).analyze([profit, cash, pdf], ()).conclusions
    assert [item.conclusion_id for item in conclusions] == ["unproven", "disclosed"]
    assert conclusions[0].claim_verification_reason == "insufficient_inputs"
    assert conclusions[1].claim_verification_reason == ""


def test_ratio_from_prior_year_pdf_is_not_used_as_current_period_disclosure():
    pdf = replace(_record("pdf", source_type=SourceType.PDF_TEXT, page=10),
                  value=None, text="2024年现金流/净利润为1.5倍。")
    ai = FakeAi({"conclusions": [{"conclusion_id": "wrong_year", "claim": "现金流/净利润为1.5倍", "evidence_ids": [pdf.stable_id]}]})
    assert not AiQuickAnalyzer(ai).analyze([pdf], ()).conclusions


def test_direct_ratio_disclosure_cannot_support_a_different_claim_year():
    pdf = replace(_record("pdf", source_type=SourceType.PDF_TEXT, page=10),
                  value=None, text="2025年净利率为20%。")
    ai = FakeAi({"conclusions": [
        {"conclusion_id": "wrong", "claim": "2024年净利率为20%", "evidence_ids": [pdf.stable_id]},
        {"conclusion_id": "right", "claim": "2025年净利率为20%", "evidence_ids": [pdf.stable_id]},
    ]})
    assert [item.conclusion_id for item in AiQuickAnalyzer(ai).analyze([pdf], ()).conclusions] == ["right"]


def test_topic_direct_ratio_disclosure_cannot_support_a_different_claim_year():
    pdf = replace(_record("pdf", source_type=SourceType.PDF_TEXT, page=10),
                  value=None, text="2025年净利率为20%。")
    candidate = InsightCandidate("margin", "盈利质量", "摘要", (), (pdf.stable_id,), 18, 12)
    ai = FakeAi({"findings": [
        {"claim": "2024年净利率为20%", "significance": "盈利水平", "evidence_ids": [pdf.stable_id]},
        {"claim": "2025年净利率为20%", "significance": "盈利水平", "evidence_ids": [pdf.stable_id]},
    ]})
    section = AiInsightAnalyzer(ai, InsightScorer()).analyze(candidate, [pdf], ())
    assert [item.claim for item in section.findings] == ["2025年净利率为20%"]


def test_direct_ratio_disclosure_can_be_cited_without_calculation_inputs():
    revenue = _comparable_record("revenue")
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("20"))
    pdf = replace(_record("pdf", source_type=SourceType.PDF_TEXT, page=10),
                  value=None, text="2025年净利率为20%。")
    ai = FakeAi({"conclusions": [{"conclusion_id": "direct", "claim": "净利率为20%", "evidence_ids": [pdf.stable_id]}]})
    assert [item.conclusion_id for item in AiQuickAnalyzer(ai).analyze([revenue, profit, pdf], ()).conclusions] == ["direct"]
    conflicting_profit = replace(profit, value=Decimal("30"))
    assert not AiQuickAnalyzer(ai).analyze([revenue, conflicting_profit, pdf], ()).conclusions


def test_profit_margin_accepts_consistent_display_rounding_and_complete_lineage():
    revenue = replace(_comparable_record("revenue"), value=Decimal("300"))
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("100"))
    ai = FakeAi({"conclusions": [
        {"conclusion_id": "valid", "claim": "净利率约33.3%", "significance": "盈利水平",
         "evidence_ids": [revenue.stable_id, profit.stable_id]},
        {"conclusion_id": "missing", "claim": "净利率约33.3%", "significance": "盈利水平",
         "evidence_ids": [profit.stable_id]},
    ]})
    result = AiQuickAnalyzer(ai).analyze([revenue, profit], ())
    assert [item.conclusion_id for item in result.conclusions] == ["valid", "missing"]
    assert result.conclusions[1].claim_verification_reason == "insufficient_inputs"


def test_margin_beside_parent_profit_requires_explicit_scope():
    revenue = _comparable_record("revenue")
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("20"))
    parent = replace(_comparable_record("parent"), fact_name="parent_net_profit", value=Decimal("15"))
    ids = [revenue.stable_id, profit.stable_id, parent.stable_id]
    ai = FakeAi({"conclusions": [
        {"conclusion_id": "ambiguous", "claim": "归母净利润15元，净利率20%", "significance": "盈利", "evidence_ids": ids},
        {"conclusion_id": "clear", "claim": "归母净利润15元，净利率（全部净利润口径）20%", "significance": "盈利", "evidence_ids": ids},
    ]})
    result = AiQuickAnalyzer(ai).analyze([revenue, profit, parent], ())
    assert [item.conclusion_id for item in result.conclusions] == ["clear"]


def test_quick_conclusion_rejects_mixed_report_or_entity_scope():
    consolidated = _record("consolidated")
    parent = replace(_record("parent"), entity_scope=EntityScope.PARENT)
    other_report = replace(_record("other"), report_id="different-report")
    unknown = replace(_record("unknown"), entity_scope=EntityScope.UNKNOWN)
    ai = FakeAi({"conclusions": [
        {"conclusion_id": "mixed_scope", "claim": "利润与收入匹配", "evidence_ids": [consolidated.stable_id, parent.stable_id]},
        {"conclusion_id": "mixed_report", "claim": "财务表现稳定", "evidence_ids": [consolidated.stable_id, other_report.stable_id]},
        {"conclusion_id": "unknown", "claim": "收入为100元", "evidence_ids": [unknown.stable_id]},
        {"conclusion_id": "valid", "claim": "收入为100元", "evidence_ids": [consolidated.stable_id]},
    ]})
    result = AiQuickAnalyzer(ai).analyze([consolidated, parent, other_report, unknown], ())
    assert [item.conclusion_id for item in result.conclusions] == ["valid"]


def test_quick_conclusion_rejects_single_quarter_and_report_period_mix():
    single = replace(_record("single"), source_locator=SourceLocator(
        provider="tushare", section="income", record_id="income:600900.SH:20251231:2"))
    full = replace(_record("full"), source_locator=SourceLocator(
        provider="tushare", section="income", record_id="income:600900.SH:20251231:1"))
    ai = FakeAi({"conclusions": [{"conclusion_id": "mixed", "claim": "收入增长", "evidence_ids": [single.stable_id, full.stable_id]}]})
    assert not AiQuickAnalyzer(ai).analyze([single, full], ()).conclusions


def test_quick_conclusion_does_not_combine_known_and_unknown_numeric_period_basis():
    single = replace(_record("single"), source_locator=SourceLocator(
        provider="tushare", section="income", record_id="income:600900.SH:20251231:2"))
    unknown = _record("unknown")
    ai = FakeAi({"conclusions": [{"conclusion_id": "mixed", "claim": "收入与利润匹配", "evidence_ids": [single.stable_id, unknown.stable_id]}]})
    assert not AiQuickAnalyzer(ai).analyze([single, unknown], ()).conclusions


def test_single_quarter_evidence_requires_explicit_quarter_in_quick_conclusion():
    single = replace(_record("single"), source_locator=SourceLocator(
        provider="tushare", section="income", record_id="income:600900.SH:20251231:2"))
    ai = FakeAi({"conclusions": [
        {"conclusion_id": "annual", "claim": "2025年收入100元", "evidence_ids": [single.stable_id]},
        {"conclusion_id": "vague", "claim": "收入100元", "evidence_ids": [single.stable_id]},
        {"conclusion_id": "contradictory", "claim": "第四季度及全年收入100元", "evidence_ids": [single.stable_id]},
        {"conclusion_id": "wrong_quarter", "claim": "2025年第三季度收入100元", "evidence_ids": [single.stable_id]},
        {"conclusion_id": "wrong_year", "claim": "2024年第四季度收入100元", "evidence_ids": [single.stable_id]},
        {"conclusion_id": "quarter", "claim": "2025年第四季度收入100元", "evidence_ids": [single.stable_id]},
    ]})
    assert [item.conclusion_id for item in AiQuickAnalyzer(ai).analyze([single], ()).conclusions] == ["quarter"]


def test_single_quarter_evidence_requires_quarter_in_deep_finding():
    single = replace(_record("single"), source_locator=SourceLocator(
        provider="tushare", section="income", record_id="income:600900.SH:20251231:2"))
    candidate = InsightCandidate("q", "经营", "摘要", (), (single.stable_id,), 18, 12)
    ai = FakeAi({"findings": [
        {"claim": "2025年收入100元", "significance": "收入规模", "evidence_ids": [single.stable_id]},
        {"claim": "2025年第四季度收入100元", "significance": "收入规模", "evidence_ids": [single.stable_id]},
    ]})
    section = AiInsightAnalyzer(ai, InsightScorer()).analyze(candidate, [single], ())
    assert [finding.claim for finding in section.findings] == ["2025年第四季度收入100元"]


def test_single_quarter_does_not_leak_annual_claim_in_topic_summary():
    single = replace(_record("single"), source_locator=SourceLocator(
        provider="tushare", section="income", record_id="income:600900.SH:20251231:2"))
    candidate = InsightCandidate("q", "2025年全年经营表现", "2025年全年收入100元", (), (single.stable_id,), 18, 12)
    section = AiInsightAnalyzer(FakeAi({"findings": []}), InsightScorer()).analyze(candidate, [single], ())
    assert section.summary == ""
    assert "全年" not in section.title


def test_quick_analyzer_retries_empty_json_response_once():
    ai = SequenceAi(["", '{"conclusions": []}'])

    result = AiQuickAnalyzer(ai).analyze([], interests=())

    assert result.conclusions == []
    assert ai.calls == 2


def test_quick_analyzer_reports_clear_error_after_two_invalid_responses():
    ai = SequenceAi(["", "not json"])

    with pytest.raises(ValueError, match="连续两次未返回有效 JSON"):
        AiQuickAnalyzer(ai).analyze([], interests=())

    assert ai.calls == 2


def test_topic_generator_returns_only_candidates_with_known_evidence():
    record = _record("e1")
    generator = AiTopicGenerator(FakeAi({"candidates": [
        {"candidate_id": "cash", "title": "现金质量", "summary": "摘要",
         "interest_tags": ["cash_flow"], "evidence_ids": [record.stable_id],
         "materiality_score": 18, "clarity_score": 12},
        {"candidate_id": "fake", "title": "虚构", "summary": "摘要",
         "interest_tags": [], "evidence_ids": ["missing"],
         "materiality_score": 20, "clarity_score": 15},
    ]}))

    candidates = generator({record.stable_id: record}, ("cash_flow",))

    assert [item["candidate_id"] for item in candidates] == ["cash"]


def test_structure_visualizer_uses_only_pdf_records_and_validates_evidence():
    pdf_record = replace(_record("pdf", source_type=SourceType.PDF_TEXT, page=12),
                         value=Decimal("12"), unit="亿元", text="本期表头：本期\n数据行：经营活动产生的现金流量净额 12")
    investing = replace(_record("pdf2", source_type=SourceType.PDF_TEXT, page=12),
                        value=Decimal("-3"), unit="亿元", text="本期表头：本期\n数据行：投资活动产生的现金流量净额 -3")
    web_record = _record("web", source_type=SourceType.STRUCTURED, text="网页结构化数据。")
    ai = FakeAi({"cards": [{
        "id": "cash_flow_structure", "topic_id": "cash", "kind": "cash_flow",
        "rows": [
            {"metric_id": "operating_cash_flow", "label": "经营活动产生的现金流量净额", "value": 12,
             "unit": "亿元", "direction": "inflow", "evidence_ids": [pdf_record.stable_id]},
            {"metric_id": "investing_cash_flow", "label": "投资活动产生的现金流量净额", "value": -3,
             "unit": "亿元", "direction": "outflow", "evidence_ids": [investing.stable_id]},
        ],
    }]})

    result = AiStructureVisualizer(ai).analyze(
        [pdf_record, investing, web_record], "2025-12-31", {"cash_flow_structure": "cash"}
    )

    assert result.cards[0].status == "partial"
    assert result.cards[0].rows[0].evidence_ids == (pdf_record.stable_id,)
    assert web_record.stable_id not in ai.last_prompt
    prompt = json.loads(ai.last_prompt)
    assert prompt["evidence"] == [{
        "evidence_id": pdf_record.stable_id,
        "page": 12,
        "period": "2025-12-31",
        "text": pdf_record.text,
    }, {
        "evidence_id": investing.stable_id, "page": 12, "period": "2025-12-31", "text": investing.text,
    }]


def test_structure_visualizer_excludes_wrong_scope_period_and_unlocatable_pdf_records():
    valid = _record("valid", source_type=SourceType.PDF_TEXT, page=8, text="有效页")
    invalid_records = [
        _record("parent", source_type=SourceType.PDF_TEXT, page=9, text="母公司页", entity_scope=EntityScope.PARENT),
        _record("prior", source_type=SourceType.PDF_TEXT, page=10, text="上期页", period="2024-12-31"),
        _record("unlocated", source_type=SourceType.PDF_TEXT, page=None, text="无页码"),
    ]
    ai = FakeAi({"cards": []})

    AiStructureVisualizer(ai).analyze(
        [valid, *invalid_records], "2025-12-31", {"cash_flow_structure": "cash"}
    )

    prompt = json.loads(ai.last_prompt)
    assert [item["evidence_id"] for item in prompt["evidence"]] == [valid.stable_id]


@pytest.mark.parametrize("payload, topic_ids", [
    ({"cards": [{
        "id": "cash_flow_structure", "topic_id": "cash", "kind": "cash_flow",
        "rows": [{"metric_id": "operating_cash_flow", "label": "经营活动现金流净额",
                  "value": 12, "unit": "亿元", "direction": "inflow",
                  "evidence_ids": ["missing"]}],
    }]}, {"cash_flow_structure": "cash"}),
    ({"cards": "not-an-array"}, {"cash_flow_structure": "cash"}),
    ({"cards": []}, {}),
])
def test_structure_visualizer_safely_degrades_invalid_evidence_or_missing_topic(payload, topic_ids):
    pdf_record = _record("pdf", source_type=SourceType.PDF_TEXT, page=12, text="现金流量表披露。")
    result = AiStructureVisualizer(FakeAi(payload)).analyze(
        [pdf_record], "2025-12-31", topic_ids
    )
    assert not result.cards or result.cards[0].status == "unavailable"


def test_structure_visualizer_downgrades_when_pdf_has_no_provable_current_period_cell():
    ai = SequenceAi(["{}"])
    page_record = _record(
        "same-page", source_type=SourceType.PDF_TEXT, page=12,
        text="本期 100 上期 90", current_period_cell=False,
    )
    result = AiStructureVisualizer(ai).analyze(
        [page_record], "2025-12-31", {"cash_flow_structure": "cash"}
    )
    assert result.cards == ()
    assert ai.calls == 0


def test_structure_visualizer_safely_degrades_invalid_json():
    pdf_record = _record("pdf", source_type=SourceType.PDF_TEXT, page=12, text="现金流量表披露。")
    result = AiStructureVisualizer(SequenceAi(["not json", "still not json"])).analyze(
        [pdf_record], "2025-12-31", {"cash_flow_structure": "cash"}
    )
    assert result.cards == ()


@pytest.mark.parametrize("error", [RuntimeError("AI HTTP 失败"), TimeoutError("AI 超时")])
def test_structure_visualizer_safely_degrades_service_errors(error):
    class RaisingAi:
        def ask(self, *_args, **_kwargs):
            raise error

    pdf_record = _record("pdf", source_type=SourceType.PDF_TEXT, page=12, text="现金流量表披露。")

    result = AiStructureVisualizer(RaisingAi()).analyze(
        [pdf_record], "2025-12-31", {"cash_flow_structure": "cash"}
    )

    assert result.cards == ()


def test_insight_analyzer_limits_highlight_and_risk_to_verified_evidence():
    record = _record("e1", VerificationState.SINGLE_SOURCE)
    candidate = InsightCandidate(
        "cash", "现金质量", "摘要", ("cash_flow",), (record.stable_id,), 18, 12
    )
    ai = FakeAi({"findings": [{
        "claim": "现金改善", "significance": "偿债能力增强",
        "evidence_ids": [record.stable_id],
        "highlight_spans": ["现金", "改善", "多余"],
        "risk_state": "verified_risk",
    }] * 3})

    section = AiInsightAnalyzer(ai, InsightScorer()).analyze(
        candidate, [record], interests=("cash_flow",)
    )

    assert section.verification_state is VerificationState.SINGLE_SOURCE
    assert all(item.risk_state == "neutral" for item in section.findings)
    assert all(len(item.highlight_spans) == 2 for item in section.findings)


def test_missing_ratio_input_is_retained_as_unverified_not_conflict():
    revenue = _comparable_record('revenue')
    profit = replace(_comparable_record('profit'), fact_name='net_profit', value=Decimal('20'))
    ai = FakeAi({'conclusions': [
        {'conclusion_id': 'partial', 'claim': '净利率为20%', 'evidence_ids': [profit.stable_id]},
        {'conclusion_id': 'wrong', 'claim': '净利率为21%', 'evidence_ids': [profit.stable_id, revenue.stable_id]},
    ]})
    result = AiQuickAnalyzer(ai).analyze([revenue, profit], ())
    assert [item.conclusion_id for item in result.conclusions] == ['partial']
    assert result.conclusions[0].claim_verification == 'unverified'
    assert result.conclusions[0].claim_verification_reason == 'insufficient_inputs'


def test_detailed_ratio_missing_input_is_retained_without_verified_risk():
    revenue = _comparable_record('revenue')
    profit = replace(_comparable_record('profit'), fact_name='net_profit', value=Decimal('20'))
    candidate = InsightCandidate('margin', '盈利质量', '摘要', (), (revenue.stable_id, profit.stable_id), 18, 12)
    ai = FakeAi({'findings': [
        {'claim': '净利率为20%', 'significance': '盈利水平', 'evidence_ids': [profit.stable_id], 'risk_state': 'verified_risk'}
    ]})
    section = AiInsightAnalyzer(ai, InsightScorer()).analyze(candidate, [revenue, profit], ())
    assert len(section.findings) == 1
    assert section.findings[0].claim_verification_reason == 'insufficient_inputs'
    assert section.findings[0].risk_state == 'unverified'


def test_missing_ratio_citation_does_not_hide_conflicting_computations():
    revenue = _comparable_record('revenue')
    profit = replace(_comparable_record('profit'), fact_name='net_profit', value=Decimal('20'))
    revenue2 = replace(_comparable_record('revenue2'), source_locator=SourceLocator(provider='other', record_id='r'))
    profit2 = replace(_comparable_record('profit2'), fact_name='net_profit', value=Decimal('30'),
                      source_locator=SourceLocator(provider='other', record_id='p'))
    ai = FakeAi({'conclusions': [{'conclusion_id':'q', 'claim':'净利率为20%', 'evidence_ids':[profit.stable_id]}]})
    assert not AiQuickAnalyzer(ai).analyze([revenue, profit, revenue2, profit2], ()).conclusions


def test_uncited_ratio_inputs_cannot_be_retained_as_incomplete_citation():
    revenue = _comparable_record('revenue')
    profit = replace(_comparable_record('profit'), fact_name='net_profit', value=Decimal('20'))
    unrelated = replace(_comparable_record('asset'), fact_name='total_assets', value=Decimal('1000'))
    ai = FakeAi({'conclusions':[{'conclusion_id':'q', 'claim':'净利率为20%',
                                 'evidence_ids':[unrelated.stable_id]}]})
    assert not AiQuickAnalyzer(ai).analyze([revenue, profit, unrelated], ()).conclusions


def test_missing_ratio_citation_cannot_borrow_another_year_calculation():
    revenue = _comparable_record('revenue')
    profit = replace(_comparable_record('profit'), fact_name='net_profit', value=Decimal('20'))
    ai = FakeAi({'conclusions':[{'conclusion_id':'q', 'claim':'2024年净利率为20%',
                                 'evidence_ids':[profit.stable_id]}]})
    assert not AiQuickAnalyzer(ai).analyze([revenue, profit], ()).conclusions


def test_fully_cited_ratio_cannot_use_different_years_calculation():
    revenue = _comparable_record('revenue')
    profit = replace(_comparable_record('profit'), fact_name='net_profit', value=Decimal('20'))
    ids = [revenue.stable_id, profit.stable_id]
    ai = FakeAi({'conclusions': [
        {'conclusion_id':'wrong', 'claim':'2024年净利率为20%', 'evidence_ids':ids},
        {'conclusion_id':'valid', 'claim':'2025年净利率为20%', 'evidence_ids':ids},
    ]})
    result = AiQuickAnalyzer(ai).analyze([revenue, profit], ())
    assert [item.conclusion_id for item in result.conclusions] == ['valid']


def test_detailed_fully_cited_ratio_cannot_use_different_years_calculation():
    revenue = _comparable_record('revenue')
    profit = replace(_comparable_record('profit'), fact_name='net_profit', value=Decimal('20'))
    ids = (revenue.stable_id, profit.stable_id)
    candidate = InsightCandidate('margin', '盈利质量', '摘要', (), ids, 18, 12)
    ai = FakeAi({'findings': [
        {'claim':'2024年净利率为20%', 'significance':'盈利水平', 'evidence_ids':list(ids)},
        {'claim':'2025年净利率为20%', 'significance':'盈利水平', 'evidence_ids':list(ids)},
    ]})
    result = AiInsightAnalyzer(ai, InsightScorer()).analyze(candidate, [revenue, profit], ())
    assert [item.claim for item in result.findings] == ['2025年净利率为20%']


def test_revenue_and_total_revenue_claims_must_use_matching_structured_fact():
    operating = replace(_comparable_record('operating'), fact_name='revenue', value=Decimal('100'))
    total = replace(_comparable_record('total'), fact_name='total_revenue', value=Decimal('120'))
    ai = FakeAi({'conclusions': [
        {'conclusion_id':'wrong_operating', 'claim':'营业收入120元', 'evidence_ids':[total.stable_id]},
        {'conclusion_id':'wrong_total', 'claim':'营业总收入100元', 'evidence_ids':[operating.stable_id]},
        {'conclusion_id':'correct', 'claim':'营业收入100元', 'evidence_ids':[operating.stable_id]},
    ]})
    assert [c.conclusion_id for c in AiQuickAnalyzer(ai).analyze([operating,total], ()).conclusions] == ['correct']


def test_detailed_total_revenue_cannot_be_presented_as_operating_revenue():
    total = replace(_comparable_record('total'), fact_name='total_revenue', value=Decimal('120'))
    candidate = InsightCandidate('income', '收入', '摘要', (), (total.stable_id,), 18, 12)
    ai = FakeAi({'findings': [
        {'claim':'营业收入120元', 'significance':'经营情况', 'evidence_ids':[total.stable_id]},
        {'claim':'营业总收入120元', 'significance':'经营情况', 'evidence_ids':[total.stable_id]},
    ]})
    result = AiInsightAnalyzer(ai, InsightScorer()).analyze(candidate, [total], ())
    assert [item.claim for item in result.findings] == ['营业总收入120元']


def test_total_revenue_cannot_be_relabelled_when_other_structured_facts_are_cited():
    total = replace(_comparable_record('total'), fact_name='total_revenue', value=Decimal('120'))
    profit = replace(_comparable_record('profit'), fact_name='net_profit', value=Decimal('20'))
    ai = FakeAi({'conclusions':[{'conclusion_id':'q', 'claim':'营业收入120元，净利润20元',
                                 'evidence_ids':[total.stable_id,profit.stable_id]}]})
    assert not AiQuickAnalyzer(ai).analyze([total, profit], ()).conclusions


def test_model_inputs_explicitly_distinguish_operating_and_total_revenue():
    operating = replace(_comparable_record('operating'), fact_name='revenue')
    total = replace(_comparable_record('total'), fact_name='total_revenue')
    ai = FakeAi({'conclusions':[]})
    AiQuickAnalyzer(ai).analyze([operating,total], ())
    facts = {item['fact_name']:item for item in json.loads(ai.last_prompt)['evidence']}
    assert facts['revenue']['fact_label'] == '营业收入'
    assert facts['total_revenue']['fact_label'] == '营业总收入'
    assert '不得混用' in ai.last_kwargs['system']
    assert '营业总收入' in ai.last_kwargs['system']


def test_ocr_reconstructed_total_revenue_cannot_be_relabelled():
    total = replace(_comparable_record('total'), fact_name='total_revenue', value=Decimal('120'),
                    source_type=SourceType.OCR_TABLE, raw_field_name='ocr_reconstructed_financial_row')
    ai = FakeAi({'conclusions':[{'conclusion_id':'q','claim':'营业收入120元', 'evidence_ids':[total.stable_id]}]})
    assert not AiQuickAnalyzer(ai).analyze([total], ()).conclusions


def test_two_cited_revenue_types_cannot_swap_stated_amounts():
    operating = replace(_comparable_record('operating'), fact_name='revenue', value=Decimal('100'))
    total = replace(_comparable_record('total'), fact_name='total_revenue', value=Decimal('120'))
    ids = [operating.stable_id, total.stable_id]
    ai = FakeAi({'conclusions': [
        {'conclusion_id':'wrong', 'claim':'营业收入120元，营业总收入100元', 'evidence_ids':ids},
        {'conclusion_id':'right', 'claim':'营业收入100元，营业总收入120元', 'evidence_ids':ids},
    ]})
    result = AiQuickAnalyzer(ai).analyze([operating,total], ())
    assert [item.conclusion_id for item in result.conclusions] == ['right']


def test_revenue_amount_comparison_respects_display_units_and_rounding():
    operating = replace(_comparable_record('operating'), fact_name='revenue', value=Decimal('168838102514.79'))
    ai = FakeAi({'conclusions': [
        {'conclusion_id':'right', 'claim':'营业收入约1688.38亿元', 'evidence_ids':[operating.stable_id]},
        {'conclusion_id':'wrong', 'claim':'营业收入约1720.54亿元', 'evidence_ids':[operating.stable_id]},
    ]})
    result = AiQuickAnalyzer(ai).analyze([operating], ())
    assert [item.conclusion_id for item in result.conclusions] == ['right']


def test_revenue_amount_uses_explicit_nearby_year():
    operating = replace(_comparable_record('operating'), fact_name='revenue', value=Decimal('100'))
    ai = FakeAi({'conclusions': [
        {'conclusion_id':'wrong', 'claim':'2024年营业收入100元', 'evidence_ids':[operating.stable_id]},
        {'conclusion_id':'right', 'claim':'2025年营业收入100元', 'evidence_ids':[operating.stable_id]},
    ]})
    result = AiQuickAnalyzer(ai).analyze([operating], ())
    assert [item.conclusion_id for item in result.conclusions] == ['right']


def test_detail_revenue_amount_conflict_is_filtered():
    operating = replace(_comparable_record('operating'), fact_name='revenue', value=Decimal('100'))
    total = replace(_comparable_record('total'), fact_name='total_revenue', value=Decimal('120'))
    ids = (operating.stable_id,total.stable_id)
    candidate = InsightCandidate('income','收入','摘要',(),ids,18,12)
    ai = FakeAi({'findings':[{'claim':'营业收入120元，营业总收入100元','significance':'经营情况','evidence_ids':list(ids)}]})
    assert not AiInsightAnalyzer(ai, InsightScorer()).analyze(candidate,[operating,total],()).findings


def test_uncomputed_ratio_with_relevant_source_is_retained_as_pending():
    profit = replace(_comparable_record('profit'), fact_name='net_profit', value=Decimal('20'))
    ai = FakeAi({'conclusions':[{'conclusion_id':'q','claim':'净利率为20%',
                                 'evidence_ids':[profit.stable_id]}]})
    result = AiQuickAnalyzer(ai).analyze([profit], ())
    assert [item.conclusion_id for item in result.conclusions] == ['q']
    assert result.conclusions[0].claim_verification_reason == 'insufficient_inputs'


def test_uncomputed_ratio_with_only_unrelated_source_is_not_retained():
    assets = replace(_comparable_record('assets'), fact_name='total_assets', value=Decimal('100'))
    ai = FakeAi({'conclusions':[{'conclusion_id':'q','claim':'净利率为20%',
                                 'evidence_ids':[assets.stable_id]}]})
    assert not AiQuickAnalyzer(ai).analyze([assets], ()).conclusions


def test_uncomputed_detailed_ratio_is_retained_with_specific_pending_reason():
    profit = replace(_comparable_record('profit'), fact_name='net_profit', value=Decimal('20'))
    candidate = InsightCandidate('margin','盈利质量','摘要',(),(profit.stable_id,),18,12)
    ai = FakeAi({'findings':[{'claim':'净利率20%','significance':'盈利表现',
                              'evidence_ids':[profit.stable_id],'risk_state':'verified_risk'}]})
    result = AiInsightAnalyzer(ai, InsightScorer()).analyze(candidate,[profit],())
    assert len(result.findings) == 1
    assert result.findings[0].claim_verification_reason == 'insufficient_inputs'
    assert result.findings[0].risk_state == 'unverified'
