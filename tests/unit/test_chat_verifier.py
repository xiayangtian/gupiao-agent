import pytest

from webapp.chat_models import EvidenceArtifact, Fact, FactConflict, Scope, VerificationIssue, VerificationReport
from webapp.chat_verifier import (
    BLOCKED_ANSWER_NOTICE, UNSUPPORTED_NUMERIC_NOTICE, ClaimVerifier,
    has_authorized_retrieval_evidence, should_enforce_answer_verification,
)


def _scope():
    return Scope.company_only("601288", "农业银行", ["601288:2026-06-30:semi_annual"])


def _fact(code="601288", value=100):
    return Fact("营业收入", value, "亿元", "2026-06-30", "semi_annual_cumulative", "consolidated", code, "pdf", ("pdf_p40",), "verified")


def _artifact(code="601288"):
    return EvidenceArtifact.pdf(f"{code}:2026-06-30:semi_annual", "report.pdf", 40, "营业收入", pdf_url="/api/history-pdf/report.pdf#page=40")


@pytest.mark.parametrize("answer", [
    "比如市盈率按假设的10倍讨论，而公司营收增长30%。",
    "公司营收增长30%，比如假设股价10元作示例。",
])
def test_general_knowledge_hypothetical_example_does_not_exempt_other_claims_in_sentence(answer):
    report = ClaimVerifier().verify(
        answer, Scope.whole_corpus(), (), (), (), answer_intent="financial_knowledge",
    )

    assert report.status == "blocked"
    assert any(issue.code == "unsupported_numeric_claim" for issue in report.issues)


def test_whole_corpus_report_ids_alone_are_not_authorized_retrieval_evidence():
    assert not has_authorized_retrieval_evidence(
        ["not-a-known-report:2026-06-30:annual"], Scope.whole_corpus(),
    )


def test_numeric_claim_without_supporting_fact_is_blocked():
    report = ClaimVerifier().verify("营收为 4108.71 亿元", _scope(), facts=(), artifacts=(), conflicts=())
    assert report.status == "blocked"
    assert report.issues[0].code == "unsupported_numeric_claim"


def test_numeric_claim_without_same_period_anchor_is_not_called_a_contradiction():
    fact = Fact("price", 3.81, "元/股", "2026-10-27", "point_in_time", "security",
                "601398", "tool", ("quote:price",), "reference", "2026-10-27",
                source_category="market")

    report = ClaimVerifier().verify(
        "农业银行股价为99.99元/股，外部参考。", Scope.company_only("601398", "农业银行"),
        [fact], (), (), answer_intent="market_quote",
    )

    assert [issue.code for issue in report.issues] == ["unsupported_numeric_claim"]


def test_numeric_claim_contradicted_by_same_scope_fact_is_classified_as_hard_error():
    fact = Fact("price", 3.81, "元/股", "2026-10-27", "point_in_time", "security",
                "601398", "tool", ("quote:price",), "reference", "2026-10-27",
                source_category="market")

    report = ClaimVerifier().verify(
        "农业银行股价为99.99元/股，外部参考。", Scope.company_only("601398", "农业银行"),
        [fact], (), (), requested_period="2026-10-27", answer_intent="market_quote",
    )

    assert report.status == "blocked"
    assert [issue.code for issue in report.issues] == ["contradicted_numeric_claim"]


def test_numeric_verification_is_observation_only_by_default_even_without_authorized_evidence(monkeypatch):
    monkeypatch.setenv("CHAT_ANSWER_VERIFICATION_ENFORCEMENT", "0")
    report = VerificationReport("blocked", issues=(VerificationIssue(
        "unsupported_numeric_claim", "blocked", "回答中的数值没有可核验证据。",
    ),))

    assert not should_enforce_answer_verification(report, has_authorized_evidence=True)
    assert not should_enforce_answer_verification(report, has_authorized_evidence=False)


