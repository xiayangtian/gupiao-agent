"""Conservative, server-owned completion state for compound financial questions."""
from __future__ import annotations

from dataclasses import replace

from webapp.chat_analysis_coverage import AnalysisCoverage, AnalysisCoverageItem, AnalysisTaskKind
from webapp.chat_models import AnswerRun
from webapp.chat_verifier import _claim_matches, _iter_claims, _scoped_facts
from webapp.evidence_identity import make_fact_id

_LABELS = {
    'quote': '行情报价', 'trend': '走势', 'report_disclosure': '财报披露日期',
    'business': '公司业务', 'financials': '财务状况', 'valuation': '估值',
    'industry': '行业与同业', 'event': '事件及影响', 'risk': '风险',
    'breadth': '市场广度', 'fund_flow': '资金流向',
}


def _supported_quote_ids(run: AnswerRun) -> tuple[str, ...]:
    if (not run.scope or len(run.scope.companies) != 1 or not run.scope.source_policy.market_data
            or not run.verification_report or run.verification_report.status != 'passed'):
        return ()
    supported = set(run.verification_report.supported_fact_ids)
    conflicting = {fact.id for conflict in run.conflicts for fact in conflict.facts}
    tools = [item for item in run.tool_artifacts if item.source_id and item.status in {'success', 'partial'}
             and item.provider in {'tencent', 'akshare', 'baostock'} and item.tool_name == 'quote']
    ambiguous = {item.source_id for item in run.tool_artifacts if item.source_id
                 and sum(other.source_id == item.source_id for other in run.tool_artifacts) != 1}
    result = []
    for fact in _scoped_facts(run.facts, run.scope):
        expected_id = make_fact_id(
            fact.metric, fact.value, fact.unit, fact.period, fact.period_kind, fact.entity_scope,
            fact.company_code, fact.evidence_ids, source_category=fact.source_category,
            derived_from_ids=fact.derived_from_ids, formula=fact.formula,
        )
        if (fact.id in conflicting or fact.metric != 'price' or fact.unit != '元/股'
                or fact.period_kind != 'point_in_time' or fact.entity_scope != 'security'
                or fact.source_type != 'tool' or fact.source_category != 'market'
                or fact.verification not in {'verified', 'reference'} or fact.value <= 0 or not fact.as_of
                or fact.id != expected_id
                or not (fact.id in supported or set(fact.evidence_ids).issubset(supported))):
            continue
        matching = [tool for tool in tools if tool.source_id not in ambiguous and tool.as_of == fact.as_of and all(
            evidence.startswith(tool.source_id + ':') or evidence.startswith(tool.source_id + '#')
            for evidence in fact.evidence_ids
        )]
        if len(matching) == 1:
            # Evidence IDs can be shared by several facts.  A supported source
            # alone does not prove that this particular quote appears in the answer.
            if any(_claim_matches(number, unit, clause, (fact,), answer_intent='market_quote')
                   for _span, number, unit, clause, _sentence, _claim_span in _iter_claims(run.content)):
                result.append(fact.id)
    return tuple(dict.fromkeys(result))


def finalize_multi_task_coverage(run: AnswerRun, tasks: tuple[str, ...], *, category: str) -> AnswerRun:
    """Never treat source availability or model self-assessment as completed analysis."""
    allowed = {item.value for item in AnalysisTaskKind}
    if (not isinstance(run, AnswerRun) or run.status not in {'completed', 'partial'}
            or run.analysis_coverage is not None or category not in {'market_analysis', 'financial_report'}
            or not isinstance(tasks, tuple) or len(tasks) < 2 or len(tasks) > len(allowed)
            or any(not isinstance(item, str) or item not in allowed for item in tasks)
            or len(set(tasks)) != len(tasks)):
        return run
    quote_ids = _supported_quote_ids(run) if 'quote' in tasks else ()
    rows = tuple(AnalysisCoverageItem(
        kind=task, required=True,
        status='covered' if task == 'quote' and quote_ids else 'partial',
        evidence_ids=quote_ids if task == 'quote' else (),
        missing_reason=None if task == 'quote' and quote_ids else 'answer_unreviewed',
    ) for task in tasks)
    coverage = AnalysisCoverage(items=rows)
    pending = [_LABELS[item.kind.value] for item in rows if item.status.value != 'covered']
    note = '本轮识别出的以下目标尚未完成结果核验，相关结论待核：' + '、'.join(pending) + '。'
    content = run.content.rstrip() + '\n\n' + note
    return replace(run, content=content, analysis_coverage=coverage)
