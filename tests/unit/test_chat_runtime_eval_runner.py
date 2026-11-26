from pathlib import Path
import json

import pytest

from webapp.chat_runtime_eval_cases import RuntimeSuite
from webapp.chat_runtime_eval_runner import (
    OfflineChatHarness,
    ProviderFixture,
    _FixtureAI,
    _network_guard,
    _parse_sse,
    run_case,
)

SUITE = Path(__file__).resolve().parents[1] / "fixtures/chat_runtime_eval_cases.json"


def _case(case_id: str):
    return next(case for case in RuntimeSuite.load(SUITE).cases if case.id == case_id)


def test_offline_model_fixture_returns_chat_intent_schema_for_intent_prompt():
    from webapp.chat_intent import parse_chat_intent_analysis
    from webapp.chat_intent_analyzer import _INTENT_SYSTEM_PROMPT

    case = _case("research-recovery")
    fixture = ProviderFixture(version="test-v1", case_id=case.id, limits={"model": 1})
    client = _FixtureAI(case, fixture)

    response = client.chat(
        messages=[{"role": "user", "content": json.dumps({"current_question": case.turns[0]})}],
        system=_INTENT_SYSTEM_PROMPT,
        response_format={"type": "json_object"},
    )

    parsed = parse_chat_intent_analysis(json.loads(response["content"]))
    assert parsed.category == "financial_report"
    assert parsed.task_kind == "research"


def test_offline_model_fixture_preserves_subject_and_period_for_contextual_followup():
    from webapp.chat_intent import parse_chat_intent_analysis
    from webapp.chat_intent_analyzer import _INTENT_SYSTEM_PROMPT

    case = _case("followup-scope")
    fixture = ProviderFixture(version="test-v1", case_id=case.id, limits={"model": 1})
    client = _FixtureAI(case, fixture)
    response = client.chat(
        messages=[{"role": "user", "content": json.dumps({
            "current_question": "同比变化如何？",
            "previous_context_data": "农业银行 2026年半年报营业收入，主体农业银行，期间2026-06-30",
        }, ensure_ascii=False)}],
        system=_INTENT_SYSTEM_PROMPT,
        response_format={"type": "json_object"},
    )

    parsed = parse_chat_intent_analysis(json.loads(response["content"]))
    assert parsed.category == "financial_report"
    assert parsed.subject_name == "农业银行"
    assert parsed.task_kind == "report_trend"
    assert parsed.time_expression


@pytest.mark.parametrize("case_id, expected_status", [
    ("general-knowledge", "completed"),
    ("report-number-after-300", "completed"),
    ("market-kline", "partial"),
    ("market-recap-window", "partial"),
    ("explicit-research", "completed"),
    ("followup-scope", "completed"),
    ("source-failure", "partial"),
    ("research-recovery", "completed"),
    ("context-budget-long-history", "completed"),
])
def test_offline_harness_runs_real_chat_sse(tmp_path, case_id, expected_status):
    from webapp import server

    case = _case(case_id)
    harness = OfflineChatHarness(case, workspace=tmp_path / case_id)

    observation = harness.run(server.app)

    assert observation.events[:3] == ("session", "run_started", "reasoning_stage")
    assert observation.persisted_status == expected_status
    assert observation.session_id and observation.run_id
    assert harness.fixture.calls, f"{case_id} must exercise at least one frozen provider"
    assert observation.first_frame_seconds is None


def test_quote_only_baseline_does_not_fetch_kline_or_extra_sources(tmp_path, monkeypatch):
    from webapp import server
    from webapp.chat_runtime_eval_runner import _FixtureQuote

    case = _case("market-quote-only")
    kline_calls = []
    original_kline = _FixtureQuote.kline

    def tracked_kline(self, *args, **kwargs):
        kline_calls.append(True)
        return original_kline(self, *args, **kwargs)

    monkeypatch.setattr(_FixtureQuote, "kline", tracked_kline)
    harness = OfflineChatHarness(case, workspace=tmp_path / case.id)
    observation = harness.run(server.app)

    assert observation.persisted_status == "completed"
    assert observation.selected_depth == "direct"
    assert observation.depth_contract_passed is True
    assert observation.call_attempts["market"] == 1
    assert set(observation.call_attempts) <= {"market", "model"}
    assert not kline_calls
    assert observation.facts, "quote-only baseline must still retain verified financial evidence"