def test_numeric_verification_cannot_be_forced_on_by_market_path_override(monkeypatch):
    monkeypatch.setenv("CHAT_ANSWER_VERIFICATION_ENFORCEMENT", "0")
    numeric = VerificationReport("blocked", issues=(VerificationIssue(
        "unsupported_numeric_claim", "blocked", "回答中的数值没有可核验证据。",
    ),))

    assert not should_enforce_answer_verification(
        numeric, has_authorized_evidence=True, force_enforcement=True,
    )


def test_numeric_verification_can_be_reenabled_and_scope_blocks_are_never_disabled(monkeypatch):
    numeric = VerificationReport("blocked", issues=(VerificationIssue(
        "unsupported_numeric_claim", "blocked", "回答中的数值没有可核验证据。",
    ),))
    scope = VerificationReport("blocked", issues=(VerificationIssue(
        "scope_violation", "blocked", "事实超出本次问答范围。",
    ),))

    monkeypatch.setenv("CHAT_ANSWER_VERIFICATION_ENFORCEMENT", "1")
    assert should_enforce_answer_verification(numeric, has_authorized_evidence=True)
    monkeypatch.setenv("CHAT_ANSWER_VERIFICATION_ENFORCEMENT", "0")
    assert should_enforce_answer_verification(scope, has_authorized_evidence=True)
    assert not should_enforce_answer_verification(
        numeric, has_authorized_evidence=True, force_enforcement=True,
    )


def test_unknown_and_mixed_blockers_remain_fail_closed(monkeypatch):
    monkeypatch.setenv("CHAT_ANSWER_VERIFICATION_ENFORCEMENT", "0")
    unknown = VerificationReport("blocked", issues=(VerificationIssue(
        "future_blocker", "blocked", "未分类问题。",
    ),))
    mixed = VerificationReport("blocked", issues=(
        VerificationIssue("unsupported_numeric_claim", "blocked", "数值无支持。"),
        VerificationIssue("scope_violation", "blocked", "事实超出范围。"),
    ))

    assert should_enforce_answer_verification(unknown, has_authorized_evidence=True)
    assert should_enforce_answer_verification(mixed, has_authorized_evidence=True)
    assert should_enforce_answer_verification(VerificationReport("blocked"), has_authorized_evidence=True)


def test_invalid_numeric_enforcement_setting_fails_closed(monkeypatch):
    monkeypatch.setenv("CHAT_ANSWER_VERIFICATION_ENFORCEMENT", "maybe")
    numeric = VerificationReport("blocked", issues=(VerificationIssue(
        "unsupported_numeric_claim", "blocked", "回答中的数值没有可核验证据。",
    ),))

    assert should_enforce_answer_verification(numeric, has_authorized_evidence=True)


def test_general_knowledge_allows_explicitly_hypothetical_numeric_examples_only():
    verifier = ClaimVerifier()
    hypothetical = "比如假设股价20元、每股收益2元，市盈率就是10倍，这是一个假设示例。"

    report = verifier.verify(hypothetical, Scope.whole_corpus(), (), (), (), answer_intent="general_knowledge")
    unsupported = verifier.verify(
        "假设股价20元、每股收益2元；当前市盈率为30倍。",
        Scope.whole_corpus(), (), (), (), answer_intent="general_knowledge",
    )

    assert report.status == "passed"
    assert report.supported_fact_ids == ()
    assert unsupported.status == "blocked"
    assert any(issue.code == "unsupported_numeric_claim" for issue in unsupported.issues)


def test_scope_external_fact_is_blocked_even_when_number_has_artifact():
    report = ClaimVerifier().verify("长江电力营收为 100 亿元", _scope(), [_fact("600900")], [_artifact("600900")], ())
    assert report.status == "blocked"
    assert any(issue.code == "scope_violation" for issue in report.issues)


