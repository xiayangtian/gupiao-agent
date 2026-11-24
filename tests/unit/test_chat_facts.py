from webapp.chat_facts import FactNormalizer, detect_conflicts, facts_from_market_result
from webapp.chat_models import EvidenceArtifact, Fact, Scope, ToolArtifact


def _scope():
    return Scope.company_only("601288", "农业银行", ["601288:2026-06-30:semi_annual"])


def _pdf():
    return EvidenceArtifact.pdf("601288:2026-06-30:semi_annual", "abc.pdf", 40, "营业收入")


def test_extracts_bounded_akshare_market_summary_facts_with_source_identity():
    from webapp.source_runtime import SourceCoverage, SourceResult

    summary = {
        "status": "partial", "trade_date": "2026-10-15", "as_of": "2026-10-15T15:05:00+08:00", "snapshot_date_verified": True, "pool_totals_verified": True,
        "unique_security_rows": 5500, "classified_rows": 5400,
        "volume_sample_count": 5300, "turnover_sample_count": 5200,
        "volume_ratio_sample_count": 5000,
        "volume_ratio_active_rows": 5100, "volume_ratio_coverage": 5000 / 5100,
        "advancing_count": 3000, "declining_count": 2000, "unchanged_count": 500,
        "limit_up_count": 36, "limit_down_count": None,
        "total_turnover": 1_000_000.0, "total_volume": 2_000_000.0, "volume_ratio": 1.234567,
    }
    result = SourceResult(
        "source-1", "akshare", "a_share_market_snapshot", "market", "partial",
        as_of=summary["as_of"], payload=(summary,),
        coverage=SourceCoverage(returned_rows=1, data_window="2026-10-15"),
    )
    artifact = ToolArtifact(
        "akshare", "a_share_market_snapshot", as_of=summary["as_of"], status="partial",
        source_id="source-1",
    )

    facts = facts_from_market_result(result, artifact)

    assert {fact.metric for fact in facts} >= {
        "market_advancing_count", "market_declining_count", "market_unchanged_count",
        "market_limit_up_count", "market_total_turnover", "market_volume_ratio",
        "market_classified_security_count", "market_volume_sample_count",
        "market_turnover_sample_count",
    }
    assert not any(fact.metric == "market_limit_down_count" for fact in facts)
    assert {fact.metric: fact.value for fact in facts}["market_volume_ratio"] == 1.2346
    assert {fact.metric: fact.value for fact in facts}["market_volume_ratio_coverage"] == 98.04
    assert all(fact.company_code == "ALL_A" and fact.entity_scope == "market" for fact in facts)
    assert all(fact.source_category == "market" and fact.evidence_ids == ("source-1:a_share_market_snapshot",) for fact in facts)


def test_extracts_akshare_index_daily_bars_as_market_facts():
    from webapp.source_runtime import SourceCoverage, SourceResult

    result = SourceResult(
        "ak-index-1", "akshare", "a_share_index_kline", "market", "success",
        as_of="2026-10-16", payload=(
            {"date": "2026-10-15", "close": 3707.48, "symbol": "sh000001", "kline_period": "day"},
            {"date": "2026-10-16", "close": 3692.45, "symbol": "sh000001", "kline_period": "day"},
        ), coverage=SourceCoverage(returned_rows=2, data_window="2026-10-15至2026-10-16"),
    )
    artifact = ToolArtifact(
        "akshare", "a_share_index_kline", as_of="2026-10-16", status="success", source_id="ak-index-1",
    )

    facts = facts_from_market_result(result, artifact)

    assert [(fact.period, fact.value, fact.metric, fact.period_kind) for fact in facts] == [
        ("2026-10-15", 3707.48, "index_close", "daily"),
        ("2026-10-16", 3692.45, "index_close", "daily"),
    ]
    assert all(fact.company_code == "sh000001" and fact.source_category == "market" for fact in facts)
    assert all(fact.evidence_ids == (f"ak-index-1:sh000001:{fact.period}",) for fact in facts)