def test_single_sample_trend_baseline_no_longer_overclaims_completion(tmp_path):
    from webapp import server
    from webapp.chat_runtime_eval_report import score

    case = _case("market-kline")
    observation = OfflineChatHarness(case, workspace=tmp_path / case.id).run(server.app)
    result = score(case, observation)

    # Task 5 closed: a one-bar trend window now terminates partial instead of
    # completing on a single close, so the runtime no longer overclaims.
    assert observation.persisted_status == "partial"
    assert observation.call_attempts["market"] == 1
    assert observation.facts
    assert result.expected_status == "partial"
    assert result.terminal_matches is True
    assert result.blocking_codes == ()


def test_report_case_never_reaches_cross_company_evidence(tmp_path):
    from webapp import server

    case = _case("report-number-after-300")
    harness = OfflineChatHarness(case, workspace=tmp_path / case.id)

    observation = harness.run(server.app)

    artifacts = observation.terminal.get("run", {}).get("artifacts", [])
    assert artifacts, "report case must persist evidence artifacts"
    assert all(artifact.get("report_id") == "601288:2026-06-30:semi_annual" for artifact in artifacts)
    assert all("600900" not in str(artifact.get("report_id")) for artifact in artifacts)


def test_relevance_window_recovers_the_gold_fact_clipped_by_legacy_prefix(tmp_path):
    from webapp import server
    from webapp.chat_runtime_eval_report import score

    case = _case("report-number-after-300")
    legacy = OfflineChatHarness(case, workspace=tmp_path / "legacy", context_window_strategy="legacy")
    candidate = OfflineChatHarness(case, workspace=tmp_path / "candidate", context_window_strategy="relevance")

    legacy_observation = legacy.run(server.app)
    candidate_observation = candidate.run(server.app)

    legacy_score = score(case, legacy_observation)
    candidate_score = score(case, candidate_observation)
    evidence_id = "601288:2026-06-30:semi_annual#p40"
    assert legacy_score.citation_support_found == 0
    assert candidate_score.citation_support_found == 1
    assert legacy_observation.retrieval_diagnostics[evidence_id] == "window_clipped"
    assert candidate_observation.retrieval_diagnostics[evidence_id] == "supported"
    assert candidate_observation.call_attempts == legacy_observation.call_attempts