def test_conflict_requires_disclosure_in_answer():
    facts = (_fact(value=100), _fact(value=120))
    conflict = FactConflict("营业收入", facts, "同指标同期间同口径数值不一致")
    report = ClaimVerifier().verify("营业收入为 100 亿元", _scope(), facts, [_artifact()], [conflict])
    assert report.status == "partial"
    assert any(issue.code == "undisclosed_conflict" for issue in report.issues)


def test_reference_requires_external_reference_wording():
    fact = Fact("价格", 10, "元/股", "as_of", "point_in_time", "consolidated", "601288", "tool", ("tool:quote",), "reference", "2026-09-15")
    report = ClaimVerifier().verify("价格为 10 元/股", _scope(), [fact], (), ())
    assert report.status == "partial"
    assert any(issue.code == "external_reference_ambiguity" for issue in report.issues)


def test_tencent_quote_metric_aliases_verify_point_in_time_price_components():
    quote_facts = [
        Fact(metric, value, unit, "2026-10-20", "point_in_time", "security", "600690",
             "tool", (f"quote:{metric}",), "reference", "2026-10-20 16:14:52", source_category="market")
        for metric, value, unit in (
            ("price", 20.11, "元/股"), ("previous_close", 20.76, "元/股"),
            ("price_change", -0.65, "元/股"), ("price_change_pct", -3.13, "百分比"),
        )
    ]
    answer = "外部参考：海尔智家现价20.11元/股；昨收20.76元/股；涨跌额-0.65元/股；涨跌幅-3.13%。"

    report = ClaimVerifier().verify(
        answer, Scope.company_only("600690", "海尔智家"), quote_facts, (), (), answer_intent="market_quote",
    )

    assert report.status == "passed"
    assert set(report.supported_fact_ids) == {fact.evidence_ids[0] for fact in quote_facts}


def test_unavailable_pdf_file_cannot_back_a_numeric_fact():
    unavailable = EvidenceArtifact.pdf(
        "601288:2026-06-30:semi_annual", "report.pdf", 40, "营业收入 100 亿元",
        availability="missing_file",
    )
    fact = _fact(value=100)
    report = ClaimVerifier().verify("营业收入为 100 亿元", _scope(), [fact], [unavailable], ())

    assert report.status == "blocked"
    assert any(issue.code == "invalid_pdf_evidence" for issue in report.issues)


def test_numeric_claim_requires_the_same_metric_not_just_the_same_value():
    report = ClaimVerifier().verify("净利润为 100 亿元", _scope(), [_fact(value=100)], [_artifact()], ())
    assert report.status == "blocked"
    assert any(issue.code == "unsupported_numeric_claim" for issue in report.issues)


def test_thousands_separated_claim_is_matched_as_one_value():
    """千分位逗号不得把金额切碎：指标词仍与整个金额同属一条论断。"""
    report = ClaimVerifier().verify("营业收入为 4,108.71 亿元。", _scope(), [_fact(value=4108.71)], [_artifact()], ())

    assert report.status == "passed"
    assert report.supported_fact_ids == ("pdf_p40",)


def test_unsupported_thousands_separated_claim_is_still_blocked():
    report = ClaimVerifier().verify("营业收入为 5,000.00 亿元。", _scope(), [_fact(value=4108.71)], [_artifact()], ())

    assert report.status == "blocked"
    assert ClaimVerifier().degrade_blocked(
        "营业收入为 5,000.00 亿元。", _scope(), [_fact(value=4108.71)],
    ) == BLOCKED_ANSWER_NOTICE


def test_metric_alias_makes_relevant_conflict_require_disclosure():
    facts = (_fact(value=100), _fact(value=120))
    conflict = FactConflict("revenue", facts, "同指标同期间同口径数值不一致")
    report = ClaimVerifier().verify("营业收入为 100 亿元", _scope(), facts, [_artifact()], [conflict])
    assert report.status == "partial"
    assert any(issue.code == "undisclosed_conflict" for issue in report.issues)


