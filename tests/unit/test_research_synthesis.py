import json

from webapp.chat_models import EvidenceArtifact, Fact, Scope, VerificationReport
from webapp.research_models import (
    ResearchAnalysis, ResearchClaim, ResearchGap, ResearchIteration, ResearchPlan, ResearchRun,
    ResearchStep, ResearchStepRun,
)
from webapp.research_synthesis import (
    ResearchSynthesisInput, ResearchVerification, build_synthesis_input, research_artifact_id,
    synthesize_research_answer,
    validate_research_claims,
)


REPORT_ID = "601288:2024-12-31:annual"


def _scope():
    return Scope.company_only("601288", "农业银行", [REPORT_ID])


def _fact(*, company_code="601288", verification="verified", source_type="pdf", **kwargs):
    evidence_ids = kwargs.pop("evidence_ids", (f"{REPORT_ID}#p10",))
    return Fact(
        metric="revenue", value=120.0, unit="亿元", period="2024-12-31",
        period_kind="annual_cumulative", entity_scope="consolidated",
        company_code=company_code, source_type=source_type,
        evidence_ids=evidence_ids, verification=verification,
        source_category="local_pdf", **kwargs,
    )


def _artifact(*, report_id=REPORT_ID, snippet="营业收入为 120 亿元。"):
    return EvidenceArtifact.pdf(report_id, "annual.pdf", 10, snippet)


def _run():
    plan = ResearchPlan("分析农业银行营业收入", _scope(), (
        ResearchStep("gather", "retrieve", "获取授权证据"),
        ResearchStep("normalize", "normalize", "归一事实", ("gather",)),
        ResearchStep("final", "answer", "后置综合", ("normalize",)),
    ), ("仅基于已完成证据",))
    fact = _fact()
    artifact = _artifact()
    return ResearchRun("run-1", plan, "stopped", (
        ResearchStepRun("gather", "completed", result_summary="EARLY_ANSWER_MUST_NOT_BE_USED",
                        artifacts=(artifact.to_dict(),), facts=(fact.to_dict(),)),
        ResearchStepRun("normalize", "pending", result_summary="PENDING_TEXT_MUST_NOT_BE_USED",
                        artifacts=({"source": "pdf", "report_id": "600000:2024-12-31:annual",
                                    "pdf_filename": "wrong.pdf", "page": 1, "snippet": "out of scope"},)),
        ResearchStepRun("final", "failed", result_summary="FAILED_TEXT_MUST_NOT_BE_USED",
                        artifacts=({"source": "pdf", "report_id": REPORT_ID,
                                    "pdf_filename": "failed.pdf", "page": 2, "snippet": "failed"},)),
    ))


def test_synthesis_input_contains_only_completed_typed_outputs_and_excludes_step_summaries():
    synthesis_input = build_synthesis_input(_run())
    payload = synthesis_input.to_dict()
    serialized = json.dumps(payload, ensure_ascii=False)

    assert [step.step_id for step in synthesis_input.steps] == ["gather"]
    assert build_synthesis_input(_run(), question="用户原始研究问题").objective == "用户原始研究问题"
    assert synthesis_input.steps[0].facts[0].id.startswith("fact_")
    assert synthesis_input.steps[0].artifacts[0].id == research_artifact_id(_artifact())
    assert "EARLY_ANSWER_MUST_NOT_BE_USED" not in serialized
    assert "PENDING_TEXT_MUST_NOT_BE_USED" not in serialized
    assert "FAILED_TEXT_MUST_NOT_BE_USED" not in serialized
    assert "prompt" not in serialized
    assert "chain_of_thought" not in serialized


