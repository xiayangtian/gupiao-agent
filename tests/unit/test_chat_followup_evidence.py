from dataclasses import replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

from webapp.chat_facts import derive_index_change_pct
from webapp.chat_followup_evidence import select_followup_evidence, select_session_followup_evidence
from webapp.chat_models import AnswerRun, Fact, Scope, SourcePolicy, ToolArtifact
from webapp.chat_time import MarketWindow
from webapp.evidence_identity import make_fact_id


DAY = date(2026, 11, 12)
NOW = datetime(2026, 11, 12, 17, tzinfo=ZoneInfo("Asia/Shanghai"))
WINDOW = MarketWindow("今日", "explicit", DAY, DAY, None)
POLICY = SourcePolicy(local_pdf=False, historical_analysis=False, market_data=True, web=False)
SCOPE = Scope.whole_corpus(source_policy=POLICY)


def reidentify(fact):
    return replace(fact, id=make_fact_id(
        fact.metric, fact.value, fact.unit, fact.period, fact.period_kind, fact.entity_scope,
        fact.company_code, fact.evidence_ids, source_category=fact.source_category,
        derived_from_ids=fact.derived_from_ids, formula=fact.formula,
    ))


def previous_run():
    prior = Fact("index_close", 4000, "点", "2026-11-11", "daily", "index", "sh000001",
                 "tool", ("source-1:sh000001:2026-11-11",), "reference", "2026-11-12",
                 source_category="market")
    current = Fact("index_close", 3960, "点", "2026-11-12", "daily", "index", "sh000001",
                   "tool", ("source-1:sh000001:2026-11-12",), "reference", "2026-11-12",
                   source_category="market")
    derived = derive_index_change_pct(current, prior)
    return AnswerRun(
        id="prior", content="不可信的正文 9999点", status="partial", scope=SCOPE,
        facts=(prior, current, derived),
        tool_artifacts=(ToolArtifact("tencent", "kline", as_of="2026-11-12",
                                     status="success", source_id="source-1"),),
        execution_plan={"source_mode": "market_recap", "market_window": {
            "kind": "explicit", "label": "今日", "start_date": "2026-11-12",
            "end_date": "2026-11-12", "trading_days": None, "timezone": "Asia/Shanghai"}},
    )


def select(run, **overrides):
    params = dict(current_scope=SCOPE, requested_period=None, window=WINDOW,
                  allowed_source_kinds=frozenset({"market_indices"}), now=NOW,
                  refresh_current=False)
    params.update(overrides)
    return select_followup_evidence(run, **params)


def test_same_session_authorized_window_retains_complete_lineage():
    prior = previous_run()
    result = select(prior)
    assert result.origin_run_id == "prior"
    assert {fact.id for fact in result.facts} == {fact.id for fact in prior.facts}
    assert result.tool_artifacts == prior.tool_artifacts
    assert all(fact.value != 9999 for fact in result.facts)


def test_disallowed_market_new_window_or_refresh_rejects_old_facts():
    prior = previous_run()
    assert not select(prior, allowed_source_kinds=frozenset({"web_search"})).facts
    assert not select(prior, current_scope=replace(SCOPE, source_policy=SourcePolicy.local_only())).facts
    assert not select(prior, refresh_current=True).facts
    other = MarketWindow("明日", "explicit", date(2026, 11, 13), date(2026, 11, 13), None)
    assert not select(prior, window=other).facts


def test_failed_source_and_missing_parent_cannot_support_derived_facts():
    prior = previous_run()
    bad_source = replace(prior.tool_artifacts[0], status="failed")
    assert not select(replace(prior, tool_artifacts=(bad_source,))).facts
    without_parent = replace(prior, facts=prior.facts[1:])
    selected = select(without_parent)
    assert all(not fact.derived_from_ids for fact in selected.facts)