def test_metric_word_is_judged_per_claim_not_per_answer():
    """同值同单位、同篇多指标时，整篇出现的指标词不得让另一端成为受支持。"""
    report = ClaimVerifier().verify(
        "营业收入为 100 亿元，净利润为 100 亿元。", _scope(), [_fact(value=100)], [_artifact()], (),
    )

    assert report.status == "blocked"
    assert any(issue.code == "unsupported_numeric_claim" for issue in report.issues)
    assert report.supported_fact_ids == ("pdf_p40",)


def test_out_of_scope_fact_does_not_support_a_numeric_claim():
    report = ClaimVerifier().verify(
        "长江电力营收为 100 亿元", _scope(), [_fact("600900")], [_artifact("600900")], (),
    )

    assert any(issue.code == "unsupported_numeric_claim" for issue in report.issues)


def test_blocked_degradation_keeps_supported_claims_and_drops_only_unsupported_ones():
    facts = [_fact(value=100)]
    answer = "营业收入为 100 亿元，净利润为 999 亿元。"

    assert ClaimVerifier().verify(answer, _scope(), facts, [_artifact()], ()).status == "blocked"
    degraded = ClaimVerifier().degrade_blocked(answer, _scope(), facts)

    assert "100 亿元" in degraded
    assert "999" not in degraded
    assert UNSUPPORTED_NUMERIC_NOTICE in degraded
    assert "没有找到可核实的公开披露" not in degraded


def test_blocked_degradation_without_supported_claims_replaces_the_whole_answer():
    answer = "经营活动现金流量净额为 -621.69 亿元，主要受客户贷款及垫款净增加影响。"

    assert ClaimVerifier().degrade_blocked(answer, _scope(), ()) == BLOCKED_ANSWER_NOTICE


def test_blocked_degradation_keeps_the_scoped_company_name():
    """降级只动数值论断，不改写用户能读到的公司身份与上下文。"""
    facts = [_fact(value=100)]
    answer = "农业银行营业收入为 100 亿元，今日股价为 3.2 元/股。"

    degraded = ClaimVerifier().degrade_blocked(answer, _scope(), facts)

    assert "农业银行" in degraded
    assert "营业收入为 100 亿元" in degraded
    assert "3.2" not in degraded


def test_derived_claim_requires_all_underlying_facts_in_same_run():
    from webapp.chat_facts import derive_growth

    baseline = Fact("revenue", 100, "亿元", "2024-12-31", "annual", "consolidated",
                    "601288", "pdf", ("baseline",), "verified", source_category="local_pdf")
    current = Fact("revenue", 125, "亿元", "2025-12-31", "annual", "consolidated",
                   "601288", "pdf", ("current",), "verified", source_category="local_pdf")
    derived = derive_growth(current, baseline, relation="yoy")
    verifier = ClaimVerifier()

    assert derived is not None
    assert verifier.verify("营收同比增长 25%", _scope(), [current, derived], (), (),
                           answer_intent="financial_trend").status == "blocked"
    assert verifier.verify("营收同比增长 25%", _scope(), [baseline, current, derived], (), (),
                           answer_intent="financial_trend").status == "passed"


def test_forged_derived_value_or_formula_cannot_pass_lineage_validation():
    from dataclasses import replace
    from webapp.chat_facts import derive_growth

    baseline = Fact("revenue", 100, "亿元", "2024-12-31", "annual", "consolidated",
                    "601288", "pdf", ("baseline",), "verified", source_category="local_pdf")
    current = Fact("revenue", 125, "亿元", "2025-12-31", "annual", "consolidated",
                   "601288", "pdf", ("current",), "verified", source_category="local_pdf")
    valid = derive_growth(current, baseline, relation="yoy")
    assert valid is not None
    forged = replace(valid, value=30, id="fact_forged")
    assert ClaimVerifier().verify("营收同比增长 30%", _scope(), [baseline, current, forged], (), (),
                                  answer_intent="financial_trend").status == "blocked"