def test_extracts_baostock_index_daily_bars_as_market_facts():
    from webapp.source_runtime import SourceCoverage, SourceResult

    result = SourceResult(
        "bao-index-1", "baostock", "a_share_index_kline", "market", "success",
        as_of="2026-10-16", payload=(
            {"date": "2026-10-15", "close": 3707.48, "symbol": "sh000001", "kline_period": "day"},
            {"date": "2026-10-16", "close": 3692.45, "symbol": "sh000001", "kline_period": "day"},
        ), coverage=SourceCoverage(returned_rows=2, data_window="2026-10-15至2026-10-16"),
    )
    artifact = ToolArtifact(
        "baostock", "a_share_index_kline", as_of="2026-10-16", status="success", source_id="bao-index-1",
    )

    facts = facts_from_market_result(result, artifact)

    assert [(fact.period, fact.value, fact.metric, fact.period_kind) for fact in facts] == [
        ("2026-10-15", 3707.48, "index_close", "daily"),
        ("2026-10-16", 3692.45, "index_close", "daily"),
    ]
    assert all(fact.evidence_ids == (f"bao-index-1:sh000001:{fact.period}",) for fact in facts)


def test_baostock_single_day_without_previous_bar_does_not_derive_index_change():
    from webapp.chat_facts import derive_available_facts
    from webapp.source_runtime import SourceCoverage, SourceResult

    result = SourceResult(
        "bao-current-only", "baostock", "a_share_index_kline", "market", "success",
        as_of="2026-10-16", payload=(
            {"date": "2026-10-16", "close": 3692.45, "symbol": "sh000001", "kline_period": "day"},
        ), coverage=SourceCoverage(returned_rows=1, data_window="2026-10-16"),
    )
    artifact = ToolArtifact(
        "baostock", "a_share_index_kline", as_of="2026-10-16", status="success", source_id="bao-current-only",
    )

    facts = facts_from_market_result(result, artifact)

    assert len(facts) == 1 and facts[0].metric == "index_close"
    assert derive_available_facts(facts, index_delta=True) == ()


def test_normalizes_yuan_to_yi_without_losing_original_unit():
    fact = FactNormalizer().normalize({"metric": "revenue", "value": 410871000000, "unit": "元", "period": "2026-06-30", "period_kind": "semi_annual_cumulative", "entity_scope": "consolidated", "company_code": "601288", "evidence_ids": ["pdf_p40"]}, _pdf(), _scope())
    assert fact is not None
    assert fact.value == 4108.71
    assert fact.unit == "亿元"
    assert fact.original_value == 410871000000
    assert fact.verification == "verified"


def test_rejects_comparison_between_single_quarter_and_half_year_cumulative():
    normalizer = FactNormalizer()
    raw = {"metric": "revenue", "value": 100, "unit": "亿元", "entity_scope": "consolidated", "company_code": "601288", "evidence_ids": ["pdf_p1"]}
    quarter_pdf = EvidenceArtifact.pdf("601288:2026-03-31:quarterly", "abc.pdf", 40, "营业收入")
    comparable_scope = Scope.company_only("601288", "农业银行", [
        "601288:2026-03-31:quarterly", "601288:2026-06-30:semi_annual",
    ])
    quarter = normalizer.normalize(raw | {"period": "2026-03-31", "period_kind": "quarterly_cumulative"}, quarter_pdf, comparable_scope)
    half = normalizer.normalize(raw | {"period": "2026-06-30", "period_kind": "semi_annual_cumulative"}, _pdf(), comparable_scope)
    assert quarter is not None and half is not None
    assert normalizer.comparable(quarter, half) is False


def test_same_metric_same_scope_different_values_create_conflict():
    normalizer = FactNormalizer()
    raw = {"metric": "revenue", "unit": "亿元", "period": "2026-06-30", "period_kind": "semi_annual_cumulative", "entity_scope": "consolidated", "company_code": "601288", "evidence_ids": ["pdf_p1"]}
    pdf = normalizer.normalize(raw | {"value": 100}, _pdf(), _scope())
    tool = ToolArtifact("market", "get_quote", as_of="2026-09-15T12:00:00", status="success")
    external = normalizer.normalize(raw | {"value": 120, "evidence_ids": ["tool:market:get_quote"], "provider": "market", "as_of": tool.as_of}, tool, _scope())
    assert pdf is not None and external is not None
    conflicts = detect_conflicts([pdf, external])
    assert conflicts[0].reason == "同指标同期间同口径数值不一致"
    assert external.verification == "reference"


