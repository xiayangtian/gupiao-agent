"""以独立人工标注核对已完成的单份财报分析证据。"""

import argparse
import calendar
import hashlib
import json
import math
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


def _number(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def _linked_pdf_page_matches(fact: dict, anchor: dict, catalog: dict) -> bool:
    """仅计入可独立复查的期末资产负债表对照，不把关联本身当成核验。"""
    label = {"total_assets": "资产总计", "total_liabilities": "负债合计"}.get(fact["metric"])
    ids = anchor.get("pdf_support_ids")
    if not label or anchor.get("source_type") != "structured" or not isinstance(ids, list):
        return False
    for evidence_id in ids:
        cell = catalog.get(evidence_id) if isinstance(evidence_id, str) else None
        if not isinstance(cell, dict):
            continue
        loc = cell.get("source_locator") or {}
        if not isinstance(loc, dict):
            continue
        bbox = loc.get("bbox")
        if (cell.get("source_type") != "pdf_text" or loc.get("provider") != "pdf"
                or loc.get("page") != fact["page"] or isinstance(loc.get("page"), bool)
                or cell.get("period") != fact["period"] or cell.get("entity_scope") != fact["scope"]
                or cell.get("unit") != fact["unit"] or cell.get("currency") != "CNY"
                or _number(cell.get("value")) != _number(fact["value"])
                or not isinstance(bbox, (list, tuple)) or len(bbox) != 4
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in bbox)
                or bbox[0] >= bbox[2] or bbox[1] >= bbox[3]):
            continue
        excerpt = cell.get("excerpt") or ""
        if not isinstance(excerpt, str):
            continue
        match = re.fullmatch(r"本期表头(?:（第\d+页）)?：([^\n]+?)\s+数据行：\s*(?:[一二三四五六七八九十]+[、.])?\s*"
                             + re.escape(label) + r"\s+([-−]?\d[\d,，]*(?:\.\d+)?)\s*", excerpt)
        if not match:
            continue
        digits = re.sub(r"\D", "", match.group(1))
        value = _number(match.group(2).replace(",", "").replace("，", "").replace("−", "-"))
        if digits == fact["period"].replace("-", "") and value == _number(fact["value"]):
            return True
    return False


def evaluate_document(gold: dict, document: dict) -> dict:
    """逐条匹配指标、期间、主体、单位与数值，冲突证据不计通过。"""
    if not gold.get("report_id") or gold.get("report_id") != document.get("report_id"):
        raise ValueError("报告身份不一致")
    if document.get("stage") != "completed":
        raise ValueError("分析尚未完成，不能作为完成样本计分")
    annotations = gold.get("facts")
    catalog = document.get("evidence_catalog")
    if not isinstance(annotations, list) or not isinstance(catalog, dict):
        raise ValueError("标注或证据目录格式无效")
    fact_matches = page_matches = page_total = 0
    seen = set()
    for fact in annotations:
        if not isinstance(fact, dict) or any(not fact.get(k) for k in ("metric", "period", "scope", "unit")):
            raise ValueError("财务标注缺少必要口径")
        number = _number(fact.get("value"))
        if number is None:
            raise ValueError("财务标注数值无效")
        basis = fact.get("period_basis")
        start = fact.get("period_start")
        for name in ("currency", "adjustment_state"):
            if name in fact and (not isinstance(fact[name], str) or not fact[name].strip()):
                raise ValueError(f"财务标注 {name} 无效")
        if basis is not None and basis not in {"single_quarter", "cumulative", "reported_period", "instant"}:
            raise ValueError("财务标注期间口径无效")
        if basis is not None:
            try:
                if date.fromisoformat(fact["period"]).isoformat() != fact["period"]:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("财务标注截止日期无效") from exc
        if start is not None:
            try:
                parsed_start = date.fromisoformat(start)
                parsed_end = date.fromisoformat(fact["period"])
                if (parsed_start.isoformat() != start or parsed_end.isoformat() != fact["period"]
                        or parsed_start > parsed_end or basis not in {"single_quarter", "cumulative", "reported_period"}):
                    raise ValueError
                if basis == "single_quarter" and (
                    parsed_end.month not in {3, 6, 9, 12}
                    or parsed_end.day != calendar.monthrange(parsed_end.year, parsed_end.month)[1]
                    or parsed_start != date(parsed_end.year, parsed_end.month - 2, 1)
                ):
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("财务标注期间起点无效") from exc
        if basis in {"single_quarter", "cumulative"} and start is None:
            raise ValueError("财务标注缺少期间起点")
        key = (fact["metric"], fact["period"], fact["scope"], fact["unit"], basis, start,
               fact.get("currency"), fact.get("adjustment_state"))
        if any(previous[:4] == key[:4] and all(a is None or b is None or a == b
                                                for a, b in zip(previous[4:], key[4:]))
               for previous in seen):
            raise ValueError("财务标注重复或存在冲突")
        seen.add(key)
        page = fact.get("page")
        if page is not None and (isinstance(page, bool) or not isinstance(page, int) or page < 1):
            raise ValueError("标注页码必须是正整数")
        comparable = [row for row in catalog.values() if isinstance(row, dict)
                      and row.get("fact_name") == fact["metric"]
                      and row.get("period") == fact["period"]
                      and row.get("entity_scope") == fact["scope"]
                      and row.get("unit") == fact["unit"]
                      and (basis is None or row.get("period_basis") == basis)
                      and (start is None or row.get("period_start") == start)
                      and ("currency" not in fact or row.get("currency") == fact["currency"])
                      and ("adjustment_state" not in fact or row.get("adjustment_state") == fact["adjustment_state"])
                      and _number(row.get("value")) is not None]
        values = {_number(row["value"]) for row in comparable}
        conflicted = any(row.get("verification_state") == "conflict" for row in comparable)
        matches = [row for row in comparable
                   if not conflicted and len(values) == 1 and row.get("verification_state") in {"verified", "single_source"}
                   and _number(row.get("value")) == number]
        fact_matches += bool(matches)
        if fact.get("page") is not None:
            page_total += 1
            page_matches += any(
                (row.get("source_type") in {"pdf_text", "ocr_text", "ocr_table"}
                 and (row.get("source_locator") or {}).get("page") == page)
                or _linked_pdf_page_matches(fact, row, catalog)
                for row in matches
            )
    return {"facts": {"matched": fact_matches, "total": len(annotations)},
            "pages": {"matched": page_matches, "total": page_total}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--document", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    gold_bytes = args.gold.read_bytes()
    document_bytes = args.document.read_bytes()
    result = evaluate_document(json.loads(gold_bytes), json.loads(document_bytes))
    result["gold_sha256"] = hashlib.sha256(gold_bytes).hexdigest()
    result["document_sha256"] = hashlib.sha256(document_bytes).hexdigest()
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


if __name__ == "__main__":
    main()