def test_verifier_parses_percent_percentage_points_index_points_and_counts_separately():
    percent = Fact("revenue", 25, "百分比", "2025-12-31", "annual", "consolidated", "601288", "pdf", ("r1",), "verified", source_category="local_pdf")
    pp = Fact("roe", 0.5, "百分点", "2025-12-31", "annual", "consolidated", "601288", "pdf", ("r2",), "verified", source_category="local_pdf")
    points = Fact("index_close_delta", 30, "点", "2025-10-02", "daily", "index", "sh000001", "tool", ("m1",), "reference", "2025-10-02", source_category="market")
    count = Fact("limit_up_count", 12, "家", "2025-10-02", "daily", "market", "market", "mcp", ("m2",), "reference", "2025-10-02", source_category="mcp")
    verifier = ClaimVerifier()

    assert verifier.verify("营收增长 25％", _scope(), [percent], (), ()).status == "passed"
    assert verifier.verify("ROE提高 0.5 个百分点", _scope(), [pp], (), ()).status == "passed"
    assert verifier.verify("指数上涨 30 点，外部参考", Scope.whole_corpus(), [points], (), ()).status == "passed"
    assert verifier.verify("涨停 12 家，外部参考", Scope.whole_corpus(), [count], (), ()).status == "passed"
    assert verifier.verify("指数上涨 30 点", Scope.whole_corpus(), [percent], (), ()).status == "blocked"


def test_claim_entity_scope_must_match_fact_or_be_unambiguous():
    consolidated = Fact("net_profit", 100, "亿元", "2025-12-31", "annual", "consolidated",
                        "601288", "pdf", ("consolidated",), "verified", source_category="local_pdf")
    parent = Fact("net_profit", 100, "亿元", "2025-12-31", "annual", "parent",
                  "601288", "pdf", ("parent",), "verified", source_category="local_pdf")
    verifier = ClaimVerifier()

    assert verifier.verify("归母净利润为 100 亿元", _scope(), [consolidated], (), ()).status == "blocked"
    assert verifier.verify("净利润为 100 亿元", _scope(), [consolidated, parent], (), ()).status == "blocked"
    assert verifier.verify("合并净利润为 100 亿元", _scope(), [consolidated, parent], (), ()).status == "passed"


def test_parent_attributable_profit_is_distinct_from_parent_company_profit():
    attributed = Fact("parent_net_profit", 20, "亿元", "2025-12-31", "annual", "consolidated",
                      "601288", "pdf", ("attributed",), "verified", source_category="local_pdf")
    parent = Fact("net_profit", 30, "亿元", "2025-12-31", "annual", "parent",
                  "601288", "pdf", ("parent",), "verified", source_category="local_pdf")
    verifier = ClaimVerifier()
    assert verifier.verify("归母净利润为 20 亿元", _scope(), [attributed, parent], (), ()).status == "passed"
    assert verifier.verify("母公司净利润为 30 亿元", _scope(), [attributed, parent], (), ()).status == "passed"
    assert verifier.verify("归母净利润为 30 亿元", _scope(), [parent], (), ()).status == "blocked"


def test_total_revenue_cannot_support_operating_revenue_and_vice_versa():
    total = Fact("total_revenue", 120, "亿元", "2025-12-31", "annual", "consolidated",
                 "601288", "pdf", ("total",), "verified", source_category="local_pdf")
    operating = Fact("revenue", 100, "亿元", "2025-12-31", "annual", "consolidated",
                     "601288", "pdf", ("operating",), "verified", source_category="local_pdf")
    verifier = ClaimVerifier()
    assert verifier.verify("营业总收入为 120 亿元", _scope(), [total, operating], (), ()).status == "passed"
    assert verifier.verify("营业收入为 100 亿元", _scope(), [total, operating], (), ()).status == "passed"
    assert verifier.verify("营业收入为 120 亿元", _scope(), [total], (), ()).status == "blocked"
    assert verifier.verify("营业总收入为 100 亿元", _scope(), [operating], (), ()).status == "blocked"
    assert verifier.verify("营业收入和营业总收入合计为 120 亿元", _scope(), [total], (), ()).status == "blocked"


