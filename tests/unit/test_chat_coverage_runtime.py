from webapp.chat_models import AnswerRun, Fact, Scope, SourcePolicy, ToolArtifact, VerificationReport
from webapp.chat_coverage_runtime import finalize_multi_task_coverage
from dataclasses import replace


def quote_run():
    fact = Fact('price', 10, '元/股', '2026-11-24', 'point_in_time', 'security', '600900',
                'tool', ('source-1:price',), 'reference', '2026-11-24', source_category='market')
    return AnswerRun(content='外部参考：股价为10元/股。', status='completed',
                     scope=replace(Scope.company_only('600900', '合成公司'), source_policy=SourcePolicy(market_data=True)),
                     facts=(fact,), tool_artifacts=(ToolArtifact('tencent', 'quote', as_of='2026-11-24', status='success', source_id='source-1'),),
                     verification_report=VerificationReport('passed', (), fact.evidence_ids), id='run')


def test_compound_request_does_not_mark_unreviewed_disclosure_as_complete():
    run = finalize_multi_task_coverage(quote_run(), ('quote', 'report_disclosure'), category='market_analysis')
    assert run.status == 'partial'
    assert [item.status.value for item in run.analysis_coverage.items] == ['covered', 'partial']
    assert run.analysis_coverage.items[0].evidence_ids == (run.facts[0].id,)
    assert '披露日期' in run.content and '待核' in run.content
    assert AnswerRun.from_dict(run.to_dict()) == run


def test_quote_without_verified_answer_cannot_be_marked_covered():
    from dataclasses import replace
    original = quote_run()
    original = replace(original, verification_report=VerificationReport('passed', (), ()))
    run = finalize_multi_task_coverage(original, ('quote', 'report_disclosure'), category='market_analysis')
    assert not run.analysis_coverage.complete
    assert all(item.status.value == 'partial' for item in run.analysis_coverage.items)


def test_quote_without_its_source_cannot_be_marked_covered():
    original = replace(quote_run(), tool_artifacts=())
    run = finalize_multi_task_coverage(original, ('quote', 'report_disclosure'), category='market_analysis')
    assert run.analysis_coverage.items[0].status.value == 'partial'


def test_quote_without_timestamp_or_with_ambiguous_source_is_pending():
    original = quote_run()
    no_time = replace(original, facts=(replace(original.facts[0], as_of='', verification='unavailable'),),
                      tool_artifacts=(replace(original.tool_artifacts[0], as_of='', status='partial'),))
    duplicate = replace(original, tool_artifacts=original.tool_artifacts +
                        (replace(original.tool_artifacts[0], status='failed'),))
    for candidate in (no_time, duplicate):
        run = finalize_multi_task_coverage(candidate, ('quote', 'report_disclosure'), category='market_analysis')
        assert run.analysis_coverage.items[0].status.value == 'partial'


def test_quote_with_inconsistent_fact_identity_is_not_marked_covered():
    original = quote_run()
    altered = replace(original, facts=(replace(original.facts[0], id='fact_tampered'),))
    run = finalize_multi_task_coverage(altered, ('quote', 'report_disclosure'), category='market_analysis')
    assert run.analysis_coverage.items[0].status.value == 'partial'


def test_legacy_single_task_knowledge_or_failed_run_is_untouched():
    from dataclasses import replace
    original = quote_run()
    assert finalize_multi_task_coverage(original, ('quote',), category='market_analysis') == original
    assert finalize_multi_task_coverage(original, ('risk', 'valuation'), category='financial_knowledge') == original
    failed = replace(original, status='failed')
    assert finalize_multi_task_coverage(failed, ('quote', 'risk'), category='market_analysis') == failed


def test_shared_evidence_id_does_not_make_unanswered_quote_complete():
    original = quote_run()
    # A verifier may cite the same source for a different claim in the answer.
    original = replace(original, content='外部参考：本次仅分析公司风险。')
    run = finalize_multi_task_coverage(original, ('quote', 'risk'), category='market_analysis')
    assert run.analysis_coverage.items[0].status.value == 'partial'


def test_unrelated_number_does_not_make_quote_complete():
    original = replace(quote_run(), content='外部参考：每股分红10元/股。')
    run = finalize_multi_task_coverage(original, ('quote', 'risk'), category='market_analysis')
    assert run.analysis_coverage.items[0].status.value == 'partial'