def test_synthesis_input_includes_only_completed_synthetic_gap_steps():
    plan = ResearchPlan("分析农业银行营业收入", _scope(), (
        ResearchStep("gather", "retrieve", "获取证据"),
        ResearchStep("final", "answer", "综合", ("gather",)),
    ), ("基于证据",))
    gap = ResearchGap("gap-1", (), "missing_period_evidence", True, ("local_pdf",),
                      ("取得期间证据",), "resolved")
    iteration = ResearchIteration.from_dict({
        "schema_version": 1, "number": 1, "gap_id": "gap-1", "step_id": "gap_loop_step_1",
        "source_kind": "local_pdf", "request_hash": "a" * 64,
        "new_fact_ids": [], "new_artifact_ids": [], "calls_used": 0,
        "elapsed_seconds": 0.1, "decision": "resolved", "stop_reason": "",
    })
    run = ResearchRun("gap-run", plan, "verifying", (
        ResearchStepRun("gather", "completed"),
        ResearchStepRun("gap_loop_step_1", "completed", artifacts=(_artifact().to_dict(),)),
        ResearchStepRun("final", "pending"),
    ), gaps=(gap,), iterations=(iteration,))

    synthesis_input = build_synthesis_input(run)

    assert [step.step_id for step in synthesis_input.steps] == ["gather", "gap_loop_step_1"]
    assert synthesis_input.steps[1].kind == "retrieve"
    assert synthesis_input.steps[1].artifacts[0].id == research_artifact_id(_artifact())


def test_synthesis_input_caps_evidence_counts_and_snippet_size():
    run = _run()
    long_artifact = _artifact(snippet="x" * 5_000)
    bounded = ResearchStepRun("gather", "completed", artifacts=tuple(
        long_artifact.to_dict() for _ in range(40)
    ))
    changed = ResearchRun(run.id, run.plan, run.status, (bounded, *run.step_runs[1:]))

    synthesis_input = build_synthesis_input(changed)

    assert synthesis_input.input_truncated is True
    assert len(synthesis_input.steps[0].artifacts) == 32
    assert len(synthesis_input.steps[0].artifacts[0].artifact.snippet) == 4_000
    assert synthesis_input.steps[0].artifacts[0].id == research_artifact_id(long_artifact)
    assert synthesis_input.to_dict()["input_truncated"] is True


def test_synthesis_input_projects_only_allowlisted_artifact_fields():
    run = _run()
    completed = run.step_runs[0]
    unsafe = ResearchStepRun(
        completed.step_id, completed.status, artifacts=(
            {**completed.artifacts[0], "pdf_url": "http://127.0.0.1/private",
         "internal": {"prompt": "secret", "chain_of_thought": "secret"}},
        ), facts=completed.facts,
    )
    changed = ResearchRun(run.id, run.plan, run.status, (unsafe, *run.step_runs[1:]))

    serialized = json.dumps(build_synthesis_input(changed).to_dict(), ensure_ascii=False)

    assert "secret" not in serialized
    assert "internal" not in serialized
    assert "http://127.0.0.1/private" not in serialized
    assert "pdf_url" not in serialized


def test_claim_validation_accepts_supported_fact_assumption_and_labeled_inference():
    fact = _fact()
    artifact = _artifact()
    claims = (
        ResearchClaim("claim-fact", "营业收入为 120 亿元。", "verified_fact",
                      fact_ids=(fact.id,), artifact_ids=(research_artifact_id(artifact),), status="supported"),
        ResearchClaim("claim-inference", "收入增长显示经营规模扩大。", "evidence_based_inference",
                      fact_ids=(fact.id,), status="partial"),
        ResearchClaim("claim-scenario", "若收入增长 5%，则收入将增加。", "scenario_assumption",
                      assumptions=("假设下一年度收入增速为 5%",), status="unverified"),
        ResearchClaim("claim-unknown", "无法确认收入增长的主要原因。", "unknown_or_unverified",
                      status="unverified"),
    )

    result = validate_research_claims(claims, scope=_scope(), facts=(fact,), artifacts=(artifact,))

    assert isinstance(result, ResearchVerification)
    assert result.status == "partial"
    assert result.accepted_claim_ids == ("claim-fact", "claim-inference", "claim-scenario", "claim-unknown")
    assert claims[1].kind == "evidence_based_inference"
    assert claims[2].kind == "scenario_assumption"