def test_combined_profit_clause_cannot_be_supported_by_attributed_profit_alone():
    attributed = Fact("parent_net_profit", 20, "亿元", "2025-12-31", "annual", "consolidated",
                      "601288", "pdf", ("attributed",), "verified", source_category="local_pdf")
    assert ClaimVerifier().verify("归母净利润和净利润合计为 20 亿元", _scope(), [attributed], (), ()).status == "blocked"


def test_verifier_requires_requested_period_and_financial_source_category():
    local = Fact("revenue", 100, "亿元", "2025-12-31", "annual", "consolidated", "601288", "pdf", ("pdf_2025",), "verified", source_category="local_pdf")
    earlier = Fact("revenue", 100, "亿元", "2024-12-31", "annual", "consolidated", "601288", "pdf", ("pdf_2024",), "verified", source_category="local_pdf")
    external = Fact("revenue", 100, "亿元", "2025-12-31", "annual", "consolidated", "601288", "tool", ("mcp_finance",), "reference", "2025-12-31", source_category="mcp")
    verifier = ClaimVerifier()

    assert verifier.verify("营收为 100 亿元", _scope(), [local, earlier], (), ()).status == "blocked"
    assert verifier.verify("营收为 100 亿元", _scope(), [local, earlier], (), (), requested_period="2025年").status == "passed"
    assert verifier.verify("营收为 100 亿元", _scope(), [local, earlier], (), (), requested_period="2024年至2025年").status == "blocked"
    assert verifier.verify("营收为 100 亿元", _scope(), [local], (), (), requested_period="2025-01-01至2025-12-31").status == "passed"
    assert verifier.verify("2024年营收为 100 亿元", _scope(), [local], (), (), requested_period="2025年").status == "blocked"
    blocked = verifier.verify("营收为 100 亿元", _scope(), [external], (), (), requested_period="2025年", answer_intent="financial_trend")
    legacy = verifier.verify("营收为 100 亿元", _scope(), [_fact(value=100)], (), (), requested_period="2025年", answer_intent="financial_trend")
    assert blocked.status == "blocked"
    assert legacy.status == "blocked"
    assert any(issue.code == "unsupported_numeric_claim" for issue in blocked.issues)


def test_rolling_market_window_matches_only_last_actual_trading_days():
    from datetime import date, timedelta
    from webapp.chat_time import MarketWindow

    start = date(2025, 10, 1)
    facts = [Fact("price", 10 + i, "元/股", (start + timedelta(days=i)).isoformat(),
                  "daily", "security", "601288", "tool", (f"bar:{i}",), "reference",
                  (start + timedelta(days=i)).isoformat(), source_category="market") for i in range(6)]
    window = MarketWindow("近五交易日", "rolling_trading_days", None, date(2025, 10, 6), 5)
    verifier = ClaimVerifier()

    assert verifier.verify("股价为 15 元/股，外部参考", _scope(), facts, (), (),
                           window=window, answer_intent="market_trend").status == "passed"
    assert verifier.verify("股价为 10 元/股，外部参考", _scope(), facts, (), (),
                           window=window, answer_intent="market_trend").status == "blocked"


def test_market_recap_verifier_binds_named_index_claim_to_its_source_symbol():
    from webapp.chat_models import Scope

    wrong_index = Fact("index_close", 3500, "点", "2026-10-09", "daily", "index", "sz399001",
                       "tool", ("index:sz399001",), "reference", "2026-10-09", source_category="market")
    report = ClaimVerifier().verify(
        "上证指数在2026-10-09收盘点位为 3500 点，外部参考。",
        Scope.whole_corpus(), [wrong_index], (), (), answer_intent="market_recap",
    )

    assert report.status == "blocked"
    assert any(issue.code == "unsupported_numeric_claim" for issue in report.issues)