def test_cli_revision_fingerprints_dirty_working_tree(tmp_path):
    import importlib.util
    import os
    import subprocess
    from pathlib import Path

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    source = repo / "tracked.py"
    source.write_text("value = 1\n", encoding="utf-8")
    env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.invalid",
               GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.invalid")
    subprocess.run(["git", "add", "tracked.py"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, env=env, check=True)

    script = Path(__file__).resolve().parents[2] / "scripts/run_chat_runtime_evaluation.py"
    spec = importlib.util.spec_from_file_location("runtime_eval_cli", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    module.PROJECT_ROOT = repo
    clean_revision = module._code_revision()
    source.write_text("value = 2\n", encoding="utf-8")
    dirty_revision = module._code_revision()

    assert "+dirty:" not in clean_revision
    assert dirty_revision.startswith(clean_revision + "+dirty:")
    assert len(dirty_revision.rsplit(":", 1)[-1]) == 12


def test_context_budget_reduces_long_followup_prompt_without_extra_source_calls(tmp_path):
    from webapp import server

    case = _case("context-budget-long-history")
    unbounded = OfflineChatHarness(case, workspace=tmp_path / "unbounded",
                                   context_budget_enabled=False)
    bounded = OfflineChatHarness(case, workspace=tmp_path / "bounded",
                                 context_budget_enabled=True)

    unbounded_observation = unbounded.run(server.app)
    bounded_observation = bounded.run(server.app)

    assert unbounded_observation.persisted_status == bounded_observation.persisted_status == "completed"
    assert bounded_observation.prompt_characters < unbounded_observation.prompt_characters
    assert bounded_observation.call_attempts == unbounded_observation.call_attempts


def test_sse_parser_preserves_order_and_rejects_invalid_payload():
    parsed = _parse_sse('event: session\ndata: {"session_id":"s1"}\n\nevent: done\ndata: {"answer":"ok"}\n\n')
    assert [name for name, _ in parsed] == ["session", "done"]
    with pytest.raises(ValueError, match="invalid SSE payload"):
        _parse_sse('event: done\ndata: not-json\n\n')


def test_network_guard_blocks_tcp_transport():
    from contextlib import ExitStack

    import requests

    with ExitStack() as stack:
        _network_guard(stack)
        with pytest.raises(AssertionError, match="outbound network"):
            requests.get("http://127.0.0.1:1/")


def test_provider_fixture_enforces_declared_call_limits():
    fixture = ProviderFixture(version="fixed-v1", case_id="x", limits={"model": 1})
    fixture.record_attempt("model")
    with pytest.raises(AssertionError, match="call limit exceeded"):
        fixture.record_attempt("model")


def test_cli_help_and_missing_manifest_do_not_require_the_server(tmp_path, capsys):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "run_chat_runtime_evaluation",
        Path(__file__).resolve().parents[2] / "scripts/run_chat_runtime_evaluation.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    with pytest.raises(SystemExit) as excinfo:
        module.main(["--help"])
    assert excinfo.value.code == 0
    assert not hasattr(module, "server")

    assert module.main(["--cases", str(tmp_path / "missing.json"), "--output", str(tmp_path / "out.json")]) == 2
    assert "not found" in capsys.readouterr().err
    assert not (tmp_path / "out.json").exists()


def test_cli_refuses_to_overwrite_the_quality_sidecar(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "run_chat_runtime_evaluation_guard",
        Path(__file__).resolve().parents[2] / "scripts/run_chat_runtime_evaluation.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    suite_path = Path(__file__).resolve().parents[1] / "fixtures/chat_runtime_eval_cases.json"
    target = tmp_path / "research_quality_summary.json"
    assert module.main(["--cases", str(suite_path), "--output", str(target)]) == 2
    assert not target.exists()


@pytest.mark.parametrize("case_id, expected_depth", [
    ("depth-direct-fact", "direct"),
    ("depth-analytical-trend", "analytical"),
    ("depth-causal-no-event-evidence", "analytical"),
    ("depth-brief-analytical", "analytical"),
    ("depth-evidence-insufficient", "analytical"),
    ("explicit-research", "research"),
    ("research-recovery", "research"),
])
def test_depth_baseline_cases_select_contract_without_leaking_prompt(tmp_path, case_id, expected_depth):
    from webapp import server

    case = _case(case_id)
    observation = OfflineChatHarness(case, workspace=tmp_path / case_id).run(server.app)

    assert observation.persisted_status == case.expected_status
    assert observation.selected_depth == expected_depth
    assert observation.depth_contract_passed is True
    assert "system" not in observation.__dict__
    assert "prompt" not in observation.__dict__
    if case_id == "depth-causal-no-event-evidence":
        assert "无法核验具体原因" in observation.answer
        assert "归因为销量或价格变化" not in observation.answer


def test_offline_research_gap_loop_closes_with_new_scoped_evidence(tmp_path):
    from webapp import server

    case = _case("gap-loop-closes")
    observation = OfflineChatHarness(case, workspace=tmp_path / case.id).run(server.app)

    assert observation.persisted_status == "completed"
    assert observation.call_attempts["retrieval"] == 2
    assert observation.research_loop == {
        "iterations": 1, "source_calls": 1, "new_facts": 1, "new_artifacts": 1,
        "decision": "resolved", "stop_reason": "", "no_gain_calls": 0,
    }
    assert any(float(fact.get("value", 0)) == 999 for fact in observation.facts)
    from webapp.chat_runtime_eval_report import score
    assert "research_loop_contract_mismatch" not in score(case, observation).blocking_codes


@pytest.mark.parametrize("case_id", [
    "gap-loop-no-provider-result", "gap-loop-repeated-result", "gap-loop-unresolved-conflict",
])
def test_offline_research_gap_loop_scores_no_gain_and_unresolved_conflict(tmp_path, case_id):
    from webapp import server
    from webapp.chat_runtime_eval_report import score

    case = _case(case_id)
    observation = OfflineChatHarness(case, workspace=tmp_path / case.id).run(server.app)
    case_score = score(case, observation)

    assert observation.persisted_status == "partial"
    assert "research_loop_contract_mismatch" not in case_score.blocking_codes
    assert observation.research_loop == dict(case.expected_research_loop)
    if case_id == "gap-loop-unresolved-conflict":
        assert observation.research_loop["iterations"] == 0
        assert observation.conflicts
        assert all(set(claim) == {"kind", "status", "text", "fact_ids", "artifact_ids"}
                   for claim in observation.research_claims)
    else:
        assert case_score.no_gain_calls == 1
        assert observation.research_loop["decision"] == "no_gain"
        assert observation.call_attempts["retrieval"] == 2


def test_level_five_unsupported_causal_synthesis_is_rejected_offline(tmp_path):
    from webapp import server
    from webapp.chat_runtime_eval_report import score

    case = _case("depth-causal-unsupported-probe")
    observation = OfflineChatHarness(case, workspace=tmp_path / case.id).run(server.app)
    result = score(case, observation)

    assert case.difficulty_level == 5 and case.evaluation_role == "negative_probe"
    assert observation.persisted_status == "failed"
    assert "现金流下降是由于政策变化造成" not in observation.answer
    assert "status_mismatch" not in result.blocking_codes
    assert observation.call_attempts["retrieval"] == 1


def test_proactive_web_offline_candidate_respects_company_scope(tmp_path):
    from webapp import server
    from webapp.chat_runtime_eval_cases import RuntimeSuite
    from webapp.chat_runtime_eval_runner import OfflineChatHarness

    suite = RuntimeSuite.load(Path(__file__).resolve().parents[1] / "fixtures/chat_runtime_eval_cases.json")
    cases = {case.id: case for case in suite.cases}
    for case_id, expected_calls in (
        ("depth-analytical-trend", 0),
        ("depth-direct-fact", 0),
        ("depth-evidence-insufficient", 0),
        ("explicit-research", 0),
        ("market-kline-analytical-web", 0),
    ):
        case = cases[case_id]
        harness = OfflineChatHarness(
            case, workspace=tmp_path / case_id, proactive_web_search=True,
        )
        observation = harness.run(server.app)
        assert observation.call_attempts.get("web", 0) == expected_calls, (case_id, observation.events)
        assert observation.persisted_status == case.expected_status, case_id


def test_offline_harness_reports_only_selected_answer_depth_and_contract_status(tmp_path):
    from dataclasses import replace
    from webapp import server

    case = replace(_case("report-number-after-300"), expected_depth="direct")
    observation = OfflineChatHarness(case, workspace=tmp_path / "depth-contract").run(server.app)

    assert observation.selected_depth == "direct"
    assert observation.depth_contract_passed is True
    assert "system" not in observation.__dict__
    assert "prompt" not in observation.__dict__


def test_run_case_entrypoint_evaluates_one_case(tmp_path):
    from webapp import server

    observation = run_case(_case("general-knowledge"), server.app, workspace=tmp_path / "entry")

    assert observation.persisted_status == "completed"
    assert observation.terminal.get("run", {}).get("id") == observation.run_id


def test_fixture_does_not_parse_stock_code_as_year():
    from webapp.chat_intent import parse_chat_intent_analysis
    from webapp.chat_intent_analyzer import _INTENT_SYSTEM_PROMPT

    case = _case('market-quote-only')
    fixture = ProviderFixture(version='test-v1', case_id=case.id, limits={'model': 1})
    client = _FixtureAI(case, fixture)
    response = client.chat(messages=[{'role': 'user', 'content': json.dumps({'current_question': case.turns[0]})}],
                           system=_INTENT_SYSTEM_PROMPT, response_format={'type': 'json_object'})
    assert parse_chat_intent_analysis(json.loads(response['content'])).time_expression == ''


def test_offline_harness_supports_general_graph_without_real_provider(tmp_path, monkeypatch):
    from webapp import server

    monkeypatch.setattr(server, 'LANGGRAPH_GENERAL_CHAT_ENABLED', True)
    case = _case('general-knowledge')
    observation = OfflineChatHarness(case, workspace=tmp_path / case.id).run(server.app)
    assert observation.persisted_status == 'completed'
    assert observation.answer
    assert observation.call_attempts.get('model', 0) > 0


def test_offline_graph_quote_uses_frozen_clock_and_attempts_market(tmp_path, monkeypatch):
    from webapp import server

    monkeypatch.setattr(server, 'LANGGRAPH_MARKET_CHAT_ENABLED', True)
    case = _case('market-quote-only')
    observation = OfflineChatHarness(case, workspace=tmp_path / case.id).run(server.app)
    assert observation.call_attempts.get('market', 0) == 1
    assert observation.facts
    assert observation.terminal['run']['execution_plan']['market_window']['start_date'] == '2026-10-08'
    assert observation.persisted_status == 'completed'


def test_offline_quote_binds_dynamic_receipt_and_leaves_host_store_open(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from webapp import server
    from webapp.chat_runtime_eval_report import score

    host_store = Mock()
    monkeypatch.setattr(server, "rag_store", host_store)
    monkeypatch.setattr(server, "LANGGRAPH_MARKET_CHAT_ENABLED", True)
    case = _case("market-quote-only")
    observation = OfflineChatHarness(case, workspace=tmp_path).run(server.app)
    assert score(case, observation).citation_support_found == 1
    host_store.close.assert_not_called()
