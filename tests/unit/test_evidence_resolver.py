"""统一证据去重、交叉验证和冲突测试。"""

from dataclasses import replace
from decimal import Decimal
import pytest

from financial_report_fetcher.evidence.models import (
    EntityScope,
    EvidenceRecord,
    SourceLocator,
    SourceType,
    VerificationState,
)
from financial_report_fetcher.evidence.resolver import EvidenceResolver, period_basis_for_record, values_match


def _record(
    value: str,
    *,
    provider: str = "akshare",
    scope: EntityScope = EntityScope.CONSOLIDATED,
    fact_name: str = "revenue",
) -> EvidenceRecord:
    return EvidenceRecord(
        report_id="600900:2025-12-31:annual",
        entity_scope=scope,
        fact_name=fact_name,
        value=Decimal(value),
        unit="yuan",
        currency="CNY",
        adjustment_state="adjusted",
        period="2025-12-31",
        source_type=SourceType.STRUCTURED,
        source_locator=SourceLocator(provider=provider, record_id=f"{provider}:{fact_name}"),
        extraction_confidence=0.95,
        verification_state=VerificationState.SINGLE_SOURCE,
        content_hash=f"{provider}-{value}-{scope.value}",
        parser_version=f"{provider}-v1",
    )


def test_matching_independent_sources_become_verified():
    """容差内的独立来源才能把同主体事实升级为 verified。"""
    result = EvidenceResolver(relative_tolerance=Decimal("0.001")).resolve([
        replace(_record("1000000", provider="akshare"), period_basis="cumulative", period_start="2025-01-01"),
        replace(_record("1000500", provider="other"), period_basis="cumulative", period_start="2025-01-01"),
    ])

    assert {record.verification_state for record in result.records} == {
        VerificationState.VERIFIED
    }
    assert result.conflicts == ()


@pytest.mark.parametrize("missing", ["currency", "adjustment_state"])
@pytest.mark.parametrize("second_value", ["100", "120"])
def test_missing_scope_metadata_does_not_validate_or_conflict_independent_sources(missing, second_value):
    records = [
        replace(_record(value, provider=provider), period_basis="cumulative",
                period_start="2025-01-01", **{missing: None})
        for value, provider in [("100", "akshare"), (second_value, "other")]
    ]
    result = EvidenceResolver().resolve(records)
    assert not result.conflicts
    assert all(record.verification_state is VerificationState.SINGLE_SOURCE for record in result.records)


def test_missing_metadata_does_not_hide_conflict_in_same_source_record():
    first = replace(_record("100"), adjustment_state=None)
    second = replace(_record("120"), adjustment_state=None)
    result = EvidenceResolver().resolve([first, second])
    assert len(result.conflicts) == 1


@pytest.mark.parametrize("second_value", ["100", "120"])
def test_generic_reported_label_does_not_prove_same_adjustment_state(second_value):
    records = [
        replace(_record(value, provider=provider), period_basis="cumulative",
                period_start="2025-01-01", adjustment_state="reported")
        for value, provider in [("100", "akshare"), (second_value, "other")]
    ]
    result = EvidenceResolver().resolve(records)
    assert not result.conflicts
    assert all(record.verification_state is VerificationState.SINGLE_SOURCE for record in result.records)


@pytest.mark.parametrize("field", ["currency", "unit"])
@pytest.mark.parametrize("placeholder", ["unknown", " UNKNOWN ", "N/A", " "])
@pytest.mark.parametrize("other_value", ["100", "120"])
def test_placeholder_unit_or_currency_cannot_cross_verify(field, placeholder, other_value):
    records = [replace(_record(value, provider=provider), period_basis="cumulative",
                       period_start="2025-01-01", **{field: placeholder})
               for provider, value in (("akshare", "100"), ("other", other_value))]
    result = EvidenceResolver().resolve(records)
    assert not result.conflicts
    assert all(record.verification_state is VerificationState.SINGLE_SOURCE for record in result.records)


def test_unknown_periods_are_not_cross_verified_or_compared():
    result = EvidenceResolver().resolve([_record("100", provider="akshare"), _record("120", provider="other")])
    assert not result.conflicts
    assert all(record.verification_state is VerificationState.SINGLE_SOURCE for record in result.records)


def test_reported_period_without_start_is_not_cross_verified():
    first = replace(_record("100", provider="akshare"), period_basis="reported_period")
    second = replace(_record("100", provider="other"), period_basis="reported_period")
    result = EvidenceResolver().resolve([first, second])
    assert all(record.verification_state is VerificationState.SINGLE_SOURCE for record in result.records)