def test_market_recap_allows_only_lineage_backed_previous_trading_day_fact_in_single_day_window():
    from datetime import date
    from webapp.chat_facts import derive_index_delta
    from webapp.chat_time import MarketWindow

    baseline = Fact("index_close", 3707.48, "点", "2026-10-15", "daily", "index", "sh000001",
                    "tool", ("index:previous",), "reference", "2026-10-16", source_category="market")
    current = Fact("index_close", 3716.28, "点", "2026-10-16", "daily", "index", "sh000001",
                   "tool", ("index:today",), "reference", "2026-10-16", source_category="market")
    delta = derive_index_delta(current, baseline)
    window = MarketWindow("今日", "explicit", date(2026, 10, 16), date(2026, 10, 16), None)
    verifier = ClaimVerifier()

    assert delta is not None and delta.value == 8.8
    assert verifier.verify("外部参考：上证指数 2026-10-15 收盘 3707.48点", Scope.whole_corpus(),
                           [baseline, current, delta], (), (), window=window,
                           answer_intent="market_recap").status == "passed"
    assert verifier.verify("外部参考：上证指数 2026-10-15 收盘 3707.48点", Scope.whole_corpus(),
                           [baseline, current], (), (), window=window,
                           answer_intent="market_recap").status == "blocked"


def test_market_recap_verifies_rounded_index_change_percentage_with_complete_lineage():
    from webapp.chat_facts import derive_index_change_pct

    baseline = Fact("index_close", 3707.48, "点", "2026-10-15", "daily", "index", "sh000001",
                    "tool", ("index:previous",), "reference", "2026-10-16", source_category="market")
    current = Fact("index_close", 3716.28, "点", "2026-10-16", "daily", "index", "sh000001",
                   "tool", ("index:today",), "reference", "2026-10-16", source_category="market")
    percent = derive_index_change_pct(current, baseline)
    verifier = ClaimVerifier()

    assert percent is not None and percent.value == 0.24
    assert verifier.verify("外部参考：上证指数涨跌幅为 +0.24%", Scope.whole_corpus(),
                           [baseline, current, percent], (), (), answer_intent="market_recap").status == "passed"
    assert verifier.verify("外部参考：上证指数涨跌幅为 +0.25%", Scope.whole_corpus(),
                           [baseline, current, percent], (), (), answer_intent="market_recap").status == "blocked"


def test_verifier_accepts_a_share_breadth_and_weighted_ratio_only_with_matching_market_facts():
    facts = [
        Fact("market_advancing_count", 3000, "家", "2026-10-15", "daily", "market", "ALL_A",
             "tool", ("snapshot:breadth",), "reference", "2026-10-15T15:00:00+08:00", source_category="market"),
        Fact("market_volume_ratio", 1.25, "倍", "2026-10-15", "daily", "market", "ALL_A",
             "tool", ("snapshot:ratio",), "reference", "2026-10-15T15:00:00+08:00", source_category="market"),
    ]

    valid = ClaimVerifier().verify(
        "上涨家数 3,000 家，全 A 加权量比 1.25 倍，外部参考。",
        Scope.whole_corpus(), facts, (), (), answer_intent="market_recap",
    )
    wrong = ClaimVerifier().verify(
        "上涨家数 3,001 家，全 A 加权量比 1.25 倍，外部参考。",
        Scope.whole_corpus(), facts, (), (), answer_intent="market_recap",
    )

    assert valid.status == "passed"
    assert wrong.status == "blocked"


