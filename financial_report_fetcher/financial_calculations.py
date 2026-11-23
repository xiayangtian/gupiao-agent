"""对齐财报口径后，以 Decimal 计算并追踪输入证据。"""

from collections import defaultdict
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext
from typing import Sequence

from .evidence.models import EntityScope, EvidenceRecord, VerificationState, has_known_measurement_metadata
from .evidence.resolver import period_basis_for_record


def derive_financial_ratios(records: Sequence[EvidenceRecord]) -> list[dict]:
    """只计算同报告、同主体、同期间、同币种单位和调整状态的指标。"""
    groups: dict[tuple, dict[str, list[EvidenceRecord]]] = defaultdict(lambda: defaultdict(list))
    allowed = {"revenue", "net_profit", "parent_net_profit", "operating_cash_flow"}
    for record in records:
        if (record.fact_name not in allowed or record.entity_scope is EntityScope.UNKNOWN
                or not has_known_measurement_metadata(record.unit)
                or not has_known_measurement_metadata(record.currency) or record.value is None
                or not record.value.is_finite() or period_basis_for_record(record) in {"invalid", "instant"}):
            continue
        provider = record.source_locator.provider
        if not provider:
            continue
        report_type = None
        if provider == "tushare":
            parts = (record.source_locator.record_id or "").split(":")
            if len(parts) != 4 or parts[-1] not in {str(number) for number in range(1, 13)}:
                continue
            report_type = parts[-1]
        key = (record.report_id, record.period, record.entity_scope.value,
               record.unit, record.currency, record.adjustment_state, provider, report_type,
               period_basis_for_record(record), record.period_start)
        groups[key][record.fact_name].append(record)

    def one(rows: list[EvidenceRecord]) -> EvidenceRecord | None:
        if not rows or any(r.verification_state not in {VerificationState.VERIFIED, VerificationState.SINGLE_SOURCE} for r in rows):
            return None
        if len({r.value for r in rows}) != 1:
            return None
        return sorted(rows, key=lambda r: r.stable_id)[0]

    results = []
    for key, metrics in sorted(groups.items(), key=lambda item: str(item[0])):
        revenue, profit, parent_profit, cash = (one(metrics[name]) for name in
                                                 ("revenue", "net_profit", "parent_net_profit", "operating_cash_flow"))
        for name, label, numerator, denominator, multiplier, unit in (
            ("net_profit_margin", "净利率（全部净利润）", profit, revenue, Decimal("100"), "%"),
            ("parent_net_profit_margin", "归母净利率", parent_profit, revenue, Decimal("100"), "%"),
            ("operating_cash_to_profit", "经营现金流/全部净利润", cash, profit, Decimal("1"), "倍"),
        ):
            if not numerator or not denominator or denominator.value <= 0:
                continue
            # 起点或调整口径未知时，仅同一来源的同一原始报表行可证明口径一致。
            if ((key[9] is None or key[5] not in {"adjusted", "original"})
                    and (not numerator.source_locator.section
                         or numerator.source_locator.section != denominator.source_locator.section
                         or not numerator.source_locator.record_id
                         or numerator.source_locator.record_id != denominator.source_locator.record_id
                         or numerator.content_hash != denominator.content_hash)):
                continue
            try:
                with localcontext() as context:
                    context.prec = 40
                    value = (numerator.value / denominator.value * multiplier).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            except DecimalException:
                continue
            results.append({"metric": name, "label": label, "value": format(value, "f").rstrip("0").rstrip("."),
                            "unit": unit, "report_id": key[0], "period": key[1],
                            "period_basis": period_basis_for_record(numerator),
                            "period_start": numerator.period_start,
                            "entity_scope": key[2], "formula": f"{numerator.fact_name}/{denominator.fact_name}"
                            + ("*100" if multiplier == 100 else ""),
                            "evidence_ids": [numerator.stable_id, denominator.stable_id]})
    return results