@pytest.mark.parametrize("invalid", ["NaN", "Infinity", "-Infinity"])
def test_nonfinite_evidence_is_conflicted_without_blocking_other_facts(invalid):
    bad = _record(invalid, provider="akshare")
    good = _record("100", provider="tushare")
    other = _record("50", provider="akshare", fact_name="net_profit")
    result = EvidenceResolver().resolve([bad, good, other])
    assert len(result.conflicts) == 1
    assert all(record.verification_state is VerificationState.CONFLICT for record in result.records if record.fact_name == "revenue")
    assert next(record for record in result.records if record.fact_name == "net_profit").verification_state is VerificationState.SINGLE_SOURCE


@pytest.mark.parametrize("invalid", ["NaN", "Infinity", "-Infinity"])
def test_nonfinite_tolerances_are_rejected(invalid):
    with pytest.raises(ValueError):
        EvidenceResolver(relative_tolerance=Decimal(invalid))
    with pytest.raises(ValueError):
        values_match(Decimal("1"), Decimal("2"), Decimal("0.1"), Decimal(invalid))


def test_extreme_finite_values_do_not_crash_or_falsely_match():
    huge = Decimal("1e999999999")
    assert not values_match(huge, Decimal("1"), Decimal("0.001"))
    assert values_match(huge, huge, Decimal("0.001"))
    first = replace(_record("1e999999999", provider="akshare"), period_basis="cumulative", period_start="2025-01-01")
    second = replace(_record("1", provider="other"), period_basis="cumulative", period_start="2025-01-01")
    assert len(EvidenceResolver().resolve([first, second]).conflicts) == 1


def test_duplicate_records_from_one_provider_do_not_self_verify():
    """同一提供方的重复数据不能伪装成交叉验证。"""
    first = _record("100", provider="akshare")
    duplicate = replace(first, content_hash="another-row")

    result = EvidenceResolver().resolve([first, duplicate])

    assert {record.verification_state for record in result.records} == {
        VerificationState.SINGLE_SOURCE
    }
    assert any("独立来源" in warning for warning in result.warnings)


def test_disagreeing_records_from_one_provider_remain_conflicted():
    first = _record("100", provider="akshare")
    second = replace(_record("120", provider="akshare"), content_hash="revised")
    result = EvidenceResolver().resolve([first, second])
    assert len(result.conflicts) == 1
    assert all(record.verification_state is VerificationState.CONFLICT for record in result.records)


def test_parent_and_consolidated_are_never_merged():
    """母公司与合并报表即使数值相同也必须属于不同组。"""
    result = EvidenceResolver().resolve([
        _record("100", scope=EntityScope.PARENT),
        _record("100", scope=EntityScope.CONSOLIDATED),
    ])

    assert len(result.groups) == 2
    assert all(len(records) == 1 for records in result.groups.values())


def test_material_difference_between_sources_is_conflict_without_auto_selection():
    """超出容差的来源差异必须保留双方并全部标记冲突。"""
    first = replace(_record("100", provider="akshare"), period_basis="cumulative", period_start="2025-01-01")
    second = replace(_record("120", provider="other"), period_basis="cumulative", period_start="2025-01-01")

    result = EvidenceResolver().resolve([first, second])

    assert len(result.conflicts) == 1
    assert set(result.conflicts[0].evidence_ids) == {first.stable_id, second.stable_id}
    assert [record.value for record in result.records] == [Decimal("100"), Decimal("120")]
    assert all(
        record.verification_state is VerificationState.CONFLICT
        for record in result.records
    )


def test_unknown_scope_never_participates_in_cross_validation():
    """主体未知的数据即使跨来源一致，也只能保持 unknown_scope。"""
    result = EvidenceResolver().resolve([
        _record("100", provider="akshare", scope=EntityScope.UNKNOWN),
        _record("100", provider="tushare", scope=EntityScope.UNKNOWN),
    ])

    assert all(
        record.verification_state is VerificationState.UNKNOWN_SCOPE
        for record in result.records
    )


def test_absolute_floor_handles_small_values():
    """小额数值使用 1 元绝对容差，大额数值使用相对容差。"""
    assert values_match(Decimal("1"), Decimal("2"), Decimal("0.001")) is True
    assert values_match(Decimal("1"), Decimal("2.01"), Decimal("0.001")) is False


def test_absolute_floor_respects_financial_units():
    """1 亿元与 2 亿元不应因 1 元容差而被误判一致。"""
    first = replace(_record("1", provider="akshare"), unit="亿元", period_basis="cumulative", period_start="2025-01-01")
    second = replace(_record("2", provider="other"), unit="亿元", period_basis="cumulative", period_start="2025-01-01")
    result = EvidenceResolver().resolve([first, second])
    assert len(result.conflicts) == 1
    assert all(item.verification_state is VerificationState.CONFLICT for item in result.records)


