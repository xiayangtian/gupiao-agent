from dataclasses import replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

from webapp.chat_facts import derive_index_change_pct
from webapp.chat_followup_evidence import select_followup_evidence
from webapp.chat_models import AnswerRun, Fact, Scope, SourcePolicy, ToolArtifact
from webapp.chat_time import MarketWindow


DAY = date(2026, 11, 12)
NOW = datetime(2026, 11, 12, 17, tzinfo=ZoneInfo("Asia/Shanghai"))
WINDOW = MarketWindow("今日", "explicit", DAY, DAY, None)
POLICY = SourcePolicy(local_pdf=False, historical_analysis=False, market_data=True, web=False)
SCOPE = Scope.whole_corpus(source_policy=POLICY)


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
    baseline = replace(prior.facts[0], evidence_ids=("source-2:sh000001:2026-11-11",), id="fact_baseline_other")
    current = prior.facts[1]
    derived = derive_index_change_pct(current, baseline)
    extra = ToolArtifact("tencent", "kline", as_of="2026-11-12", status="success", source_id="source-2")
    selected = select(replace(prior, facts=(baseline, current, derived),
                              tool_artifacts=prior.tool_artifacts + (extra,)))
    assert all(not fact.derived_from_ids for fact in selected.facts)
    assert baseline.id not in {fact.id for fact in selected.facts}


def test_conflicting_same_period_facts_are_not_inherited():
    prior = previous_run()
    original = prior.facts[1]
    conflicting = replace(original, value=3950, id="fact_conflicting")
    selected = select(replace(prior, facts=prior.facts + (conflicting,)))
    assert not selected.facts
    assert "conflicting_facts" in selected.rejected_reasons


def test_different_subject_or_failed_run_never_inherits():
    prior = previous_run()
    equity = replace(Scope.company_only("600900", "合成公司"), source_policy=POLICY)
    assert not select(prior, current_scope=equity).facts
    assert not select(replace(prior, status="failed")).facts