def test_derived_comparison_with_different_source_id_is_not_inherited():
    prior = previous_run()
    baseline = reidentify(replace(prior.facts[0], evidence_ids=("source-2:sh000001:2026-11-11",)))
    current = prior.facts[1]
    derived = reidentify(replace(prior.facts[2], derived_from_ids=(current.id, baseline.id),
                                 evidence_ids=current.evidence_ids + baseline.evidence_ids))
    extra = ToolArtifact("tencent", "kline", as_of="2026-11-12", status="success", source_id="source-2")
    selected = select(replace(prior, facts=(baseline, current, derived),
                              tool_artifacts=prior.tool_artifacts + (extra,)))
    assert all(not fact.derived_from_ids for fact in selected.facts)
    assert baseline.id not in {fact.id for fact in selected.facts}


def test_tampered_derived_value_is_not_inherited_even_with_recomputed_id():
    prior = previous_run()
    altered = reidentify(replace(prior.facts[2], value=99))
    result = select(replace(prior, facts=prior.facts[:2] + (altered,)))
    assert altered.id not in {fact.id for fact in result.facts}
    assert prior.facts[1].id in {fact.id for fact in result.facts}


def test_derived_fact_with_falsified_formula_is_not_inherited():
    prior = previous_run()
    altered = reidentify(replace(prior.facts[2], formula='incorrect formula'))
    result = select(replace(prior, facts=prior.facts[:2] + (altered,)))
    assert altered.id not in {fact.id for fact in result.facts}


def test_session_selection_never_loads_a_run_from_another_session():
    prior = previous_run()
    messages = [{"role": "user", "content": "分析A股行情"},
                {"role": "assistant", "content": prior.content, "run": prior.to_dict()}]
    kwargs = dict(current_scope=SCOPE, requested_period=None, window=WINDOW,
                  allowed_source_kinds=frozenset({"market_indices"}), now=NOW, refresh_current=False)
    assert select_session_followup_evidence(messages, origin_run_id="prior", **kwargs).facts
    assert not select_session_followup_evidence([], origin_run_id="prior", **kwargs).facts
    assert not select_session_followup_evidence(messages, origin_run_id="other-session", **kwargs).facts
    assert not select_session_followup_evidence(messages + [messages[-1]], origin_run_id="prior", **kwargs).facts


def test_tampered_fact_identity_cannot_be_inherited():
    prior = previous_run()
    tampered = replace(prior.facts[1], value=1)
    result = select(replace(prior, facts=(tampered,)))
    assert not result.facts


def test_conflicting_same_period_facts_are_not_inherited():
    prior = previous_run()
    original = prior.facts[1]
    conflicting = reidentify(replace(original, value=3950))
    selected = select(replace(prior, facts=prior.facts + (conflicting,)))
    assert not selected.facts
    assert "conflicting_facts" in selected.rejected_reasons


def test_different_subject_or_failed_run_never_inherits():
    prior = previous_run()
    equity = replace(Scope.company_only("600900", "合成公司"), source_policy=POLICY)
    assert not select(prior, current_scope=equity).facts
    assert not select(replace(prior, status="failed")).facts


def test_intraday_snapshot_must_be_complete_recent_and_before_the_same_close():
    from datetime import timedelta
    from webapp.chat_followup_evidence import InheritedEvidence, reusable_daily_index_sources

    observed = NOW.replace(hour=11)
    original = previous_run()
    facts, tools = [], []
    for symbol in ("sh000001", "sz399001", "sz399006", "sh000688"):
        tools.append(replace(original.tool_artifacts[0], source_id=symbol, fetched_at=observed.isoformat()))
        for fact in original.facts[:2]:
            facts.append(reidentify(replace(fact, company_code=symbol, evidence_ids=(f"{symbol}:{fact.period}",))))
    evidence = InheritedEvidence("prior", tuple(facts), (), tuple(tools), ())
    assert len(reusable_daily_index_sources(evidence, DAY, observed + timedelta(minutes=1))) == 4
    assert not reusable_daily_index_sources(evidence, DAY, observed + timedelta(minutes=3))
    assert not reusable_daily_index_sources(evidence, DAY, NOW)
    assert not reusable_daily_index_sources(replace(evidence, tool_artifacts=tuple(tools[:3])), DAY, observed)