def test_rejects_incomplete_or_web_numeric_fact():
    normalizer = FactNormalizer()
    web = EvidenceArtifact.web("https://example.test/a", "news", "100亿元", fetched_at="2026-09-15T12:00:00")
    raw = {"metric": "revenue", "value": 100, "unit": "亿元", "period": "2026-06-30", "period_kind": "semi_annual_cumulative", "entity_scope": "consolidated", "company_code": "601288", "evidence_ids": ["web:a"]}
    assert normalizer.normalize(raw, web, _scope()) is None


def test_extracts_pdf_facts_only_from_literal_in_scope_metric_and_page_evidence():
    artifact = EvidenceArtifact.pdf(
        "601288:2025-06-30:semi_annual", "report.pdf", 40,
        "营业收入 4,108.71 亿元，归母净利润 1,234.5 万元。",
    )
    scope = Scope.company_only("601288", "农业银行", ["601288:2025-06-30:semi_annual"])

    facts = FactNormalizer().facts_from_pdf_evidence(artifact, scope)

    assert len(facts) == 2
    assert facts[0].metric == "revenue"
    assert facts[0].value == 4108.71
    assert facts[0].source_category == "local_pdf"
    assert facts[0].evidence_ids[0] == "601288:2025-06-30:semi_annual#p40"
    assert facts[1].metric == "parent_net_profit"
    assert facts[1].entity_scope == "unknown"
    assert FactNormalizer().facts_from_pdf_evidence(artifact, Scope.company_only("600900", "长江电力", ())) == ()
    missing = EvidenceArtifact.pdf(
        "601288:2025-06-30:semi_annual", "report.pdf", 40,
        "营业收入 4,108.71 亿元", availability="missing_file",
    )
    assert FactNormalizer().facts_from_pdf_evidence(missing, scope) == ()


def test_pdf_profit_attribution_is_distinct_from_statement_entity():
    artifact = EvidenceArtifact.pdf(
        "601288:2025-06-30:semi_annual", "report.pdf", 40,
        "合并归母净利润 20 亿元。合并净利润 50 亿元。母公司净利润 30 亿元。",
    )
    scope = Scope.company_only("601288", "农业银行", [artifact.report_id])
    facts = FactNormalizer().facts_from_pdf_evidence(artifact, scope)
    assert [(item.metric, item.entity_scope, item.value) for item in facts] == [
        ("parent_net_profit", "consolidated", 20), ("net_profit", "consolidated", 50),
        ("net_profit", "parent", 30),
    ]


def test_profit_attributable_to_listed_company_is_not_total_profit():
    artifact = EvidenceArtifact.pdf("601288:2025-06-30:semi_annual", "report.pdf", 40,
                                    "归属于上市公司股东的净利润 20 亿元。")
    scope = Scope.company_only("601288", "农业银行", [artifact.report_id])
    fact, = FactNormalizer().facts_from_pdf_evidence(artifact, scope)
    assert (fact.metric, fact.entity_scope) == ("parent_net_profit", "unknown")


def test_ambiguous_combined_profit_clause_is_not_assigned_to_either_metric():
    artifact = EvidenceArtifact.pdf("601288:2025-06-30:semi_annual", "report.pdf", 40,
                                    "归母净利润和净利润合计为 120 亿元。")
    scope = Scope.company_only("601288", "农业银行", [artifact.report_id])
    assert FactNormalizer().facts_from_pdf_evidence(artifact, scope) == ()


def test_pdf_total_revenue_and_operating_revenue_remain_separate():
    artifact = EvidenceArtifact.pdf("601288:2025-06-30:semi_annual", "report.pdf", 40,
                                    "合并营业总收入 120 亿元。合并营业收入 100 亿元。")
    scope = Scope.company_only("601288", "农业银行", [artifact.report_id])
    facts = FactNormalizer().facts_from_pdf_evidence(artifact, scope)
    assert [(fact.metric, fact.value) for fact in facts] == [("total_revenue", 120), ("revenue", 100)]