def test_fact_scope_ignores_noncanonical_pdf_page_urls_when_matching_report_identity():
    fact = _fact(evidence_ids=(
        f"{REPORT_ID}#p10",
        "/api/history-pdf/601288-2024-12-31-annual.pdf?jump=123#page=10",
        "601288-2024-12-31-annual.pdf",
    ))
    claim = ResearchClaim("claim-in-scope", "农业银行营业收入为 120 亿元。", "verified_fact",
                          fact_ids=(fact.id,), status="supported")

    result = validate_research_claims((claim,), scope=_scope(), facts=(fact,), artifacts=())

    assert result.status == "passed"


def test_claim_validation_blocks_unknown_ids_and_out_of_scope_evidence():
    fact = _fact()
    outside = _fact(company_code="600000", id="fact_outside")
    claim = ResearchClaim("claim-outside", "上海浦发收入为 120 亿元。", "verified_fact",
                          fact_ids=(outside.id,), status="supported")

    result = validate_research_claims((claim,), scope=_scope(), facts=(fact, outside), artifacts=())

    assert result.status == "blocked"
    assert any(issue.code == "fact_out_of_scope" for issue in result.issues)


def test_claim_validation_blocks_unassociated_web_artifact_in_company_scope():
    web = EvidenceArtifact.web(
        "https://unrelated.example/16012881/news", "无关公告", "未能验证公司关联的网页内容。",
        fetched_at="2026-10-21T00:00:00Z",
    )
    claim = ResearchClaim("claim-web", "该网页支持目标公司结论。", "verified_fact",
                          artifact_ids=(research_artifact_id(web),), status="supported")

    result = validate_research_claims((claim,), scope=_scope(), facts=(), artifacts=(web,))

    assert result.status == "blocked"
    assert any(issue.code == "artifact_out_of_scope" for issue in result.issues)


def test_claim_validation_rejects_stock_code_embedded_in_a_larger_number():
    web = EvidenceArtifact.web(
        "https://unrelated.example/16012881", "证券编号 16012881 公告", "流水号 16012881。",
        fetched_at="2026-10-21T00:00:00Z",
    )
    claim = ResearchClaim("claim-embedded-code", "该网页支持目标公司结论。", "verified_fact",
                          artifact_ids=(research_artifact_id(web),), status="supported")

    result = validate_research_claims((claim,), scope=_scope(), facts=(), artifacts=(web,))

    assert result.status == "blocked"
    assert any(issue.code == "artifact_out_of_scope" for issue in result.issues)


def test_claim_validation_accepts_web_artifact_with_explicit_in_scope_entity_mention():
    web = EvidenceArtifact.web(
        "https://news.example/601288", "农业银行公告", "农业银行（601288）发布经营情况。",
        fetched_at="2026-10-21T00:00:00Z",
    )
    claim = ResearchClaim("claim-web-company", "目标公司发布了公告。", "verified_fact",
                          artifact_ids=(research_artifact_id(web),), status="supported")

    result = validate_research_claims((claim,), scope=_scope(), facts=(), artifacts=(web,))

    assert result.status == "passed"


def test_claim_validation_allows_web_artifact_in_whole_corpus_scope():
    scope = Scope.whole_corpus()
    web = EvidenceArtifact.web(
        "https://example.com/news", "公告", "范围内网页来源。", fetched_at="2026-10-21T00:00:00Z",
    )
    claim = ResearchClaim("claim-web-corpus", "该网页支持来源陈述。", "verified_fact",
                          artifact_ids=(research_artifact_id(web),), status="supported")

    result = validate_research_claims((claim,), scope=scope, facts=(), artifacts=(web,))

    assert result.status == "passed"


def test_claim_validation_blocks_out_of_scope_pdf_artifact():
    outside = _artifact(report_id="600000:2024-12-31:annual")
    claim = ResearchClaim("claim-outside-artifact", "有披露支持。", "verified_fact",
                          artifact_ids=(research_artifact_id(outside),), status="supported")

    result = validate_research_claims((claim,), scope=_scope(), facts=(), artifacts=(outside,))

    assert result.status == "blocked"
    assert any(issue.code == "artifact_out_of_scope" for issue in result.issues)


