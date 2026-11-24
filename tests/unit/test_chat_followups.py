import json

from webapp.chat_followups import (
    build_previous_turn_context, fallback_search_query, is_context_only_followup,
)
from webapp.chat_models import AnswerRun, CompanyRef, Fact, Scope


def _run_dict():
    run = AnswerRun(
        content="长江电力近五日收盘价采样显示上涨。",
        status="completed",
        scope=Scope.company_only("600900", "长江电力"),
        facts=(Fact(
            metric="price", value=29.38, unit="元/股", period="2026-10-12",
            period_kind="daily", entity_scope="security", company_code="600900",
            source_type="tool", evidence_ids=("source-1",), verification="reference",
            as_of="2026-10-12", source_category="market",
        ),),
        execution_plan={
            "source_mode": "external_market", "steps": [{"kind": "market_kline"}],
            "market_window": {"kind": "rolling_trading_days", "label": "近5交易日",
                              "start_date": None, "end_date": "2026-10-12", "trading_days": 5,
                              "timezone": "Asia/Shanghai"},
        },
        tool_artifacts=(),
        id="previous-run",
    )
    return run.to_dict()


def test_previous_turn_context_uses_latest_valid_run_and_excludes_internal_fields():
    messages = [
        {"role": "user", "content": "旧问题，不应进入上下文"},
        {"role": "assistant", "content": "旧回答", "run": _run_dict()},
        {"role": "user", "content": "分析长江电力近五个交易日走势"},
        {"role": "assistant", "content": "长江电力近五日收盘价采样显示上涨。", "run": _run_dict()},
    ]

    context = build_previous_turn_context(messages)

    assert context is not None
    assert context.question == "分析长江电力近五个交易日走势"
    assert context.answer == "长江电力近五日收盘价采样显示上涨。"
    assert context.run_id == "previous-run"
    assert context.market_window["label"] == "近5交易日"
    prompt = context.to_prompt_text()
    assert "600900" in prompt and "29.38" in prompt and "market_kline" in prompt
    assert "旧问题" not in prompt
    assert "reasoning" not in prompt.casefold()
    assert "raw_arguments" not in prompt


def test_followup_context_retains_fiscal_period_across_multiple_same_company_turns():
    messages = [
        {"role": "user", "content": "分析长江电力2025年财报"},
        {"role": "assistant", "content": "已分析", "run": _run_dict()},
        {"role": "user", "content": "它的营收呢"},
        {"role": "assistant", "content": "已回答", "run": _run_dict()},
    ]
    assert build_previous_turn_context(messages).financial_period == '2025年'


def test_followup_context_does_not_inherit_fiscal_period_across_company_change():
    first = _run_dict()
    second = _run_dict()
    second['scope'] = Scope.company_only('600519', '贵州茅台').to_dict()
    messages = [
        {"role": "user", "content": "分析长江电力2025年财报"},
        {"role": "assistant", "content": "已分析", "run": first},
        {"role": "user", "content": "换成贵州茅台"},
        {"role": "assistant", "content": "已切换", "run": second},
    ]
    assert build_previous_turn_context(messages).financial_period is None


def test_market_year_does_not_become_a_financial_report_period():
    context = build_previous_turn_context([
        {"role": "user", "content": "长江电力2025年股价走势"},
        {"role": "assistant", "content": "行情", "run": _run_dict()},
    ])
    assert context.financial_period is None