def test_ambiguous_combined_revenue_clause_is_not_assigned_to_either_metric():
    artifact = EvidenceArtifact.pdf("601288:2025-06-30:semi_annual", "report.pdf", 40,
                                    "营业收入和营业总收入合计为 120 亿元。")
    scope = Scope.company_only("601288", "农业银行", [artifact.report_id])
    assert FactNormalizer().facts_from_pdf_evidence(artifact, scope) == ()


def test_pdf_numeric_extraction_preserves_unicode_minus_sign():
    for sign in ("-", "−", "－"):
        artifact = EvidenceArtifact.pdf(
            "601288:2025-06-30:semi_annual", "synthetic.pdf", 4,
            f"归母净利润 {sign}1,234.5 万元。经营现金流 {sign}20 亿元。毛利率 {sign}2.5%。",
        )
        scope = Scope.company_only("601288", "农业银行", [artifact.report_id])

        facts = FactNormalizer().facts_from_pdf_evidence(artifact, scope)

        assert len(facts) == 3
        assert [fact.original_value for fact in facts] == [-1234.5, -20, -2.5]
        assert all(fact.value < 0 for fact in facts)


def test_quarterly_pdf_snippet_is_not_assumed_to_be_single_quarter():
    artifact = EvidenceArtifact.pdf(
        "601288:2025-09-30:quarterly", "q3.pdf", 4, "营业收入 100 亿元",
    )
    scope = Scope.company_only("601288", "农业银行", [artifact.report_id])

    facts = FactNormalizer().facts_from_pdf_evidence(artifact, scope)

    assert len(facts) == 1
    assert facts[0].period_kind == "quarterly_cumulative"
    assert FactNormalizer().normalize({
        "metric": "revenue", "value": 100, "unit": "亿元", "period": "2025-09-30",
        "period_kind": "single_quarter", "entity_scope": "unknown", "company_code": "601288",
        "evidence_ids": ["untrusted"],
    }, artifact, scope) is None


def test_normalizes_percentage_units_without_converting_to_percentage_points():
    raw = {"metric": "revenue_growth", "value": 2.5, "unit": "%", "period": "2026-06-30",
           "period_kind": "semi_annual_cumulative", "entity_scope": "consolidated", "company_code": "601288",
           "evidence_ids": ["r#p1"]}
    fact = FactNormalizer().normalize(raw, _pdf(), _scope())

    assert fact is not None
    assert fact.value == 2.5
    assert fact.unit == "百分比"
    assert fact.original_unit == "%"
    assert fact.source_category == "local_pdf"


def _fact(metric, value, period, *, unit="亿元", category="local_pdf", code="601288", period_kind="annual"):
    return Fact(
        metric, value, unit, period, period_kind, "consolidated", code, "pdf" if category == "local_pdf" else "tool",
        (f"{category}:{period}:{metric}",), "verified", "2025-12-31T00:00:00+08:00" if category != "local_pdf" else "",
        source_category=category,
    )


def test_derive_yoy_growth_with_traceable_inputs():
    from webapp.chat_facts import derive_growth

    baseline = _fact("revenue", 100, "2024-12-31")
    current = _fact("revenue", 125, "2025-12-31")

    derived = derive_growth(current, baseline, relation="yoy")

    assert derived is not None
    assert derived.value == 25
    assert derived.unit == "百分比"
    assert derived.derived_from_ids == (current.id, baseline.id)
    assert set(derived.evidence_ids) == set(current.evidence_ids + baseline.evidence_ids)
    assert derived.formula


def test_derive_percentage_point_and_index_deltas_with_distinct_units():
    from webapp.chat_facts import derive_index_delta, derive_percentage_point_delta

    previous_ratio = _fact("roe", 2.5, "2024-12-31", unit="百分比")
    current_ratio = _fact("roe", 3.0, "2025-12-31", unit="百分比")
    old_index = _fact("index_close", 3000, "2025-10-01", unit="点", category="market", code="sh000001", period_kind="daily")
    new_index = _fact("index_close", 3030, "2025-10-02", unit="点", category="market", code="sh000001", period_kind="daily")

    assert derive_percentage_point_delta(current_ratio, previous_ratio).value == 0.5
    assert derive_percentage_point_delta(current_ratio, previous_ratio).unit == "百分点"
    assert derive_index_delta(new_index, old_index).value == 30
    assert derive_index_delta(new_index, old_index).unit == "点"


