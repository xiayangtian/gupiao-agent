import json

import pytest

from webapp.chat_intent import ChatIntentAnalysis, parse_chat_intent_analysis
from webapp.chat_intent_analyzer import ChatIntentAnalysisError, ChatIntentAnalyzer


BASE = {
    "category": "market_analysis",
    "subject_kind": "broad_market",
    "subject_name": "A股",
    "stock_code": "",
    "task_kind": "recap",
    "time_expression": "今天",
    "needs_clarification": False,
    "clarification_question": "",
}


@pytest.mark.parametrize(
    ("category", "subject_kind", "task_kind"),
    [
        ("market_analysis", "equity", "quote"),
        ("market_analysis", "industry", "trend"),
        ("market_analysis", "broad_market", "recap"),
        ("market_analysis", "commodity", "trend"),
        ("market_analysis", "overseas_market", "recap"),
        ("financial_report", "equity", "report_trend"),
        ("financial_knowledge", "none", "explain"),
        ("financial_knowledge", "other", "research"),
        ("non_financial", "none", "none"),
    ],
)
def test_parse_accepts_supported_chat_intent_categories(category, subject_kind, task_kind):
    raw = {
        **BASE,
        "category": category,
        "subject_kind": subject_kind,
        "task_kind": task_kind,
    }
    if category == "non_financial":
        raw.update({"subject_name": "", "time_expression": ""})

    result = parse_chat_intent_analysis(raw)

    assert isinstance(result, ChatIntentAnalysis)
    assert result.category == category
    assert result.subject_kind == subject_kind
    assert result.task_kind == task_kind


def test_parse_preserves_market_entities_for_lowercase_a_share_gold_and_us_market():
    cases = [
        ("分析今日a股行情", "broad_market", "A股"),
        ("分析黄金近期走势", "commodity", "黄金"),
        ("看看美股今天表现", "overseas_market", "美股"),
    ]

    for question, subject_kind, subject_name in cases:
        result = parse_chat_intent_analysis({
            **BASE,
            "subject_kind": subject_kind,
            "subject_name": subject_name,
        })
        assert question
        assert result.category == "market_analysis"
        assert result.subject_kind == subject_kind
        assert result.subject_name == subject_name


@pytest.mark.parametrize("tasks", [
    ["trend", "report_disclosure"],
    ["financials", "valuation"],
])
def test_parse_versioned_compound_tasks_preserves_primary(tasks):
    raw = {**BASE, "version": 1, "task_kinds": tasks}
    raw.pop("task_kind")
    result = parse_chat_intent_analysis(raw)
    assert result.task_kinds == tuple(tasks)
    assert result.task_kind == tasks[0]
    assert parse_chat_intent_analysis({**raw, "task_kind": tasks[0]}) == result


def test_analyzer_accepts_extended_synthetic_response_without_authorizing_sources():
    payload = {**BASE, "version": 1, "task_kinds": ["trend", "report_disclosure"]}
    payload.pop("task_kind")
    result = ChatIntentAnalyzer(lambda *_: json.dumps(payload)).analyze(
        "分析个股走势和第三季度报告披露日期"
    )
    assert result.task_kinds == ("trend", "report_disclosure")
    assert result.task_kind == "trend"


def test_parse_legacy_task_exposes_singleton_without_changing_primary():
    result = parse_chat_intent_analysis(BASE)
    assert result.task_kind == "recap"
    assert result.task_kinds == ("recap",)


def test_intent_context_contract_is_optional_and_validated():
    result = parse_chat_intent_analysis({**BASE, "context_relation": "follow_up", "inherit_fields": ["subject", "market_window"]})
    assert result.context_relation == "follow_up"
    assert result.inherit_fields == ("subject", "market_window")
    assert parse_chat_intent_analysis(BASE).context_relation == "standalone"
    versioned = {**BASE, "version": 1, "task_kinds": ["trend"],
                 "context_relation": "follow_up", "inherit_fields": ["subject"]}
    versioned.pop("task_kind")
    assert parse_chat_intent_analysis(versioned).inherit_fields == ("subject",)
    for changes in (
        {"context_relation": "follow_up"},
        {"context_relation": "other", "inherit_fields": []},
        {"context_relation": "standalone", "inherit_fields": ["subject"]},
        {"context_relation": "follow_up", "inherit_fields": ["source_policy"]},
        {"context_relation": "follow_up", "inherit_fields": ["subject", "subject"]},
        {"context_relation": [], "inherit_fields": []},
    ):
        with pytest.raises(ValueError):
            parse_chat_intent_analysis({**BASE, **changes})


def test_optional_multi_task_suggestions_keep_primary_route_and_validate_categories():
    raw = {**BASE, "requested_tasks": ["trend", "report_disclosure"]}
    result = parse_chat_intent_analysis(raw)
    assert result.task_kind == "recap"
    assert result.requested_tasks == ("trend", "report_disclosure")
    assert parse_chat_intent_analysis(BASE).requested_tasks == ()
    assert parse_chat_intent_analysis({**BASE, "requested_tasks": []}).requested_tasks == ()
    for tasks in ("trend", ["trend", "trend"], ["source_policy"], [None]):
        with pytest.raises(ValueError):
            parse_chat_intent_analysis({**BASE, "requested_tasks": tasks})
    with pytest.raises(ValueError):
        parse_chat_intent_analysis({**BASE, "category": "non_financial", "subject_kind": "none",
                                    "subject_name": "", "task_kind": "none", "requested_tasks": ["trend"]})