def test_claim_validation_requires_calculation_lineage():
    raw_fact = _fact()
    claim = ResearchClaim("claim-calculation", "净利率为 12%。", "deterministic_calculation",
                          fact_ids=(raw_fact.id,), status="supported")

    result = validate_research_claims((claim,), scope=_scope(), facts=(raw_fact,), artifacts=())

    assert result.status == "blocked"
    assert any(issue.code == "calculation_lineage_missing" for issue in result.issues)


def test_claim_validation_accepts_deterministic_calculation_with_complete_lineage():
    revenue = _fact()
    profit = Fact(
        metric="net_profit", value=14.4, unit="亿元", period="2024-12-31",
        period_kind="annual_cumulative", entity_scope="consolidated", company_code="601288",
        source_type="pdf", evidence_ids=(f"{REPORT_ID}#p11",), verification="verified",
        source_category="local_pdf",
    )
    margin = Fact(
        metric="net_margin", value=12.0, unit="%", period="2024-12-31",
        period_kind="annual_cumulative", entity_scope="consolidated", company_code="601288",
        source_type="derived", evidence_ids=("calculation:net-margin",), verification="verified",
        source_category="unknown", derived_from_ids=(profit.id, revenue.id), formula="net_profit / revenue * 100",
    )
    claim = ResearchClaim("claim-margin", "净利率为 12%。", "deterministic_calculation",
                          fact_ids=(margin.id, revenue.id, profit.id), status="supported")

    result = validate_research_claims((claim,), scope=_scope(), facts=(revenue, profit, margin), artifacts=())

    assert result.status == "passed"
    assert result.accepted_claim_ids == ("claim-margin",)


def test_claim_validation_blocks_unsupported_verified_facts_and_missing_references():
    reference = _fact(verification="reference")
    unsupported = ResearchClaim("claim-unverified", "收入已核实为 120 亿元。", "verified_fact",
                                fact_ids=(reference.id,), status="supported")
    missing = ResearchClaim("claim-missing", "收入为 120 亿元。", "verified_fact", status="supported")

    result = validate_research_claims((unsupported, missing), scope=_scope(), facts=(reference,), artifacts=())

    assert result.status == "blocked"
    assert {issue.code for issue in result.issues} >= {"fact_not_verified", "evidence_required"}


def test_claim_validation_blocks_unknown_artifact_ids():
    claim = ResearchClaim("claim-unknown-artifact", "有披露支持。", "verified_fact",
                          artifact_ids=("artifact_missing",), status="supported")

    result = validate_research_claims((claim,), scope=_scope(), facts=(), artifacts=())

    assert result.status == "blocked"
    assert any(issue.code == "artifact_not_found" for issue in result.issues)


def test_synthesis_adapter_rejects_input_over_budget_before_provider_call():
    synthesis_input = ResearchSynthesisInput("x" * 81_000, _scope(), ())

    class Client:
        def chat(self, **_kwargs):
            raise AssertionError("provider must not be called for oversized input")

    try:
        synthesize_research_answer(Client(), synthesis_input, claim_verifier=object())
    except ValueError as exc:
        assert "超过预算" in str(exc)
    else:
        raise AssertionError("oversized synthesis input must be rejected")