def test_yoy_accepts_same_quarter_and_qoq_accepts_only_adjacent_quarters():
    from webapp.chat_facts import derive_growth

    q1_last_year = _fact("revenue", 100, "2024-03-31", period_kind="single_quarter")
    q1_this_year = _fact("revenue", 125, "2025-03-31", period_kind="single_quarter")
    q2_this_year = _fact("revenue", 150, "2025-06-30", period_kind="single_quarter")
    q3_this_year = _fact("revenue", 200, "2025-09-30", period_kind="single_quarter")

    assert derive_growth(q1_this_year, q1_last_year, relation="yoy").value == 25
    assert derive_growth(q2_this_year, q1_this_year, relation="qoq").value == 20
    assert derive_growth(q3_this_year, q1_this_year, relation="qoq") is None


def test_derivations_reject_zero_base_incompatible_sources_units_entities_and_periods():
    from webapp.chat_facts import derive_growth, derive_index_delta, derive_percentage_point_delta

    current = _fact("revenue", 125, "2025-12-31")
    zero = _fact("revenue", 0, "2024-12-31")
    other_source = _fact("revenue", 100, "2024-12-31", category="mcp")
    other_company = _fact("revenue", 100, "2024-12-31", code="600900")
    other_unit = _fact("revenue", 100, "2024-12-31", unit="元")
    incompatible = _fact("revenue", 100, "2024-09-30", period_kind="quarterly")

    assert derive_growth(current, zero, relation="yoy") is None
    assert derive_growth(zero, zero, relation="yoy") is None
    assert derive_growth(current, other_source, relation="yoy") is None
    assert derive_growth(current, other_company, relation="yoy") is None
    assert derive_growth(current, other_unit, relation="yoy") is None
    assert derive_growth(current, incompatible, relation="yoy") is None
    assert derive_percentage_point_delta(current, other_unit) is None
    assert derive_index_delta(current, incompatible) is None


def test_financial_growth_rejects_unknown_entity_and_period_basis():
    from dataclasses import replace
    from webapp.chat_facts import derive_growth

    previous = _fact("revenue", 100, "2024-12-31")
    current = _fact("revenue", 125, "2025-12-31")
    for field in ("entity_scope", "period_kind", "unit"):
        assert derive_growth(replace(current, **{field: "unknown"}),
                             replace(previous, **{field: "unknown"}), relation="yoy") is None


def test_derive_available_facts_only_emits_requested_financial_or_index_comparisons():
    from webapp.chat_facts import derive_available_facts

    baseline = _fact("revenue", 100, "2024-12-31")
    current = _fact("revenue", 125, "2025-12-31")
    old_index = _fact("index_close", 3000, "2025-10-01", unit="点", category="market", code="sh000001", period_kind="daily")
    new_index = _fact("index_close", 3030, "2025-10-02", unit="点", category="market", code="sh000001", period_kind="daily")

    assert derive_available_facts([baseline, current]) == ()
    yoy = derive_available_facts([baseline, current], relations=("yoy",))
    index = derive_available_facts([old_index, new_index], index_delta=True)
    assert len(yoy) == 1 and yoy[0].value == 25 and yoy[0].derived_from_ids
    assert {(fact.metric, fact.unit, fact.value) for fact in index} == {
        ("index_close_delta", "点", 30), ("index_close_pct_change", "百分比", 1.0),
    }


def test_derived_comparisons_do_not_choose_arbitrarily_between_conflicting_facts():
    from dataclasses import replace
    from webapp.chat_facts import derive_available_facts

    old = _fact("revenue", 100, "2024-12-31")
    current = _fact("revenue", 125, "2025-12-31")
    conflicting = replace(current, value=135, id="fact_conflicting")
    for ordered in ([old, current, conflicting], [old, conflicting, current]):
        assert derive_available_facts(ordered, relations=("yoy",)) == ()
    other_source = _fact("revenue", 135, "2025-12-31", category="mcp")
    assert derive_available_facts([old, current, other_source], relations=("yoy",)) == ()

    index_old = _fact("index_close", 3000, "2025-10-01", unit="点", category="market", code="sh000001", period_kind="daily")
    index_new = _fact("index_close", 3030, "2025-10-02", unit="点", category="market", code="sh000001", period_kind="daily")
    index_conflict = replace(index_new, value=2900, id="fact_conflicting_index")
    assert derive_available_facts([index_old, index_new, index_conflict], index_delta=True) == ()