@pytest.mark.parametrize("changes", [
    {"version": True}, {"version": 2}, {"version": "1"},
    {"task_kinds": []}, {"task_kinds": "trend"},
    {"task_kinds": ["trend", "trend"]},
    {"task_kinds": ["trend", "unknown"]},
    {"task_kinds": ["trend", None]},
    {"task_kinds": ["trend", {}]},
    {"task_kind": "quote"}, {"reasoning": "synthetic filler"},
])
def test_parse_rejects_invalid_extended_task_contract(changes):
    raw = {**BASE, "version": 1, "task_kinds": ["trend", "report_disclosure"]}
    raw.pop("task_kind")
    with pytest.raises(ValueError):
        parse_chat_intent_analysis({**raw, **changes})


@pytest.mark.parametrize("missing", ["version", "task_kinds", "subject_kind"])
def test_extended_contract_missing_required_fields_fails_closed(missing):
    raw = {**BASE, "version": 1, "task_kinds": ["trend", "report_disclosure"]}
    raw.pop("task_kind")
    raw.pop(missing)
    with pytest.raises(ValueError):
        parse_chat_intent_analysis(raw)


def test_nonfinancial_extended_contract_cannot_hide_secondary_financial_task():
    raw = {**BASE, "category": "non_financial", "subject_kind": "none",
           "version": 1, "task_kinds": ["trend", "valuation"]}
    raw.pop("task_kind")
    with pytest.raises(ValueError):
        parse_chat_intent_analysis(raw)


def test_parse_requires_six_digit_code_or_empty_string():
    for code in ("000001", "600900", ""):
        result = parse_chat_intent_analysis({**BASE, "stock_code": code})
        assert result.stock_code == code

    for code in ("1", "1234567", "600900.SH", 600900, None):
        with pytest.raises(ValueError):
            parse_chat_intent_analysis({**BASE, "stock_code": code})


@pytest.mark.parametrize(
    "changes",
    [
        {"unknown": "extra"},
        {"category": "stock_quote"},
        {"subject_kind": "crypto_exchange"},
        {"task_kind": "buy"},
        {"subject_name": "x" * 257},
        {"time_expression": "x" * 257},
        {"needs_clarification": "false"},
        {"clarification_question": 1},
        {"category": "non_financial", "stock_code": "600900"},
    ],
)
def test_parse_rejects_invalid_or_contradictory_payloads(changes):
    with pytest.raises(ValueError):
        parse_chat_intent_analysis({**BASE, **changes})


def test_unclear_request_requires_a_clarification_question():
    result = parse_chat_intent_analysis({
        **BASE,
        "category": "unclear",
        "subject_kind": "none",
        "subject_name": "",
        "task_kind": "none",
        "needs_clarification": True,
        "clarification_question": "你想了解哪方面？",
    })

    assert result.needs_clarification is True
    assert result.clarification_question == "你想了解哪方面？"

    with pytest.raises(ValueError):
        parse_chat_intent_analysis({
            **BASE,
            "category": "unclear",
            "subject_kind": "none",
            "subject_name": "",
            "task_kind": "none",
            "needs_clarification": True,
            "clarification_question": "",
        })


def test_analyzer_uses_bounded_context_and_parses_structured_model_json():
    calls = []
    payload = {**BASE, "subject_name": "A股"}

    def json_call(system_prompt, user_prompt):
        calls.append((system_prompt, user_prompt))
        return json.dumps(payload, ensure_ascii=False)

    result = ChatIntentAnalyzer(json_call).analyze("分析今日a股行情", context="最近一轮: 用户问大盘")

    assert result.category == "market_analysis"
    assert len(calls) == 1
    system_prompt, user_prompt = calls[0]
    assert "JSON" in system_prompt
    assert "思维链" in system_prompt
    assert "默认 A 股大盘" in system_prompt
    assert "默认今日" in system_prompt
    assert "分析今日a股行情" in user_prompt
    assert "最近一轮: 用户问大盘" in user_prompt
    assert "缺少市场时默认 A 股" in system_prompt
    assert "缺少时间范围时默认今日" in system_prompt
    assert "待澄清槽位" in system_prompt


def test_analyzer_rejects_invalid_json_and_invalid_schema_without_fallback():
    for response in ("not json", json.dumps({**BASE, "category": "stock_quote"})):
        calls = []

        def json_call(system_prompt, user_prompt):
            calls.append(user_prompt)
            return response

        with pytest.raises(ChatIntentAnalysisError):
            ChatIntentAnalyzer(json_call).analyze("分析今日a股行情")
        assert len(calls) == 1


def test_analyzer_normalizes_model_call_errors_without_exposing_raw_exception():
    def json_call(system_prompt, user_prompt):
        raise RuntimeError("provider secret detail")

    with pytest.raises(ChatIntentAnalysisError) as error:
        ChatIntentAnalyzer(json_call).analyze("分析今日a股行情")

    assert "provider secret detail" not in str(error.value)


def test_analyzer_rejects_empty_question_and_bounds_context():
    captured = []

    def json_call(system_prompt, user_prompt):
        captured.append(user_prompt)
        return json.dumps({**BASE, "subject_name": "A股"}, ensure_ascii=False)

    with pytest.raises(ChatIntentAnalysisError):
        ChatIntentAnalyzer(json_call).analyze("  ")
    assert not captured

    ChatIntentAnalyzer(json_call).analyze("分析行情", context="x" * 20_000)
    assert len(captured[0]) < 10_000