def test_verifier_accepts_rounded_market_coverage_facts_and_sample_counts():
    facts = [
        Fact("market_security_sample_count", 5923, "只", "2026-10-16", "daily", "market", "ALL_A",
             "tool", ("snapshot:security",), "reference", "2026-10-16T15:00:00+08:00", source_category="market"),
        Fact("market_classified_security_count", 5568, "只", "2026-10-16", "daily", "market", "ALL_A",
             "tool", ("snapshot:classified",), "reference", "2026-10-16T15:00:00+08:00", source_category="market"),
        Fact("market_volume_sample_count", 5567, "只", "2026-10-16", "daily", "market", "ALL_A",
             "tool", ("snapshot:volume",), "reference", "2026-10-16T15:00:00+08:00", source_category="market"),
        Fact("market_turnover_sample_count", 5567, "只", "2026-10-16", "daily", "market", "ALL_A",
             "tool", ("snapshot:turnover",), "reference", "2026-10-16T15:00:00+08:00", source_category="market"),
        Fact("market_volume_ratio", 0.9812, "倍", "2026-10-16", "daily", "market", "ALL_A",
             "tool", ("snapshot:ratio",), "reference", "2026-10-16T15:00:00+08:00", source_category="market"),
        Fact("market_volume_ratio_coverage", 99.98, "百分比", "2026-10-16", "daily", "market", "ALL_A",
             "tool", ("snapshot:ratio-coverage",), "reference", "2026-10-16T15:00:00+08:00", source_category="market"),
    ]
    answer = ("证券样本 5923 只，已分类 5568 只，成交量样本 5567 只、成交额样本 5567 只；"
              "全 A 量比 0.9812 倍，量比样本覆盖 99.98%。外部参考。")

    report = ClaimVerifier().verify(answer, Scope.whole_corpus(), facts, (), (), answer_intent="market_recap")

    assert report.status == "passed"


def test_market_long_horizon_verifier_requires_the_selected_kline_grain():
    from datetime import date
    from webapp.chat_time import MarketWindow

    weekly = Fact("price", 10.5, "元/股", "2025-09-30", "weekly", "security", "601288",
                  "tool", ("weekly:2025-09-30",), "reference", "2025-09-30", source_category="market")
    daily = Fact("price", 10.5, "元/股", "2025-09-30", "daily", "security", "601288",
                 "tool", ("daily:2025-09-30",), "reference", "2025-09-30", source_category="market")
    window = MarketWindow("过去5年", "explicit", date(2020, 10, 1), date(2025, 10, 1), None)
    verifier = ClaimVerifier()
    answer = "股价为 10.5 元/股，外部参考。"

    assert verifier.verify(answer, _scope(), [weekly], (), (), window=window,
                           answer_intent="market_trend").status == "passed"
    assert verifier.verify(answer, _scope(), [daily], (), (), window=window,
                           answer_intent="market_trend").status == "blocked"


def test_market_trend_facts_must_match_requested_window_and_degradation_contract():
    from datetime import date
    from webapp.chat_time import MarketWindow

    inside = Fact("price", 10.5, "元/股", "2025-10-02", "daily", "security", "601288", "tool", ("kline:2025-10-02",), "reference", "2025-10-02", source_category="market")
    outside = Fact("price", 10.5, "元/股", "2025-10-08", "daily", "security", "601288", "tool", ("kline:2025-10-08",), "reference", "2025-10-08", source_category="market")
    window = MarketWindow("上周", "explicit", date(2025, 10, 1), date(2025, 10, 3), None)
    verifier = ClaimVerifier()

    assert verifier.verify("股价为 10.5 元/股，外部参考", _scope(), [inside], (), (), window=window, answer_intent="market_trend").status == "passed"
    answer = "股价为 10.5 元/股"
    report = verifier.verify(answer, _scope(), [outside], (), (), window=window, answer_intent="market_trend")
    assert report.status == "blocked"
    assert verifier.degrade_blocked(answer, _scope(), [outside], window=window, answer_intent="market_trend") == BLOCKED_ANSWER_NOTICE
