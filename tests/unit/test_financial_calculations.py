from dataclasses import replace
from decimal import Decimal
import pytest

from financial_report_fetcher.financial_calculations import derive_financial_ratios
from financial_report_fetcher.evidence.models import SourceLocator
from tests.unit.test_analysis_pipeline import _record


def _comparable_record(*args, **kwargs):
    return replace(_record(*args, **kwargs), period_basis="cumulative", period_start="2025-01-01", adjustment_state="adjusted")


def test_ratios_use_comparable_facts_and_keep_exact_evidence_ids():
    revenue = _comparable_record("revenue")
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("20"))
    cash = replace(_comparable_record("cash"), fact_name="operating_cash_flow", value=Decimal("30"))
    results = {item["metric"]: item for item in derive_financial_ratios([revenue, profit, cash])}
    assert results["net_profit_margin"]["value"] == "20"
    assert set(results["net_profit_margin"]["evidence_ids"]) == {revenue.stable_id, profit.stable_id}
    assert results["operating_cash_to_profit"]["value"] == "1.5"


def test_incompatible_scope_period_and_conflicting_values_never_calculate():
    revenue = _record("revenue")
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("20"))
    assert not derive_financial_ratios([revenue, replace(profit, period="2024-12-31")])
    assert not derive_financial_ratios([revenue, replace(profit, unit="亿元")])
    assert not derive_financial_ratios([revenue, profit, replace(profit, content_hash="other", value=Decimal("30"))])


@pytest.mark.parametrize("field", ["currency", "unit"])
@pytest.mark.parametrize("placeholder", ["unknown", " UNKNOWN ", "N/A", " "])
def test_placeholder_currency_or_unit_cannot_support_ratio(field, placeholder):
    revenue = replace(_comparable_record("revenue"), **{field: placeholder})
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("20"),
                     **{field: placeholder})
    assert derive_financial_ratios([revenue, profit]) == []


def test_zero_revenue_and_loss_denominator_are_not_turned_into_ratios():
    revenue = replace(_record("revenue"), value=Decimal("0"))
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("-20"))
    cash = replace(_record("cash"), fact_name="operating_cash_flow", value=Decimal("30"))
    assert not derive_financial_ratios([revenue, profit, cash])


def test_extreme_values_do_not_crash_analysis():
    revenue = replace(_record("revenue"), value=Decimal("1E-100"))
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("1E+100"))
    assert derive_financial_ratios([revenue, profit]) == []


def test_different_providers_or_tushare_report_types_do_not_mix():
    revenue = _record("revenue")
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("20"))
    assert derive_financial_ratios([revenue, replace(profit, source_locator=SourceLocator(provider="other"))]) == []
    revenue = replace(revenue, source_locator=SourceLocator(provider="tushare", record_id="income:600900.SH:20251231:1"))
    profit = replace(profit, source_locator=SourceLocator(provider="tushare", record_id="income:600900.SH:20251231:2"))
    assert derive_financial_ratios([revenue, profit]) == []


def test_single_quarter_ratio_exposes_its_period_basis():
    revenue = replace(_record("revenue"), source_locator=SourceLocator(
        provider="tushare", section="income", record_id="income:600900.SH:20251231:2"),
        period_basis="single_quarter", period_start="2025-10-01", adjustment_state="reported", content_hash="same-row")
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("20"),
                     source_locator=SourceLocator(provider="tushare", section="income", record_id="income:600900.SH:20251231:2"),
                     period_basis="single_quarter", period_start="2025-10-01", adjustment_state="reported", content_hash="same-row")
    assert derive_financial_ratios([revenue, profit])[0]["period_basis"] == "single_quarter"


def test_ratio_rejects_different_explicit_period_starts():
    revenue = replace(_record("revenue"), period_basis="cumulative", period_start="2025-01-01")
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("20"),
                     period_basis="cumulative", period_start="2025-07-01")
    assert not derive_financial_ratios([revenue, profit])


def test_ratio_rejects_period_metadata_in_conflict_with_source_type():
    source = SourceLocator(provider="tushare", section="income", record_id="income:600900.SH:20251231:2")
    revenue = replace(_record("revenue"), source_locator=source, period_basis="reported_period")
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("20"),
                     source_locator=source, period_basis="reported_period")
    assert not derive_financial_ratios([revenue, profit])


