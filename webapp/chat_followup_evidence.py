"""Select historical market evidence without treating assistant prose as a source.

This selector does not authorize source calls or publish an answer. Its caller must
load the run from the same server-owned session and explicitly opt in to reuse.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from webapp.source_runtime import SourceCoverage, SourceResult
from collections.abc import Mapping, Sequence

from webapp.chat_facts import detect_conflicts
from webapp.chat_models import AnswerRun, EvidenceArtifact, Fact, Scope, ToolArtifact
from webapp.chat_request_resolution import _restore_window
from webapp.chat_time import MarketWindow
from webapp.chat_verifier import _scoped_facts
from webapp.evidence_identity import make_fact_id


@dataclass(frozen=True)
class InheritedEvidence:
    origin_run_id: str
    facts: tuple[Fact, ...]
    artifacts: tuple[EvidenceArtifact, ...]
    tool_artifacts: tuple[ToolArtifact, ...]
    rejected_reasons: tuple[str, ...]


def select_session_followup_evidence(
    messages: Sequence[Mapping[str, object]], *, origin_run_id: str,
    current_scope: Scope, requested_period: str | None, window: MarketWindow | None,
    allowed_source_kinds: frozenset[str], now: datetime, refresh_current: bool,
) -> InheritedEvidence:
    """Select a run exclusively from a caller-supplied, server-owned session snapshot."""
    if (not isinstance(messages, Sequence) or isinstance(messages, (str, bytes))
            or not isinstance(origin_run_id, str) or not origin_run_id):
        return InheritedEvidence("", (), (), (), ("invalid_session_context",))
    assistants = [item for item in messages if isinstance(item, Mapping)
                  and item.get("role") == "assistant"][-4:]
    matches = [item["run"] for item in assistants if isinstance(item.get("run"), Mapping)
               and item["run"].get("id") == origin_run_id]
    if len(matches) != 1:
        return InheritedEvidence("", (), (), (), ("run_not_unique_in_session",))
    try:
        previous = AnswerRun.from_dict(matches[0])
    except (TypeError, ValueError, KeyError):
        return InheritedEvidence("", (), (), (), ("invalid_previous_run",))
    return select_followup_evidence(
        previous, current_scope=current_scope, requested_period=requested_period,
        window=window, allowed_source_kinds=allowed_source_kinds, now=now,
        refresh_current=refresh_current,
    )


def select_followup_evidence(
    previous: AnswerRun, *, current_scope: Scope, requested_period: str | None,
    window: MarketWindow | None, allowed_source_kinds: frozenset[str],
    now: datetime, refresh_current: bool,
) -> InheritedEvidence:
    """Return only same-scope market facts with complete, verifiable source lineage."""
    def reject(reason: str) -> InheritedEvidence:
        return InheritedEvidence(previous.id, (), (), (), (reason,))

    if (not isinstance(previous, AnswerRun) or not previous.id
            or previous.status not in {"completed", "partial"} or previous.scope is None):
        return reject("previous_run_unusable")
    if (not isinstance(now, datetime) or not isinstance(window, MarketWindow)
            or window.start_date is None or window.end_date is None or refresh_current):
        return reject("window_requires_refresh")
    if requested_period and requested_period not in {
        window.start_date.isoformat(),
        f"{window.start_date.isoformat()}至{window.end_date.isoformat()}",
    }:
        return reject("requested_period_mismatch")
    if (not previous.scope.source_policy.market_data or not current_scope.source_policy.market_data
            or not allowed_source_kinds.intersection({"market_indices", "market_kline", "market_quote"})):
        return reject("market_not_authorized")
    if (previous.scope.mode != current_scope.mode
            or tuple(company.code for company in previous.scope.companies)
            != tuple(company.code for company in current_scope.companies)):
        return reject("subject_mismatch")
    plan = previous.execution_plan or {}
    if plan.get("source_mode") not in {"market_recap", "external_market"}:
        return reject("not_market_run")
    prior_window = _restore_window(plan.get("market_window"))
    if (prior_window is None or prior_window.kind != window.kind
            or prior_window.start_date != window.start_date
            or prior_window.end_date != window.end_date
            or prior_window.trading_days != window.trading_days):
        return reject("window_mismatch")
    candidates = tuple(fact for fact in previous.facts[:256] if fact.id
                       and fact.source_category == "market"
                       and fact.verification in {"reference", "verified"})
    tools = tuple(tool for tool in previous.tool_artifacts[:64]
                  if tool.source_id and tool.status in {"success", "partial"} and tool.as_of
                  and tool.provider in {"tencent", "akshare", "baostock"}
                  and tool.tool_name in {"kline", "a_share_index_kline", "quote"})
    by_source = {tool.source_id: tool for tool in tools}
    ambiguous_sources = {tool.source_id for tool in tools if sum(
        other.source_id == tool.source_id for other in tools
    ) != 1}
    by_id = {fact.id: fact for fact in candidates}
    if len(by_id) != len(candidates):
        return reject("duplicate_fact_identity")

    def raw_valid(fact: Fact) -> bool:
        expected_id = make_fact_id(
            fact.metric, fact.value, fact.unit, fact.period, fact.period_kind, fact.entity_scope,
            fact.company_code, fact.evidence_ids, source_category=fact.source_category,
            derived_from_ids=fact.derived_from_ids, formula=fact.formula,
        )
        if fact.id != expected_id:
            return False
        if fact.source_type != "tool" or fact.derived_from_ids or not fact.as_of:
            return False
        source_ids = {sid for sid in by_source if sid not in ambiguous_sources and all(
            evidence.startswith(sid + ":") or evidence.startswith(sid + "#")
            for evidence in fact.evidence_ids
        )}
        if len(source_ids) != 1:
            return False
        source = by_source[next(iter(source_ids))]
        if fact.as_of != source.as_of:
            return False
        try:
            fact_day = date.fromisoformat(fact.period)
        except ValueError:
            return False
        if fact_day > window.end_date:
            return False
        if current_scope.mode == "whole_corpus":
            return fact.entity_scope == "index" and fact.company_code in {
                "sh000001", "sz399001", "sz399006", "sh000688",
            } and fact.metric == "index_close" and fact.unit == "点"
        return (fact.company_code == current_scope.companies[0].code
                and fact.entity_scope in {"security", "company"} and fact.metric == "price")

    valid_raw = {fact.id: fact for fact in candidates if raw_valid(fact)}
    if detect_conflicts(tuple(valid_raw.values())):
        return reject("conflicting_facts")
    scoped = {fact.id: fact for fact in _scoped_facts(candidates, current_scope)}
    selected: dict[str, Fact] = {}
    for fact in valid_raw.values():
        if window.start_date <= date.fromisoformat(fact.period) <= window.end_date:
            selected[fact.id] = fact
    for fact in candidates:
        if not fact.derived_from_ids or fact.id not in scoped:
            continue
        try:
            fact_day = date.fromisoformat(fact.period)
        except ValueError:
            continue
        parents = [valid_raw.get(identifier) for identifier in fact.derived_from_ids]
        if (not window.start_date <= fact_day <= window.end_date
                or any(parent is None for parent in parents)):
            continue
        parent_sources = [frozenset(sid for sid in by_source if all(
            evidence.startswith(sid + ":") or evidence.startswith(sid + "#")
            for evidence in parent.evidence_ids
        )) for parent in parents]
        if not parent_sources or len(set(parent_sources)) != 1 or len(parent_sources[0]) != 1:
            continue
        # Parent baselines may precede a daily window only when both inputs
        # belong to the same approved source and the derived lineage verifies.
        for parent in parents:
            selected[parent.id] = parent
        selected[fact.id] = fact
    used_ids = {sid for fact in selected.values() for sid in by_source if any(
        evidence.startswith(sid + ":") or evidence.startswith(sid + "#")
        for evidence in fact.evidence_ids
    )}
    selected_tools = tuple(tool for tool in tools if tool.source_id in used_ids)
    return InheritedEvidence(previous.id, tuple(selected.values()), (), selected_tools,
                             () if selected else ("no_eligible_facts",))

def reusable_daily_index_sources(evidence: InheritedEvidence, day: date, now: datetime) -> tuple[SourceResult, ...]:
    """Restore complete dated pairs. An intraday observation expires after two minutes."""
    close = datetime.combine(day, time(15), ZoneInfo("Asia/Shanghai"))
    expected = {"sh000001", "sz399001", "sz399006", "sh000688"}
    results = {}
    for tool in evidence.tool_artifacts:
        try:
            fetched = datetime.fromisoformat(tool.fetched_at)
        except ValueError:
            continue
        if (fetched.tzinfo is None or fetched > now or tool.status != "success"
                or (fetched < close and (now >= close or now - fetched > timedelta(minutes=2)))):
            continue
        rows = sorted((fact for fact in evidence.facts if fact.metric == "index_close"
                       and any(e.startswith(tool.source_id + ":") for e in fact.evidence_ids)),
                      key=lambda fact: fact.period)
        if len(rows) != 2:
            continue
        first, last = rows
        code = last.company_code
        if (code not in expected or first.company_code != code or first.period >= last.period
                or last.period != day.isoformat() or code in results):
            return ()
        bars = tuple({"symbol": code, "date": f.period, "close": f.value, "kline_period": "day"}
                     for f in rows)
        results[code] = SourceResult(
            tool.source_id, tool.provider, tool.tool_name, "market", tool.status, as_of=tool.as_of,
            fetched_at=tool.fetched_at, payload=bars, facts=tuple(rows), tool_artifacts=(tool,),
            coverage=SourceCoverage(returned_rows=2, query_window="今日",
                                    data_window=f"{first.period}至{last.period}"),
        )
    return tuple(results.values()) if results.keys() == expected else ()