def test_synthesis_adapter_requests_json_and_returns_validated_claims():
    synthesis_input = build_synthesis_input(_run())
    fact = synthesis_input.steps[0].facts[0]
    artifact = synthesis_input.steps[0].artifacts[0]
    output = {
        "answer": "农业银行 2024 年营业收入为 120 亿元。",
        "analysis": {
            "schema_version": 1,
            "claims": [{
                "id": "revenue-2024", "text": "营业收入为 120 亿元。", "kind": "verified_fact",
                "fact_ids": [fact.id], "artifact_ids": [artifact.id], "assumptions": [], "status": "supported",
            }],
            "open_gaps": [], "summary": "收入事实有已授权披露支持。",
        },
    }
    calls = []

    class Client:
        def chat(self, **kwargs):
            calls.append(kwargs)
            return {"content": json.dumps(output, ensure_ascii=False)}

    class Verifier:
        def verify(self, answer, scope, facts, artifacts, conflicts):
            assert answer == output["answer"]
            assert scope == synthesis_input.scope
            assert facts and artifacts and not conflicts
            return VerificationReport("passed", supported_fact_ids=(fact.id,))

    result = synthesize_research_answer(Client(), synthesis_input, claim_verifier=Verifier())

    assert result.answer == output["answer"]
    assert result.analysis.claims[0].kind == "verified_fact"
    assert result.claim_validation.status == "passed"
    assert calls[0]["response_format"] == {"type": "json_object"}
    assert "EARLY_ANSWER_MUST_NOT_BE_USED" not in calls[0]["messages"][0]["content"]


def test_synthesis_adapter_rejects_bad_claims_without_exposing_model_payload():
    synthesis_input = build_synthesis_input(_run())
    output = {
        "answer": "unsupported secret conclusion",
        "analysis": {
            "schema_version": 1,
            "claims": [{
                "id": "bad-claim", "text": "unsupported secret conclusion", "kind": "verified_fact",
                "fact_ids": ["fact_does_not_exist"], "artifact_ids": [], "assumptions": [], "status": "supported",
            }],
            "open_gaps": [], "summary": "secret model text",
        },
    }

    class Client:
        def chat(self, **_kwargs):
            return {"content": json.dumps(output)}

    try:
        synthesize_research_answer(Client(), synthesis_input, claim_verifier=object())
    except ValueError as exc:
        assert "secret" not in str(exc)
        assert "证据引用与范围校验" in str(exc)
    else:
        raise AssertionError("invalid model claim must be rejected")


def test_synthesis_adapter_can_return_blocked_candidate_only_when_explicitly_requested():
    synthesis_input = build_synthesis_input(_run())
    fact = synthesis_input.steps[0].facts[0]
    output = {
        "answer": "候选中的数字结论待补证。",
        "analysis": {
            "schema_version": 1,
            "claims": [{
                "id": "revenue-inference", "text": "收入表现待核对。", "kind": "evidence_based_inference",
                "fact_ids": [fact.id], "artifact_ids": [], "assumptions": [], "status": "supported",
            }],
            "open_gaps": [], "summary": "候选综合。",
        },
    }

    class Client:
        def chat(self, **_kwargs):
            return {"content": json.dumps(output, ensure_ascii=False)}

    class Verifier:
        def verify(self, *_args):
            return VerificationReport("blocked", issues=())

    result = synthesize_research_answer(
        Client(), synthesis_input, claim_verifier=Verifier(), allow_blocked_candidate=True,
    )

    assert result.answer == "候选中的数字结论待补证。"
    assert result.verification_report.status == "blocked"


def test_synthesis_adapter_rejects_blocked_answer_verification():
    synthesis_input = build_synthesis_input(_run())
    fact = synthesis_input.steps[0].facts[0]
    output = {
        "answer": "模型原始数字结论不可展示。",
        "analysis": {
            "schema_version": 1,
            "claims": [{
                "id": "revenue-inference", "text": "收入表现良好。", "kind": "evidence_based_inference",
                "fact_ids": [fact.id], "artifact_ids": [], "assumptions": [], "status": "supported",
            }],
            "open_gaps": [], "summary": "综合摘要。",
        },
    }

    class Client:
        def chat(self, **_kwargs):
            return {"content": json.dumps(output, ensure_ascii=False)}

    class Verifier:
        def verify(self, *_args):
            return VerificationReport("blocked")

    try:
        synthesize_research_answer(Client(), synthesis_input, claim_verifier=Verifier())
    except ValueError as exc:
        assert "模型原始数字结论不可展示" not in str(exc)
        assert "事实与数值校验" in str(exc)
    else:
        raise AssertionError("blocked answer verification must reject synthesis")