def test_unknown_units_do_not_get_a_one_unit_absolute_tolerance():
    first = replace(_record("0.1", provider="akshare"), unit="%", period_basis="cumulative", period_start="2025-01-01")
    second = replace(_record("0.2", provider="other"), unit="%", period_basis="cumulative", period_start="2025-01-01")
    assert len(EvidenceResolver().resolve([first, second]).conflicts) == 1


def test_different_reports_never_cross_verify_even_if_values_match():
    first = _record("100", provider="akshare")
    other = replace(_record("100", provider="tushare"), report_id="600519:2025-12-31:annual")
    result = EvidenceResolver().resolve([first, other])
    assert len(result.groups) == 2
    assert all(record.verification_state is VerificationState.SINGLE_SOURCE for record in result.records)


def test_adjusted_and_original_values_never_cross_verify():
    first = replace(_record("100", provider="akshare"), adjustment_state="adjusted")
    other = replace(_record("100", provider="tushare"), adjustment_state="original")
    result = EvidenceResolver().resolve([first, other])
    assert len(result.groups) == 2
    assert all(record.verification_state is VerificationState.SINGLE_SOURCE for record in result.records)


def test_tushare_single_quarter_and_cumulative_revenue_do_not_conflict():
    annual = replace(_record("100", provider="tushare"), adjustment_state="reported",
                     source_locator=SourceLocator(provider="tushare", section="income", record_id="income:600900.SH:20251231:1"))
    quarter = replace(_record("30", provider="tushare"), adjustment_state="reported",
                      source_locator=SourceLocator(provider="tushare", section="income", record_id="income:600900.SH:20251231:2"))
    result = EvidenceResolver().resolve([annual, quarter])
    assert not result.conflicts
    assert all(record.verification_state is VerificationState.SINGLE_SOURCE for record in result.records)


def test_unknown_duration_cannot_verify_tushare_single_quarter():
    quarter = replace(_record("100", provider="tushare"), adjustment_state="reported",
                      source_locator=SourceLocator(provider="tushare", section="income", record_id="income:600900.SH:20251231:2"))
    unknown = replace(_record("100", provider="akshare"), adjustment_state="reported")
    result = EvidenceResolver().resolve([quarter, unknown])
    assert all(record.verification_state is VerificationState.SINGLE_SOURCE for record in result.records)


def test_different_explicit_period_starts_never_cross_verify():
    first = replace(_record("100", provider="akshare"), period_basis="cumulative", period_start="2025-01-01")
    second = replace(_record("100", provider="other"), period_basis="cumulative", period_start="2025-07-01")
    result = EvidenceResolver().resolve([first, second])
    assert all(record.verification_state is VerificationState.SINGLE_SOURCE for record in result.records)


def test_contradictory_tushare_period_metadata_is_not_accepted():
    record = replace(_record("100", provider="tushare"), period_basis="reported_period",
                     source_locator=SourceLocator(provider="tushare", section="income", record_id="income:600900.SH:20251231:2"))
    result = EvidenceResolver().resolve([record])
    assert result.records[0].verification_state is VerificationState.CONFLICT
    assert result.conflicts


def test_balance_sheet_cannot_claim_duration_basis():
    record = replace(_record("100", provider="tushare", fact_name="total_assets"), period_basis="reported_period",
                     source_locator=SourceLocator(provider="tushare", section="balancesheet", record_id="balancesheet:600900.SH:20251231:1"))
    result = EvidenceResolver().resolve([record])
    assert result.records[0].verification_state is VerificationState.CONFLICT


def test_legacy_tushare_balance_sheet_recovers_proven_instant_without_changing_id():
    record = replace(_record("100", provider="tushare", fact_name="total_assets"),
                     source_locator=SourceLocator(provider="tushare", section="balancesheet", record_id="balancesheet:600900.SH:20251231:1"))
    original_id = record.stable_id
    assert period_basis_for_record(record) == "instant"
    assert record.stable_id == original_id and record.period_basis is None
    assert period_basis_for_record(replace(record, period_basis="unknown")) == "unknown"
    assert period_basis_for_record(replace(record, source_locator=replace(record.source_locator, record_id="bad"))) == "unknown"
    assert period_basis_for_record(replace(record, source_locator=replace(record.source_locator, record_id="balancesheet:600519.SH:20251231:1"))) == "unknown"


def test_tushare_income_wrong_company_does_not_gain_period_semantics():
    record = replace(_record("100", provider="tushare"), source_locator=SourceLocator(
        provider="tushare", section="income", record_id="income:600519.SH:20251231:2"))
    assert period_basis_for_record(record) == "unknown"
    invalid = replace(record, period_basis="single_quarter", period_start="2025-10-01")
    assert period_basis_for_record(invalid) == "invalid"
    assert EvidenceResolver().resolve([invalid]).records[0].verification_state is VerificationState.CONFLICT