def test_market_index_comparison_cannot_mix_distinct_source_snapshots():
    from dataclasses import replace
    from webapp.chat_facts import derive_available_facts

    old = replace(_fact("index_close", 3000, "2025-10-01", unit="点", category="market", code="sh000001", period_kind="daily"),
                  evidence_ids=("source-1:sh000001:2025-10-01",))
    new = replace(_fact("index_close", 3030, "2025-10-02", unit="点", category="market", code="sh000001", period_kind="daily"),
                  evidence_ids=("source-2:sh000001:2025-10-02",))
    assert derive_available_facts([old, new], index_delta=True) == ()


def test_matching_market_source_is_retained_when_another_source_appears_first():
    from dataclasses import replace
    from webapp.chat_facts import derive_available_facts

    old = replace(_fact("index_close", 3000, "2025-10-01", unit="点", category="market", code="sh000001", period_kind="daily"),
                  evidence_ids=("source-1:sh000001:2025-10-01",))
    current = replace(_fact("index_close", 3030, "2025-10-02", unit="点", category="market", code="sh000001", period_kind="daily"),
                      evidence_ids=("source-1:sh000001:2025-10-02",))
    other = replace(current, id="fact_other", evidence_ids=("source-2:sh000001:2025-10-02",))
    results = derive_available_facts([old, other, current], index_delta=True)
    assert {fact.metric for fact in results} == {"index_close_delta", "index_close_pct_change"}
    assert all("source-2:sh000001:2025-10-02" not in fact.evidence_ids for fact in results)


def test_tencent_kline_rows_become_market_facts_only_with_bounded_dated_payload():
    from webapp.chat_facts import facts_from_market_result
    from webapp.source_runtime import SourceCoverage, SourceResult

    result = SourceResult(
        "source-7", "tencent", "kline", "market", "success", as_of="2025-10-02",
        payload=({"symbol": "600900", "date": "2025-10-02", "close": 10.5},
                 {"symbol": "600900", "date": "missing", "close": 11.0}),
        coverage=SourceCoverage(data_window="2025-10-02"),
    )
    artifact = ToolArtifact("tencent", "kline", as_of="2025-10-02", status="success", source_id="source-7")

    facts = facts_from_market_result(result, artifact)

    assert len(facts) == 1
    assert facts[0].source_category == "market"
    assert facts[0].metric == "price"
    assert facts[0].period == "2025-10-02"
    assert facts[0].evidence_ids
    assert facts_from_market_result(result, ToolArtifact("mcp", "kline", as_of="2025-10-02", status="success")) == ()


def test_tencent_weekly_and_monthly_kline_rows_keep_their_sampling_granularity():
    from webapp.chat_facts import facts_from_market_result
    from webapp.source_runtime import SourceCoverage, SourceResult

    for granularity, expected in (("week", "weekly"), ("month", "monthly")):
        result = SourceResult(
            f"source-{granularity}", "tencent", "kline", "market", "success", as_of="2025-10-02",
            payload=({"symbol": "600900", "date": "2025-10-02", "close": 10.5,
                      "kline_period": granularity},),
            coverage=SourceCoverage(data_window="2025-10-02"),
        )
        artifact = ToolArtifact("tencent", "kline", as_of="2025-10-02", status="success",
                                source_id=f"source-{granularity}")
        facts = facts_from_market_result(result, artifact)
        assert len(facts) == 1
        assert facts[0].period_kind == expected