def test_flow_ratios_reject_instant_period_evidence():
    revenue = replace(_record("revenue"), period_basis="instant")
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("20"), period_basis="instant")
    cash = replace(_record("cash"), fact_name="operating_cash_flow", value=Decimal("30"), period_basis="instant")
    assert derive_financial_ratios([revenue, profit, cash]) == []


def test_unknown_duration_allows_same_income_row_but_not_cross_statement_ratio():
    income = SourceLocator(provider="tushare", section="income", record_id="income:600900.SH:20251231:1")
    cashflow = SourceLocator(provider="tushare", section="cashflow", record_id="cashflow:600900.SH:20251231:1")
    revenue = replace(_record("revenue"), source_locator=income, content_hash="same-income-row", period_basis="reported_period")
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("20"), source_locator=income,
                     content_hash="same-income-row", period_basis="reported_period")
    cash = replace(_record("cash"), fact_name="operating_cash_flow", value=Decimal("30"), source_locator=cashflow,
                   content_hash="different-cashflow-row", period_basis="reported_period")
    results = derive_financial_ratios([revenue, profit, cash])
    assert [item["metric"] for item in results] == ["net_profit_margin"]


def test_unknown_duration_from_other_providers_cannot_mix_unrelated_records():
    revenue = replace(_record("revenue"), source_locator=SourceLocator(provider="other", section="income", record_id="row-a"),
                      period_basis="unknown", content_hash="row-a")
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("20"),
                     source_locator=SourceLocator(provider="other", section="income", record_id="row-b"),
                     period_basis="unknown", content_hash="row-b")
    assert derive_financial_ratios([revenue, profit]) == []
    # 相同摘要也不能证明不同来源记录属于同一报表行。
    assert derive_financial_ratios([revenue, replace(profit, content_hash="row-a")]) == []


def test_known_equal_period_starts_allow_cross_statement_ratio():
    income = SourceLocator(provider="tushare", section="income", record_id="income:600900.SH:20251231:3")
    cashflow = SourceLocator(provider="tushare", section="cashflow", record_id="cashflow:600900.SH:20251231:3")
    profit = replace(_record("profit"), fact_name="net_profit", value=Decimal("20"), source_locator=income,
                     period_basis="single_quarter", period_start="2025-10-01", adjustment_state="adjusted")
    cash = replace(_record("cash"), fact_name="operating_cash_flow", value=Decimal("30"), source_locator=cashflow,
                   period_basis="single_quarter", period_start="2025-10-01", adjustment_state="adjusted")
    assert [item["metric"] for item in derive_financial_ratios([profit, cash])] == ["operating_cash_to_profit"]


def test_parent_profit_margin_is_separate_from_total_profit_margin():
    revenue = _comparable_record("revenue")
    profit = replace(_comparable_record("profit"), fact_name="net_profit", value=Decimal("20"))
    parent = replace(_comparable_record("parent"), fact_name="parent_net_profit", value=Decimal("15"))
    results = {row["metric"]: row for row in derive_financial_ratios([revenue, profit, parent])}
    assert results["net_profit_margin"]["value"] == "20"
    assert results["parent_net_profit_margin"]["value"] == "15"
    assert results["net_profit_margin"]["label"] == "净利率（全部净利润）"
    assert results["parent_net_profit_margin"]["label"] == "归母净利率"
    assert set(results["parent_net_profit_margin"]["evidence_ids"]) == {revenue.stable_id, parent.stable_id}


@pytest.mark.parametrize('adjustment', [None, 'reported'])
def test_unknown_adjustment_cannot_mix_unrelated_source_records(adjustment):
    revenue = replace(_comparable_record('rev'), adjustment_state=adjustment)
    profit = replace(_comparable_record('profit'), fact_name='net_profit', value=Decimal('20'), adjustment_state=adjustment)
    assert derive_financial_ratios([revenue,profit]) == []
    locator = SourceLocator(provider='fake',section='income',record_id='same-row')
    revenue = replace(revenue, source_locator=locator, content_hash='same')
    profit = replace(profit, source_locator=locator, content_hash='same')
    assert [item['metric'] for item in derive_financial_ratios([revenue,profit])] == ['net_profit_margin']