def test_previous_turn_context_is_bounded_and_ignores_missing_or_invalid_runs():
    long_answer = "回答" * 5000
    valid = {"role": "assistant", "content": long_answer, "run": _run_dict()}
    messages = [{"role": "user", "content": "问题"}, valid]
    context = build_previous_turn_context(messages)
    assert context is not None
    assert len(context.answer) <= 1000
    assert len(context.to_prompt_text()) <= 4000
    json.loads(context.to_prompt_text())

    dense_run = _run_dict()
    dense_run["facts"] = dense_run["facts"] * 12
    dense_run["tool_artifacts"] = [{
        "provider": "web", "tool_name": "web_search", "status": "success", "as_of": "2026-10-12",
        "arguments_summary": json.dumps({"query": "词" * 300}, ensure_ascii=False),
    }] * 8
    dense_context = build_previous_turn_context([
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": long_answer, "run": dense_run},
    ])
    assert dense_context is not None
    assert len(dense_context.to_prompt_text()) <= 4000
    json.loads(dense_context.to_prompt_text())

    assert build_previous_turn_context([{"role": "user", "content": "问题"}]) is None
    assert build_previous_turn_context([
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": "答", "run": {"status": "unknown"}},
    ]) is None


def test_context_budget_handles_oversized_prior_window_without_crashing():
    run = _run_dict()
    run['execution_plan']['market_window']['label'] = '很长' * 5000
    context = build_previous_turn_context([
        {'role': 'user', 'content': '走势'},
        {'role': 'assistant', 'content': '回答', 'run': run},
    ])
    assert len(context.to_prompt_text()) <= 4000


def test_previous_company_context_survives_its_own_scope_clarification_for_retry():
    messages = [
        {"role": "user", "content": "分析长江电力近五个交易日走势"},
        {"role": "assistant", "content": "长江电力近五日行情。", "run": _run_dict()},
        {"role": "user", "content": "分析一下后面的走势会如何，目前算在低点吗"},
        {"role": "assistant", "content": "请明确公司名称或 6 位股票代码后再查询。",
         "run": AnswerRun(content="请明确公司名称或 6 位股票代码后再查询。", status="completed").to_dict()},
    ]

    context = build_previous_turn_context(messages)

    assert context is not None
    assert context.subject == "长江电力"
    assert context.run_id == "previous-run"


def test_scope_clarification_does_not_restore_context_for_different_explicit_stock():
    messages = [
        {"role": "user", "content": "分析长江电力近五个交易日走势"},
        {"role": "assistant", "content": "长江电力近五日行情。", "run": _run_dict()},
        {"role": "user", "content": "分析600001后续走势"},
        {"role": "assistant", "content": "请明确公司名称或 6 位股票代码后再查询。"},
    ]

    assert build_previous_turn_context(messages) is None


def test_unrelated_preflight_answer_does_not_reuse_old_company_context():
    messages = [
        {"role": "user", "content": "分析长江电力近五个交易日走势"},
        {"role": "assistant", "content": "长江电力近五日行情。", "run": _run_dict()},
        {"role": "user", "content": "写一首诗"},
        {"role": "assistant", "content": "当前只回答金融相关问题。"},
    ]

    assert build_previous_turn_context(messages) is None


def test_search_query_fallback_resolves_only_explicit_previous_subject_references():
    context = build_previous_turn_context([
        {"role": "user", "content": "分析长江电力近五个交易日走势"},
        {"role": "assistant", "content": "长江电力行情。", "run": _run_dict()},
    ])

    assert fallback_search_query("那上涨原因呢？", context) == "长江电力 那上涨原因呢？"
    assert fallback_search_query("查询比亚迪最新公告", context) == "查询比亚迪最新公告"
    assert fallback_search_query("这只股票相关公告", None) == "这只股票相关公告"


def test_only_previous_result_display_questions_take_context_only_path():
    context = build_previous_turn_context([
        {"role": "user", "content": "分析长江电力走势"},
        {"role": "assistant", "content": "答案", "run": _run_dict()},
    ])

    assert is_context_only_followup("这个为什么没画图？", context)
    assert is_context_only_followup("刚才那张图怎么没有显示", context)
    assert not is_context_only_followup("长江电力股价为什么涨了？", context)
    assert not is_context_only_followup("A 股今天为什么上涨？", context)
    assert not is_context_only_followup("这个为什么没画图？", None)
