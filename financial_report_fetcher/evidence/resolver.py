"""财报证据分组、交叉验证与冲突保留。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, DecimalException
import re
from typing import Mapping, Sequence

from .models import EntityScope, EvidenceRecord, VerificationState, has_known_measurement_metadata


EvidenceKey = tuple[str, str, EntityScope, str | None, str | None, str, str | None, str, str | None]


def values_match(
    a: Decimal, b: Decimal, relative_tolerance: Decimal,
    absolute_tolerance: Decimal = Decimal("1"),
) -> bool:
    """使用相对容差与 1 元绝对下限比较数值。"""
    if (not relative_tolerance.is_finite() or not absolute_tolerance.is_finite()
            or relative_tolerance < 0 or absolute_tolerance < 0):
        raise ValueError("容差必须是非负有限数")
    if not a.is_finite() or not b.is_finite():
        return False
    if a == b:
        return True
    try:
        return abs(a - b) <= max(
            max(abs(a), abs(b)) * relative_tolerance,
            absolute_tolerance,
        )
    except DecimalException:
        # 超出十进制上下文时无法可靠比较，不能误判为一致。
        return False


def _absolute_tolerance_for_unit(unit: str | None) -> Decimal:
    """仅金额单位使用折算后的 1 元下限；未知口径不套用金额容差。"""
    return {
        "yuan": Decimal("1"), "元": Decimal("1"),
        "万元": Decimal("0.0001"), "亿元": Decimal("0.00000001"),
    }.get(unit, Decimal("0"))


@dataclass(frozen=True)
class EvidenceConflict:
    key: EvidenceKey
    evidence_ids: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class ResolutionResult:
    records: tuple[EvidenceRecord, ...]
    groups: Mapping[EvidenceKey, tuple[EvidenceRecord, ...]]
    conflicts: tuple[EvidenceConflict, ...]
    warnings: tuple[str, ...]


def period_basis_for_record(record: EvidenceRecord) -> str:
    """仅区分来源明确说明的单季度与非单季度；其他情况保持未知。"""
    locator = record.source_locator
    if locator.provider == "tushare" and locator.section == "balancesheet":
        parts = (locator.record_id or "").split(":")
        try:
            valid_date = date.fromisoformat(record.period).isoformat() == record.period
        except (TypeError, ValueError):
            valid_date = False
        valid_source = (len(parts) == 4 and parts[0] == "balancesheet" and valid_date
                        and parts[2] == record.period.replace("-", "")
                        and parts[1].split(".")[0] == record.report_id.split(":")[0])
        if not valid_source:
            return "unknown" if record.period_basis in (None, "unknown") else "invalid"
        if record.period_basis in (None, "instant"):
            return "instant"
        return "unknown" if record.period_basis == "unknown" else "invalid"
    if locator.provider != "tushare" or locator.section not in {"income", "cashflow"}:
        return record.period_basis or "unknown"
    parts = (locator.record_id or "").split(":")
    try:
        valid_date = date.fromisoformat(record.period).isoformat() == record.period
    except (TypeError, ValueError):
        valid_date = False
    if (len(parts) != 4 or parts[0] != locator.section
            or not valid_date or parts[2] != record.period.replace("-", "")
            or parts[1].split(".")[0] != record.report_id.split(":")[0]):
        return "invalid" if record.period_basis not in (None, "unknown") else "unknown"
    if parts[3] in {"2", "3", "7", "8"}:
        inferred = "single_quarter"
    elif parts[3] in {"1", "4", "6", "9"}:
        inferred = "reported_period"
    else:
        inferred = "unknown"
    if record.period_basis is None:
        return inferred
    if record.period_basis == "unknown":
        return "unknown"
    return record.period_basis if record.period_basis == inferred else "invalid"


def has_incompatible_period_bases(records: Sequence[EvidenceRecord]) -> bool:
    """同一截止日的期间数值需要已知且一致的时间口径。"""
    by_period: dict[str, set[tuple[str, str | None]]] = {}
    for record in records:
        basis = period_basis_for_record(record)
        if basis == "invalid":
            return True
        if record.value is None:
            continue
        if basis == "instant":
            continue
        if basis == "unknown" and record.fact_name not in {
            "revenue", "total_revenue", "net_profit", "parent_net_profit", "operating_cash_flow", "basic_eps", "diluted_eps",
        }:
            continue
        by_period.setdefault(record.period, set()).add((basis, record.period_start))
    return any(len(bases) > 1 for bases in by_period.values())


def single_quarter_statement_unmarked(text: str, records: Sequence[EvidenceRecord]) -> bool:
    single = [record for record in records if period_basis_for_record(record) == "single_quarter"]
    if not single:
        return False
    if (not re.search(r"单季|本季度|第?[一二三四1-4]季度|Q[1-4](?![A-Za-z0-9])", text, re.IGNORECASE)
            or re.search(r"全年|全年度|年度累计", text)):
        return True
    periods = [re.fullmatch(r"(\d{4})-(03|06|09|12)-\d{2}", record.period) for record in single]
    if any(match is None for match in periods):
        return True
    years = {match.group(1) for match in periods}
    quarters = {str(int(match.group(2)) // 3) for match in periods}
    mentioned_years = set(re.findall(r"(\d{4})年", text))
    mentioned_years.update(re.findall(r"(\d{4})\s*Q[1-4]", text, re.IGNORECASE))
    numbers = re.findall(r"第?([一二三四1-4])季度|Q([1-4])(?![A-Za-z0-9])", text, re.IGNORECASE)
    chinese = {"一": "1", "二": "2", "三": "3", "四": "4"}
    mentioned_quarters = {chinese.get(left, left) if left else right for left, right in numbers}
    return bool((mentioned_years and not mentioned_years <= years)
                or (mentioned_quarters and not mentioned_quarters <= quarters))


def _key(record: EvidenceRecord) -> EvidenceKey:
    return (
        record.fact_name,
        record.period,
        record.entity_scope,
        record.unit,
        record.currency,
        record.report_id,
        record.adjustment_state,
        period_basis_for_record(record),
        record.period_start,
    )


def _source_identity(record: EvidenceRecord) -> str:
    return record.source_locator.provider or record.source_type.value


class EvidenceResolver:
    """在不自动裁决冲突的前提下更新证据验证状态。"""

    def __init__(self, relative_tolerance: Decimal = Decimal("0.001")):
        if not relative_tolerance.is_finite() or relative_tolerance < 0:
            raise ValueError("relative_tolerance 必须是非负有限数")
        self.relative_tolerance = relative_tolerance

    def resolve(self, records: Sequence[EvidenceRecord]) -> ResolutionResult:
        unique: dict[str, EvidenceRecord] = {}
        warnings: list[str] = []
        for record in records:
            if record.stable_id in unique:
                warnings.append(f"重复证据已合并: {record.stable_id}")
                continue
            unique[record.stable_id] = record

        grouped: dict[EvidenceKey, list[EvidenceRecord]] = {}
        for record in unique.values():
            grouped.setdefault(_key(record), []).append(record)

        resolved_groups: dict[EvidenceKey, tuple[EvidenceRecord, ...]] = {}
        conflicts: list[EvidenceConflict] = []
        for key, group in grouped.items():
            if any(record.value is not None and not record.value.is_finite() for record in group):
                updated = tuple(replace(record, verification_state=VerificationState.CONFLICT) for record in group)
                resolved_groups[key] = updated
                conflicts.append(EvidenceConflict(key=key, evidence_ids=tuple(record.stable_id for record in group),
                                                  reason="证据包含无效数值，不能参与核验"))
                continue
            if key[7] == "invalid":
                updated = tuple(replace(record, verification_state=VerificationState.CONFLICT) for record in group)
                resolved_groups[key] = updated
                conflicts.append(EvidenceConflict(key=key, evidence_ids=tuple(record.stable_id for record in group),
                                                  reason="期间元数据与来源报表类型不一致"))
                continue
            if key[2] is EntityScope.UNKNOWN:
                updated = tuple(
                    replace(record, verification_state=VerificationState.UNKNOWN_SCOPE)
                    for record in group
                )
                resolved_groups[key] = updated
                warnings.append(f"主体未知，禁止交叉验证: {key[0]} {key[1]}")
                continue

            sources = {_source_identity(record) for record in group}
            numeric = [record for record in group if record.value is not None]
            comparable_period = key[7] == "instant" or (key[7] != "unknown" and key[8] is not None)
            comparable_scope = (has_known_measurement_metadata(key[3]) and has_known_measurement_metadata(key[4])
                                and key[6] in {"adjusted", "original"})
            cross_source_pairs = [
                (left, right)
                for index, left in enumerate(numeric)
                for right in numeric[index + 1:]
                if _source_identity(left) != _source_identity(right)
            ]
            mismatches = [
                (left, right)
                for index, left in enumerate(numeric)
                for right in numeric[index + 1:]
                if (comparable_period and comparable_scope) or (
                    _source_identity(left) == _source_identity(right)
                    and left.source_locator.record_id
                    and left.source_locator.record_id == right.source_locator.record_id
                )
                if not values_match(left.value, right.value, self.relative_tolerance,
                                    _absolute_tolerance_for_unit(key[3]))
            ]

            if mismatches:
                updated = tuple(
                    replace(record, verification_state=VerificationState.CONFLICT)
                    for record in group
                )
                conflicts.append(EvidenceConflict(
                    key=key,
                    evidence_ids=tuple(record.stable_id for record in group),
                    reason="同口径证据数值超出允许容差，未自动选择任一值",
                ))
            elif comparable_period and comparable_scope and len(sources) >= 2 and cross_source_pairs and len(numeric) == len(group):
                updated = tuple(
                    replace(record, verification_state=VerificationState.VERIFIED)
                    for record in group
                )
            else:
                updated = tuple(
                    replace(record, verification_state=VerificationState.SINGLE_SOURCE)
                    for record in group
                )
                if len(group) > 1 and len(sources) == 1:
                    warnings.append(f"缺少独立来源，不能交叉验证: {key[0]} {key[1]}")
                elif len(sources) > 1 and not comparable_period:
                    warnings.append(f"期间起点未知，不能交叉验证: {key[0]} {key[1]}")
                elif len(sources) > 1 and not comparable_scope:
                    warnings.append(f"单位、币种或调整口径未知，不能交叉验证: {key[0]} {key[1]}")
            resolved_groups[key] = updated

        return ResolutionResult(
            records=tuple(
                record
                for group in resolved_groups.values()
                for record in group
            ),
            groups=resolved_groups,
            conflicts=tuple(conflicts),
            warnings=tuple(warnings),
        )
