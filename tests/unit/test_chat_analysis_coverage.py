"""Synthetic coverage contract tests; no providers or storage."""

from copy import deepcopy

import pytest


def payload():
    return {
        "version": 1,
        "items": [
            {"kind": "trend", "required": True, "status": "covered",
             "evidence_ids": ["synthetic-kline-01"], "missing_reason": None},
            {"kind": "report_disclosure", "required": True, "status": "unavailable",
             "evidence_ids": [], "missing_reason": "source_unavailable"},
        ],
        "complete": False,
    }


def parse(raw):
    from webapp.chat_analysis_coverage import AnalysisCoverage
    return AnalysisCoverage.from_dict(raw)


def test_quote_evidence_does_not_complete_missing_disclosure():
    raw = payload()
    coverage = parse(raw)
    assert coverage.complete is False
    assert coverage.to_dict() == raw
    raw["items"][0]["evidence_ids"].append("synthetic-new")
    assert coverage.to_dict() != raw  # immutable snapshot, not input aliases


def test_complete_is_derived_only_from_required_items():
    raw = payload()
    raw["items"][1]["required"] = False
    raw["complete"] = True
    assert parse(raw).complete is True
    raw["complete"] = False
    with pytest.raises(ValueError):
        parse(raw)


@pytest.mark.parametrize("field,value", [
    ("version", 2), ("version", True), ("complete", True),
    ("complete", 0), ("items", []), ("items", {}),
    ("reasoning", "synthetic private text"), ("question", "synthetic question"),
    ("session_id", "synthetic-session"), ("path", "/tmp/synthetic"),
])
def test_rejects_invalid_envelope(field, value):
    raw = payload()
    raw[field] = value
    with pytest.raises(ValueError):
        parse(raw)


@pytest.mark.parametrize("field,value", [
    ("kind", "unknown"), ("required", 1), ("status", "completed"),
    ("missing_reason", "raw provider exception"),
    ("missing_reason", "source_unavailable"),
    ("evidence_ids", []), ("evidence_ids", "synthetic-id"),
    ("evidence_ids", [""]), ("evidence_ids", [" "]),
    ("evidence_ids", ["/tmp/synthetic"]), ("evidence_ids", ["../synthetic"]),
    ("evidence_ids", ["https://example.invalid/synthetic"]),
    ("evidence_ids", ["synthetic\ntext"]), ("evidence_ids", [1]),
    ("reasoning", "synthetic private text"), ("prompt", "synthetic prompt"),
])
def test_rejects_invalid_item(field, value):
    raw = payload()
    raw["items"][0][field] = value
    with pytest.raises(ValueError):
        parse(raw)


def test_rejects_duplicate_tasks_and_missing_fields():
    raw = payload()
    raw["items"].append(deepcopy(raw["items"][0]))
    with pytest.raises(ValueError):
        parse(raw)
    for field in payload()["items"][0]:
        raw = payload()
        del raw["items"][0][field]
        with pytest.raises(ValueError):
            parse(raw)


def test_evidence_ids_are_stably_deduplicated():
    raw = payload()
    raw["items"][0]["evidence_ids"] *= 2
    assert parse(raw).to_dict() == payload()


@pytest.mark.parametrize("status", ["partial", "unavailable", "needs_clarification"])
def test_incomplete_status_requires_fixed_reason(status):
    raw = payload()
    raw["items"][1]["status"] = status
    assert parse(raw).complete is False
    raw["items"][1]["missing_reason"] = None
    with pytest.raises(ValueError):
        parse(raw)


def test_constructor_cannot_bypass_validation_or_supply_complete():
    from webapp.chat_analysis_coverage import AnalysisCoverage, AnalysisCoverageItem
    with pytest.raises(ValueError):
        AnalysisCoverageItem(kind="quote", required=True, status="covered", evidence_ids=())
    with pytest.raises(ValueError):
        AnalysisCoverage(items=())
    item = AnalysisCoverageItem(kind="quote", required=True, status="covered",
                                evidence_ids=("synthetic-quote-01",))
    assert AnalysisCoverage(items=(item,)).complete is True
    with pytest.raises(TypeError):
        AnalysisCoverage(items=(item,), complete=False)


@pytest.mark.parametrize("raw", [None, [], "synthetic"])
def test_rejects_non_object_input(raw):
    with pytest.raises(ValueError):
        parse(raw)


def test_bounds_and_missing_envelope_fields():
    for field in payload():
        raw = payload()
        del raw[field]
        with pytest.raises(ValueError):
            parse(raw)
    for ids in [["x" * 129], ["synthetic-id"] * 257]:
        raw = payload()
        raw["items"][0]["evidence_ids"] = ids
        with pytest.raises(ValueError):
            parse(raw)
    raw = payload()
    raw["items"] *= 6
    with pytest.raises(ValueError):
        parse(raw)


def test_closed_task_set_matches_approved_contract():
    from webapp.chat_analysis_coverage import AnalysisTaskKind, CoverageStatus
    assert {v.value for v in AnalysisTaskKind} == {
        "quote", "trend", "report_disclosure", "business", "financials", "valuation",
        "industry", "event", "risk", "breadth", "fund_flow",
    }
    assert {v.value for v in CoverageStatus} == {
        "covered", "partial", "unavailable", "needs_clarification",
    }
