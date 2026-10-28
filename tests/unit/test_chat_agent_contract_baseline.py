"""Synthetic, offline migration contract baseline for the web-facing Agent."""

import json
from pathlib import Path
import re

import pytest

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/chat_agent_contract_cases.json"
_CASE_KEYS = {
    "case_id", "question", "scope", "intent", "allowed_tools",
    "terminal_status", "required_events", "forbidden_events", "persistence_contract",
}
_STATUSES = {"completed", "partial", "stopped", "failed", "waiting_consent"}
_EVENTS = {
    "done", "error", "stopped", "tool_call", "tool_result", "reasoning_stage",
    "supplement_needed", "clarification_required",
}
_SECRET_PATTERNS = (
    re.compile(r"(?i)sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{12,}"),
    re.compile(r"(?i)(api[_-]?key|authorization)\s*[:=]"),
)


def _load_cases(path: Path = FIXTURE):
    raw = json.loads(path.read_text(encoding="utf-8"))
    if set(raw) != {"schema_version", "suite_id", "cases"}:
        raise ValueError("unsupported contract fixture fields")
    if raw["schema_version"] != 1 or raw["suite_id"] != "chat-agent-contract-v1":
        raise ValueError("unsupported contract fixture version")
    cases = raw["cases"]
    if not isinstance(cases, list) or not cases:
        raise ValueError("contract fixture cases must be a non-empty list")
    ids = set()
    normalized = []
    for case in cases:
        if not isinstance(case, dict) or set(case) - _CASE_KEYS:
            raise ValueError("contract case contains unsupported fields")
        required = _CASE_KEYS - {"persistence_contract"}
        if not required.issubset(case):
            raise ValueError("contract case is missing required fields")
        case_id = case["case_id"]
        if not isinstance(case_id, str) or not case_id or case_id in ids:
            raise ValueError("contract case IDs must be non-empty and unique")
        ids.add(case_id)
        if not isinstance(case["terminal_status"], str) or case["terminal_status"] not in _STATUSES:
            raise ValueError("invalid terminal_status")
        if not isinstance(case["question"], str) or not isinstance(case["intent"], str):
            raise ValueError("contract question and intent must be strings")
        scope = case["scope"]
        if scope is not None and (not isinstance(scope, dict) or set(scope) != {"mode", "companies"}):
            raise ValueError("contract scope must be null or a bounded scope summary")
        if not isinstance(case["allowed_tools"], list) or not all(isinstance(tool, str) for tool in case["allowed_tools"]):
            raise ValueError("allowed_tools must be a list of strings")
        event_lists = (case["required_events"], case["forbidden_events"])
        if not all(isinstance(items, list) and all(isinstance(item, str) for item in items) for items in event_lists):
            raise ValueError("contract events must be lists of strings")
        events = case["required_events"] + case["forbidden_events"]
        if not set(events) <= _EVENTS:
            raise ValueError("contract case contains unsupported event names")
        if set(case["required_events"]) & set(case["forbidden_events"]):
            raise ValueError("event cannot be both required and forbidden")
        normalized.append(case)
    return normalized


def test_contract_baseline_covers_required_legacy_behaviors():
    cases = {case["case_id"]: case for case in _load_cases()}
    assert set(cases) == {
        "general-rag-success",
        "market-quote-verified-success",
        "market-trend-partial-coverage",
        "market-recap-no-event-attribution-evidence",
        "market-source-unavailable-partial",
        "scope-clarification-no-source-call",
        "explicit-cancel-stops-run",
        "sse-disconnect-persists-once",
    }
    assert cases["general-rag-success"]["terminal_status"] == "completed"
    assert cases["market-quote-verified-success"]["terminal_status"] == "completed"
    assert cases["market-trend-partial-coverage"]["terminal_status"] == "partial"
    assert cases["market-recap-no-event-attribution-evidence"]["terminal_status"] == "partial"
    assert cases["market-source-unavailable-partial"]["terminal_status"] == "partial"
    assert cases["scope-clarification-no-source-call"]["allowed_tools"] == []
    assert cases["explicit-cancel-stops-run"]["required_events"] == ["stopped"]
    assert cases["sse-disconnect-persists-once"]["persistence_contract"] == "exactly_once_after_detach"


def test_contract_fixture_is_synthetic_and_contains_no_secrets_or_private_run_ids():
    text = FIXTURE.read_text(encoding="utf-8")
    assert "SYNTHETIC:" in text
    assert "session_id" not in text and "run_id" not in text and "thread_id" not in text
    assert all(not pattern.search(text) for pattern in _SECRET_PATTERNS)
    for case in _load_cases():
        assert case["question"].startswith("SYNTHETIC:")
        if case["case_id"] == "scope-clarification-no-source-call":
            assert case["scope"] is None
        else:
            assert set(case["scope"]) == {"mode", "companies"}


def test_contract_loader_rejects_unknown_fields_and_duplicate_case_ids(tmp_path):
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["cases"][0]["unexpected"] = "silently ignored"
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported fields"):
        _load_cases(path)

    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["cases"].append(dict(raw["cases"][0]))
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="unique"):
        _load_cases(path)
