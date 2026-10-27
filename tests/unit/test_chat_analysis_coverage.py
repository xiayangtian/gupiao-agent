"""Synthetic coverage and persistence contract tests; no providers or storage."""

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


def test_answer_run_preserves_coverage_across_json_roundtrip():
    import json
    from webapp.chat_models import AnswerRun

    raw = {"content": "synthetic answer", "status": "partial",
           "analysis_coverage": payload()}
    run = AnswerRun.from_dict(raw)
    assert run.analysis_coverage == parse(payload())
    assert run.to_dict()["analysis_coverage"] == payload()
    restored = AnswerRun.from_dict(json.loads(json.dumps(run.to_dict())))
    assert restored == run
    exported = run.to_dict()
    exported["analysis_coverage"]["items"][0]["evidence_ids"].clear()
    assert run.to_dict()["analysis_coverage"] == payload()


@pytest.mark.parametrize("field", ["reasoning", "prompt", "session_id", "path"])
@pytest.mark.parametrize("nested", [False, True])
def test_answer_run_rejects_unsafe_coverage_fields(field, nested):
    from webapp.chat_models import AnswerRun

    coverage = payload()
    target = coverage["items"][0] if nested else coverage
    target[field] = "synthetic forbidden value"
    with pytest.raises(ValueError):
        AnswerRun.from_dict({"status": "partial", "analysis_coverage": coverage})


@pytest.mark.parametrize("coverage", [[], "synthetic", 1, {"version": 1}])
def test_answer_run_rejects_malformed_coverage(coverage):
    from webapp.chat_models import AnswerRun

    with pytest.raises(ValueError):
        AnswerRun.from_dict({"status": "partial", "analysis_coverage": coverage})


def test_answer_run_coverage_constructor_and_legacy_compatibility():
    from webapp.chat_models import AnswerRun

    coverage = parse(payload())
    assert AnswerRun(content="", status="partial", analysis_coverage=coverage).analysis_coverage == coverage
    with pytest.raises(ValueError):
        AnswerRun(content="", status="partial", analysis_coverage=payload())
    for raw in ({"status": "completed"}, {"status": "completed", "analysis_coverage": None}):
        run = AnswerRun.from_dict(raw)
        assert run.analysis_coverage is None
        assert run.to_dict()["analysis_coverage"] is None


@pytest.mark.parametrize("status", ["partial", "unavailable", "needs_clarification"])
def test_answer_run_cannot_complete_with_missing_required_task(status):
    from webapp.chat_models import AnswerRun

    raw = payload()
    raw["items"][1]["status"] = status
    run = AnswerRun(content="synthetic answer", status="completed", analysis_coverage=parse(raw))
    assert run.status == "partial"
    assert run.to_dict()["status"] == "partial"
    restored = AnswerRun.from_dict({"status": "completed", "analysis_coverage": raw})
    assert restored.status == "partial"
    assert restored.analysis_coverage.to_dict() == raw


def test_answer_run_preserves_complete_and_non_success_statuses():
    from webapp.chat_models import AnswerRun

    raw = payload()
    raw["items"][1]["required"] = False
    raw["complete"] = True
    assert AnswerRun(content="", status="completed", analysis_coverage=parse(raw)).status == "completed"
    for status in ("partial", "failed", "stopped", "waiting_consent"):
        run = AnswerRun(content="", status=status, analysis_coverage=parse(payload()))
        assert run.status == status


def test_closed_task_set_matches_approved_contract():
    from webapp.chat_analysis_coverage import AnalysisTaskKind, CoverageStatus
    assert {v.value for v in AnalysisTaskKind} == {
        "quote", "trend", "report_disclosure", "business", "financials", "valuation",
        "industry", "event", "risk", "breadth", "fund_flow",
    }
    assert {v.value for v in CoverageStatus} == {
        "covered", "partial", "unavailable", "needs_clarification",
    }
