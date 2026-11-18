import json
import subprocess
import sys
from pathlib import Path
from threading import Event

import pytest

from scripts.evaluate_financial_artifact import evaluate_document


def test_cli_scores_separate_annotation_and_analysis_files(tmp_path):
    gold = tmp_path / "gold.json"
    document = tmp_path / "analysis.json"
    output = tmp_path / "result.json"
    gold.write_text(json.dumps({"report_id": "demo", "facts": []}), encoding="utf-8")
    document.write_text(json.dumps({"report_id": "demo", "stage": "completed", "evidence_catalog": {}}), encoding="utf-8")
    script = Path(__file__).resolve().parents[2] / "scripts" / "evaluate_financial_artifact.py"
    run = subprocess.run([sys.executable, str(script), "--gold", str(gold), "--document", str(document), "--output", str(output)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert json.loads(output.read_text(encoding="utf-8"))["facts"] == {"matched": 0, "total": 0}
    again = subprocess.run([sys.executable, str(script), "--gold", str(gold), "--document", str(document), "--output", str(output)], capture_output=True, text=True)
    assert again.returncode != 0


def test_document_evidence_is_compared_with_independent_annotations():
    gold = {"report_id": "demo", "facts": [{"metric": "revenue", "period": "2025", "scope": "consolidated", "unit": "元", "value": "100", "page": 3}]}
    document = {"report_id": "demo", "stage": "completed", "evidence_catalog": {
        "e1": {"fact_name": "revenue", "period": "2025", "entity_scope": "consolidated", "unit": "元", "value": "100.0", "source_type": "pdf_text", "source_locator": {"page": 3}, "verification_state": "single_source"}}}
    result = evaluate_document(gold, document)
    assert result["facts"] == {"matched": 1, "total": 1}
    assert result["pages"] == {"matched": 1, "total": 1}


def test_conflicts_and_wrong_scope_are_not_counted_as_matches():
    gold = {"report_id": "demo", "facts": [{"metric": "revenue", "period": "2025", "scope": "consolidated", "unit": "元", "value": "100", "page": 3}]}
    row = {"fact_name": "revenue", "period": "2025", "entity_scope": "parent", "unit": "元", "value": "100", "source_locator": {"page": 3}, "verification_state": "single_source"}
    doc = {"report_id": "demo", "stage": "completed", "evidence_catalog": {"e1": row}}
    assert evaluate_document(gold, doc)["facts"]["matched"] == 0
    row.update(entity_scope="consolidated", verification_state="conflict")
    assert evaluate_document(gold, doc)["facts"]["matched"] == 0


def test_missing_annotations_and_incomplete_run_are_not_scored():
    assert evaluate_document({"report_id": "demo", "facts": []}, {"report_id": "demo", "stage": "completed", "evidence_catalog": {}})["facts"] == {"matched": 0, "total": 0}
    with pytest.raises(ValueError):
        evaluate_document({"report_id": "demo", "facts": []}, {"report_id": "demo", "stage": "failed", "evidence_catalog": {}})
    with pytest.raises(ValueError):
        evaluate_document({"report_id": "demo", "facts": []}, {"report_id": "other", "stage": "completed", "evidence_catalog": {}})


def test_duplicate_gold_facts_and_invalid_pages_are_rejected():
    fact = {"metric": "revenue", "period": "2025", "scope": "consolidated", "unit": "元", "value": "100", "page": 3}
    doc = {"report_id": "demo", "stage": "completed", "evidence_catalog": {}}
    with pytest.raises(ValueError):
        evaluate_document({"report_id": "demo", "facts": [fact, dict(fact)]}, doc)
    with pytest.raises(ValueError):
        evaluate_document({"report_id": "demo", "facts": [{**fact, "page": True}]}, doc)


def test_page_score_requires_pdf_evidence_not_a_structured_record():
    gold = {"report_id": "demo", "facts": [{"metric": "revenue", "period": "2025", "scope": "consolidated", "unit": "元", "value": "100", "page": 3}]}
    doc = {"report_id": "demo", "stage": "completed", "evidence_catalog": {
        "x": {"fact_name": "revenue", "period": "2025", "entity_scope": "consolidated", "unit": "元", "value": "100", "source_type": "structured", "source_locator": {"page": 3}, "verification_state": "single_source"}}}
    assert evaluate_document(gold, doc)["pages"] == {"matched": 0, "total": 1}


def test_real_pipeline_artifact_is_scored_against_independent_gold(tmp_path):
    from tests.unit.test_analysis_pipeline import _pipeline, _request

    pipeline, _ = _pipeline(tmp_path)
    document = pipeline.run(_request(), lambda *_: None, Event()).to_dict()
    gold = {"report_id": "600900:2025-12-31:annual", "facts": [{
        "metric": "revenue", "period": "2025-12-31", "scope": "consolidated",
        "unit": "元", "value": "100",
    }]}
    assert evaluate_document(gold, document)["facts"] == {"matched": 1, "total": 1}


def test_duplicate_conflicting_actual_values_do_not_produce_a_match():
    fact = {"metric": "revenue", "period": "2025", "scope": "consolidated", "unit": "元", "value": "100"}
    row = {"fact_name": "revenue", "period": "2025", "entity_scope": "consolidated", "unit": "元", "value": "100", "verification_state": "single_source"}
    document = {"report_id": "demo", "stage": "completed", "evidence_catalog": {"a": row, "b": {**row, "value": "120"}}}
    assert evaluate_document({"report_id": "demo", "facts": [fact]}, document)["facts"] == {"matched": 0, "total": 1}


def test_annotated_period_basis_and_start_prevent_wrong_duration_match():
    fact = {"metric": "revenue", "period": "2025-09-30", "scope": "consolidated", "unit": "元", "value": "100",
            "period_basis": "single_quarter", "period_start": "2025-07-01"}
    row = {"fact_name": "revenue", "period": "2025-09-30", "entity_scope": "consolidated", "unit": "元", "value": "100",
           "verification_state": "single_source", "period_basis": "cumulative", "period_start": "2025-01-01"}
    document = {"report_id": "demo", "stage": "completed", "evidence_catalog": {"a": row}}
    assert evaluate_document({"report_id": "demo", "facts": [fact]}, document)["facts"]["matched"] == 0
    document["evidence_catalog"]["b"] = {**row, "value": "100", "period_basis": "single_quarter", "period_start": "2025-07-01"}
    assert evaluate_document({"report_id": "demo", "facts": [fact]}, document)["facts"]["matched"] == 1


def test_annotations_can_distinguish_different_periods_at_same_end_date():
    base = {"metric": "revenue", "period": "2025-09-30", "scope": "consolidated", "unit": "元", "value": "100"}
    quarter = {**base, "period_basis": "single_quarter", "period_start": "2025-07-01"}
    cumulative = {**base, "value": "300", "period_basis": "cumulative", "period_start": "2025-01-01"}
    document = {"report_id": "demo", "stage": "completed", "evidence_catalog": {}}
    assert evaluate_document({"report_id": "demo", "facts": [quarter, cumulative]}, document)["facts"] == {"matched": 0, "total": 2}


def test_overlapping_unspecified_and_specific_annotations_are_rejected():
    base = {"metric": "revenue", "period": "2025-09-30", "scope": "consolidated", "unit": "元", "value": "100"}
    quarter = {**base, "period_basis": "single_quarter", "period_start": "2025-07-01"}
    document = {"report_id": "demo", "stage": "completed", "evidence_catalog": {}}
    with pytest.raises(ValueError):
        evaluate_document({"report_id": "demo", "facts": [base, quarter]}, document)


@pytest.mark.parametrize("basis,start", [("single_quarter", "2025-07-02"), ("single_quarter", None), ("instant", "2025-07-01"), ("bad", "2025-07-01")])
def test_invalid_annotated_period_metadata_is_rejected(basis, start):
    fact = {"metric": "revenue", "period": "2025-09-30", "scope": "consolidated", "unit": "元", "value": "100",
            "period_basis": basis, "period_start": start}
    with pytest.raises(ValueError):
        evaluate_document({"report_id": "demo", "facts": [fact]}, {"report_id": "demo", "stage": "completed", "evidence_catalog": {}})


def test_explicit_basis_requires_valid_end_date_even_without_start():
    fact = {"metric": "revenue", "period": "2025-99-99", "scope": "consolidated", "unit": "元", "value": "100",
            "period_basis": "reported_period"}
    with pytest.raises(ValueError):
        evaluate_document({"report_id": "demo", "facts": [fact]}, {"report_id": "demo", "stage": "completed", "evidence_catalog": {}})


def test_annotated_currency_and_adjustment_must_match():
    fact = {"metric": "revenue", "period": "2025", "scope": "consolidated", "unit": "元", "value": "100",
            "currency": "CNY", "adjustment_state": "reported"}
    row = {"fact_name": "revenue", "period": "2025", "entity_scope": "consolidated", "unit": "元", "value": "100",
           "verification_state": "single_source", "currency": "USD", "adjustment_state": "reported"}
    document = {"report_id": "demo", "stage": "completed", "evidence_catalog": {"a": row}}
    assert evaluate_document({"report_id": "demo", "facts": [fact]}, document)["facts"]["matched"] == 0
    row["currency"], row["adjustment_state"] = "CNY", "adjusted"
    assert evaluate_document({"report_id": "demo", "facts": [fact]}, document)["facts"]["matched"] == 0
    row["adjustment_state"] = "reported"
    assert evaluate_document({"report_id": "demo", "facts": [fact]}, document)["facts"]["matched"] == 1


def test_conflict_marker_blocks_matching_single_source_for_same_fact():
    fact = {"metric": "revenue", "period": "2025", "scope": "consolidated", "unit": "元", "value": "100"}
    row = {"fact_name": "revenue", "period": "2025", "entity_scope": "consolidated", "unit": "元", "value": "100", "verification_state": "single_source"}
    document = {"report_id": "demo", "stage": "completed", "evidence_catalog": {"a": row, "b": {**row, "verification_state": "conflict"}}}
    assert evaluate_document({"report_id": "demo", "facts": [fact]}, document)["facts"] == {"matched": 0, "total": 1}