def test_tencent_quote_rows_become_point_in_time_facts_bound_to_requested_security():
    from webapp.source_runtime import SourceCoverage, SourceResult

    row = {
        "symbol": "sh600690", "code": "600690", "name": "海尔智家",
        "price": 20.11, "prev_close": 20.76, "change": -0.65, "change_pct": -3.13,
        "time": "2026-10-20 16:14:52",
    }
    result = SourceResult(
        "quote-source", "tencent", "quote", "market", "success",
        as_of="2026-10-20 16:14:52", payload=(row,),
        coverage=SourceCoverage(returned_rows=1, data_window="2026-10-20"),
        request_context={"symbol": "600690"},
    )
    artifact = ToolArtifact(
        "tencent", "quote", as_of=result.as_of, status="success", source_id=result.call_id,
    )

    facts = facts_from_market_result(result, artifact)

    assert {fact.metric: (fact.value, fact.unit) for fact in facts} == {
        "price": (20.11, "元/股"),
        "previous_close": (20.76, "元/股"),
        "price_change": (-0.65, "元/股"),
        "price_change_pct": (-3.13, "百分比"),
    }
    assert all(fact.period == "2026-10-20" and fact.period_kind == "point_in_time" for fact in facts)
    assert all(fact.company_code == "600690" and fact.entity_scope == "security" for fact in facts)
    assert all(fact.source_category == "market" and fact.as_of == result.as_of for fact in facts)
    assert all(fact.evidence_ids == (f"quote-source:600690:2026-10-20:{fact.metric}",) for fact in facts)


def test_tencent_quote_rejects_foreign_security_and_source_identity_mismatch():
    from webapp.source_runtime import SourceCoverage, SourceResult

    result = SourceResult(
        "quote-source", "tencent", "quote", "market", "success",
        as_of="2026-10-20 16:14:52",
        payload=({"symbol": "sh600691", "code": "600691", "price": 20.11,
                  "prev_close": 20.76, "change": -0.65, "change_pct": -3.13,
                  "time": "2026-10-20 16:14:52"},),
        coverage=SourceCoverage(returned_rows=1, data_window="2026-10-20"),
        request_context={"symbol": "600690"},
    )
    artifact = ToolArtifact(
        "tencent", "quote", as_of=result.as_of, status="success", source_id=result.call_id,
    )

    assert facts_from_market_result(result, artifact) == ()
    assert facts_from_market_result(result, ToolArtifact(
        "tencent", "quote", as_of=result.as_of, status="success", source_id="other-source",
    )) == ()
    inconsistent_context = SourceResult(
        "quote-source", "tencent", "quote", "market", "success", as_of=result.as_of,
        payload=result.payload, coverage=result.coverage,
        request_context={"symbol": "600690", "code": "600691"},
    )
    assert facts_from_market_result(inconsistent_context, artifact) == ()


def test_tencent_quote_rejects_wrong_timestamp_and_missing_requested_identity():
    from webapp.source_runtime import SourceCoverage, SourceResult

    row = {"symbol": "sh600690", "code": "600690", "price": 20.11,
           "time": "2026-10-19 16:14:52"}
    artifact = ToolArtifact(
        "tencent", "quote", as_of="2026-10-20 16:14:52", status="success", source_id="quote-source",
    )
    wrong_day = SourceResult(
        "quote-source", "tencent", "quote", "market", "success",
        as_of="2026-10-20 16:14:52", payload=(row,),
        coverage=SourceCoverage(returned_rows=1, data_window="2026-10-19"),
        request_context={"symbol": "600690"},
    )
    no_frozen_identity = SourceResult(
        "quote-source", "tencent", "quote", "market", "success",
        as_of="2026-10-20 16:14:52",
        payload=({**row, "time": "2026-10-20 16:14:52"},),
        coverage=SourceCoverage(returned_rows=1, data_window="2026-10-20"),
    )

    assert facts_from_market_result(wrong_day, artifact) == ()
    assert facts_from_market_result(no_frozen_identity, artifact) == ()


