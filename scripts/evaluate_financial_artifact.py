"""以独立人工标注核对已完成的单份财报分析证据。"""

import argparse
import hashlib
import json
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
        key = (fact["metric"], fact["period"], fact["scope"], fact["unit"])
        if key in seen:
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
                      and _number(row.get("value")) is not None]
        values = {_number(row["value"]) for row in comparable}
        conflicted = any(row.get("verification_state") == "conflict" for row in comparable)
        matches = [row for row in comparable
                   if not conflicted and len(values) == 1 and row.get("verification_state") in {"verified", "single_source"}
                   and _number(row.get("value")) == number]
        fact_matches += bool(matches)
        if fact.get("page") is not None:
            page_total += 1
            page_matches += any(row.get("source_type") in {"pdf_text", "ocr_text", "ocr_table"}
                                and (row.get("source_locator") or {}).get("page") == page for row in matches)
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