def test_tencent_quote_skips_boolean_and_non_finite_numeric_cells():
    from webapp.source_runtime import SourceCoverage, SourceResult

    result = SourceResult(
        "quote-source", "tencent", "quote", "market", "success",
        as_of="2026-10-20 16:14:52",
        payload=({"symbol": "sh600690", "code": "600690", "price": True,
                  "prev_close": 20.76, "change": float("nan"), "change_pct": float("inf"),
                  "time": "2026-10-20 16:14:52"},),
        coverage=SourceCoverage(returned_rows=1, data_window="2026-10-20"),
        request_context={"symbol": "600690"},
    )
    artifact = ToolArtifact(
        "tencent", "quote", as_of=result.as_of, status="success", source_id=result.call_id,
    )

    facts = facts_from_market_result(result, artifact)

    assert [(fact.metric, fact.value, fact.unit) for fact in facts] == [
        ("previous_close", 20.76, "元/股"),
    ]
    extreme = SourceResult(
        "quote-source-2", "tencent", "quote", "market", "success",
        as_of="2026-10-20 16:14:52",
        payload=({"symbol": "sh600690", "code": "600690", "price": 20.11,
                  "change_pct": 1001, "time": "2026-10-20 16:14:52"},),
        coverage=SourceCoverage(returned_rows=1, data_window="2026-10-20"),
        request_context={"symbol": "600690"},
    )
    extreme_facts = facts_from_market_result(extreme, ToolArtifact(
        "tencent", "quote", as_of=extreme.as_of, status="success", source_id=extreme.call_id,
    ))
    assert [(fact.metric, fact.value) for fact in extreme_facts] == [("price", 20.11)]


def test_unverified_snapshot_date_does_not_become_daily_breadth_facts():
    from webapp.source_runtime import SourceCoverage, SourceResult
    summary = {'status':'partial', 'trade_date':'2026-10-15', 'as_of':'2026-10-15T15:05:00+08:00',
               'snapshot_date_verified':False, 'pool_totals_verified':True, 'advancing_count':3000, 'total_turnover':1000000,
               'limit_up_count':36, 'limit_down_count':3}
    result = SourceResult('source-1','akshare','a_share_market_snapshot','market','partial',
                          as_of=summary['as_of'],payload=(summary,),coverage=SourceCoverage(returned_rows=1))
    artifact = ToolArtifact('akshare','a_share_market_snapshot',as_of=summary['as_of'],status='partial',source_id='source-1')
    metrics = {fact.metric for fact in facts_from_market_result(result, artifact)}
    assert 'market_advancing_count' not in metrics
    assert 'market_total_turnover' not in metrics
    assert metrics == {'market_limit_up_count','market_limit_down_count'}


def test_old_snapshot_without_date_verification_does_not_supply_breadth():
    from webapp.source_runtime import SourceCoverage, SourceResult
    summary = {'trade_date':'2026-10-15', 'as_of':'2026-10-15T15:05:00+08:00', 'advancing_count':3000}
    result = SourceResult('source-1','akshare','a_share_market_snapshot','market','partial',
                          as_of=summary['as_of'],payload=(summary,),coverage=SourceCoverage(returned_rows=1))
    artifact = ToolArtifact('akshare','a_share_market_snapshot',as_of=summary['as_of'],status='partial',source_id='source-1')
    assert facts_from_market_result(result, artifact) == ()


def test_pool_sample_without_verified_total_is_not_market_total_fact():
    from webapp.source_runtime import SourceCoverage, SourceResult
    summary = {'status':'partial','trade_date':'2026-10-15','as_of':'2026-10-15T15:05:00+08:00',
               'snapshot_date_verified':False,'limit_up_count':36,'limit_down_count':3,
               'pool_totals_verified':False}
    result=SourceResult('source-1','akshare','a_share_market_snapshot','market','partial',
                        as_of=summary['as_of'],payload=(summary,),coverage=SourceCoverage(returned_rows=1))
    artifact=ToolArtifact('akshare','a_share_market_snapshot',as_of=summary['as_of'],status='partial',source_id='source-1')
    assert facts_from_market_result(result,artifact) == ()


def test_only_individually_verified_pool_total_becomes_fact():
    from webapp.source_runtime import SourceCoverage, SourceResult
    summary={'status':'partial','trade_date':'2026-10-15','as_of':'2026-10-15T15:05:00+08:00',
             'snapshot_date_verified':False,'pool_totals_verified':False,'pool_up_total_verified':True,
             'pool_down_total_verified':False,'limit_up_count':36,'limit_down_count':3}
    result=SourceResult('source-1','akshare','a_share_market_snapshot','market','partial',
                        as_of=summary['as_of'],payload=(summary,),coverage=SourceCoverage(returned_rows=1))
    artifact=ToolArtifact('akshare','a_share_market_snapshot',as_of=summary['as_of'],status='partial',source_id='source-1')
    assert {fact.metric for fact in facts_from_market_result(result,artifact)} == {'market_limit_up_count'}
