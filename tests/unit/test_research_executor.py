from threading import Event
import json
import time

from webapp.chat_models import Fact, Scope, VerificationIssue, VerificationReport
from webapp.research_executor import ResearchExecutor, ResearchLoopBudget
from webapp.research_models import ResearchAnalysis, ResearchClaim, ResearchPlan, ResearchRun, ResearchStep, ResearchStepRun


def _plan():
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    return ResearchPlan("研究", scope, (
        ResearchStep("r1", "retrieve", "检索一"),
        ResearchStep("r2", "retrieve", "检索二"),
        ResearchStep("n1", "normalize", "整理", ("r1", "r2")),
    ), ("核对",))


def test_executor_persists_structured_analysis_with_completed_answer_step():
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("get", "retrieve", "取证"),
        ResearchStep("answer", "answer", "综合", ("get",)),
    ), ("核对",))
    analysis = ResearchAnalysis((ResearchClaim(
        "claim-1", "收入披露仍需核对。", "unknown_or_unverified", status="unverified",
    ),), ("未取得更多期间数据",), "当前证据有限。")
    executor = ResearchExecutor({
        "retrieve": lambda *_: {"artifacts": [{"id": "evidence"}]},
        "answer": lambda *_: {"answer": "收入披露仍需核对。", "analysis": analysis.to_dict()},
    })

    result = executor.execute(ResearchRun.new(plan), stop_event=Event(), emit=lambda _: None)

    answer_run = next(item for item in result.step_runs if item.step_id == "answer")
    assert answer_run.status == "completed"
    assert answer_run.analysis == analysis
    assert result.status == "verifying"


def test_answer_gap_loop_persists_attempt_before_call_and_resynthesizes_with_new_fact():
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("get", "retrieve", "取证"),
        ResearchStep("answer", "answer", "综合", ("get",)),
    ), ("核对已披露指标",))
    blocked = VerificationReport("blocked", (VerificationIssue(
        "unsupported_numeric_claim", "error", "缺少支持", fact_ids=("fact_missing",),
    ),))
    passed = VerificationReport("passed")
    fact = Fact("营业收入", 100.0, "元", "2024", "annual", "company", "601288",
                "pdf", ("evidence-1",), verification="verified", source_category="local_pdf")
    persisted = []
    answer_calls = []
    resolver_calls = []

    def answer(_step, run):
        answer_calls.append(run)
        if len(answer_calls) == 1:
            return {"answer": "候选", "verification": blocked.to_dict()}
        gap_step = next(item for item in run.step_runs if item.step_id.startswith("gap_loop_step_"))
        assert gap_step.facts
        return {"answer": "最终答案", "verification": passed.to_dict()}

    def resolve(gap, run):
        resolver_calls.append(gap)
        saved = persisted[-1]
        assert saved.iterations[-1].decision == "started"
        assert next(item for item in saved.step_runs if item.step_id == "gap_loop_step_1").status == "running"
        assert gap.allowed_source_kinds == ("local_pdf",)
        return {"facts": [fact.to_dict()], "calls_used": 1}

    executor = ResearchExecutor(
        {"retrieve": lambda *_: {}, "answer": answer}, persist=persisted.append,
        gap_resolver=resolve, loop_budget=ResearchLoopBudget(2, 2, 30),
    )
    run = executor.execute(ResearchRun.new(plan), stop_event=Event(), emit=lambda _: None)

    assert run.status == "verifying"
    assert len(answer_calls) == 2
    assert len(resolver_calls) == 1
    assert run.result_of_kind("answer") == "最终答案"
    assert run.iterations[0].decision == "resolved"
    assert run.iterations[0].new_fact_ids == (fact.id,)
    assert next(item for item in run.step_runs if item.step_id == "gap_loop_step_1").status == "completed"


def test_gap_loop_stops_without_resynthesis_when_result_has_no_new_evidence():
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("get", "retrieve", "取证"),
        ResearchStep("answer", "answer", "综合", ("get",)),
    ), ("核对",))
    blocked = VerificationReport("blocked", (VerificationIssue(
        "unsupported_numeric_claim", "error", "缺少支持", fact_ids=("fact_missing",),
    ),))
    answer_calls = []
    executor = ResearchExecutor(
        {"retrieve": lambda *_: {}, "answer": lambda *_: answer_calls.append(True) or {
            "answer": "受限答案", "verification": blocked.to_dict(),
        }},
        gap_resolver=lambda *_: {"facts": [], "artifacts": [], "calls_used": 1},
        loop_budget=ResearchLoopBudget(2, 2, 30),
    )

    run = executor.execute(ResearchRun.new(plan), stop_event=Event(), emit=lambda _: None)

    assert len(answer_calls) == 1
    assert run.iterations[0].decision == "no_gain"
    assert run.iterations[0].stop_reason == "no_gain"


def test_gap_loop_honors_zero_budget_without_calling_resolver():
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("get", "retrieve", "取证"),
        ResearchStep("answer", "answer", "综合", ("get",)),
    ), ("核对",))
    blocked = VerificationReport("blocked", (VerificationIssue(
        "unsupported_numeric_claim", "error", "缺少支持", fact_ids=("fact_missing",),
    ),))
    calls = []
    executor = ResearchExecutor(
        {"retrieve": lambda *_: {}, "answer": lambda *_: {
            "answer": "受限答案", "verification": blocked.to_dict(),
        }}, gap_resolver=lambda *_: calls.append(True) or {},
        loop_budget=ResearchLoopBudget(0, 0, 0),
    )

    run = executor.execute(ResearchRun.new(plan), stop_event=Event(), emit=lambda _: None)

    assert calls == []
    assert run.loop_budget_state.max_iterations == 0
    assert run.gaps[0].status == "blocked"


def test_gap_loop_deadline_expiry_stops_before_dispatch():
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("get", "retrieve", "取证"),
        ResearchStep("answer", "answer", "综合", ("get",)),
    ), ("核对",))
    blocked = VerificationReport("blocked", (VerificationIssue(
        "unsupported_numeric_claim", "error", "缺少支持", fact_ids=("fact_missing",),
    ),))
    resolver_calls = []
    executor = ResearchExecutor(
        {"retrieve": lambda *_: {}, "answer": lambda *_: {
            "answer": "受限答案", "verification": blocked.to_dict(),
        }}, gap_resolver=lambda *_: resolver_calls.append(True) or {},
        loop_budget=ResearchLoopBudget(1, 0, 0),
    )

    run = executor.execute(ResearchRun.new(plan), stop_event=Event(), emit=lambda _: None)

    assert resolver_calls == []
    assert run.iterations[0].decision == "blocked"
    assert run.iterations[0].stop_reason == "budget_exhausted"


def test_gap_loop_resume_seeds_usage_and_never_replays_completed_request():
    from webapp.source_runtime import CallBudget

    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("get", "retrieve", "取证"),
        ResearchStep("answer", "answer", "综合", ("get",)),
    ), ("核对",))
    blocked = VerificationReport("blocked", (VerificationIssue(
        "unsupported_numeric_claim", "error", "缺少支持", fact_ids=("fact_missing",),
    ),))
    passed = VerificationReport("passed")
    fact = Fact("营业收入", 100.0, "元", "2024", "annual", "company", "601288",
                "pdf", ("evidence-1",), verification="verified", source_category="local_pdf")
    stop = Event()
    answer_calls = []
    resolver_calls = []
    first_budget = CallBudget(1, 1, 1)

    def answer(_step, run):
        answer_calls.append(run)
        return {"answer": "候选", "verification": blocked.to_dict()} if len(answer_calls) == 1 else {
            "answer": "补证后答案", "verification": passed.to_dict(),
        }

    def resolve(_gap, _run):
        resolver_calls.append(True)
        assert first_budget.reserve("web")
        stop.set()
        return {"facts": [fact.to_dict()]}

    first = ResearchExecutor(
        {"retrieve": lambda *_: {}, "answer": answer}, gap_resolver=resolve,
        loop_budget=ResearchLoopBudget(2, 1, 30), source_budget=first_budget,
    ).execute(ResearchRun.new(plan), stop_event=stop, emit=lambda _: None)

    assert first.status == "stopped"
    assert first.source_usage.total == 1
    assert first.iterations[0].calls_used == 1
    resumed_budget = CallBudget(1, 1, 1, initial_usage={
        "total": first.source_usage.total, "market": first.source_usage.market,
        "web": first.source_usage.web,
    })
    resumed = ResearchExecutor(
        {"retrieve": lambda *_: (_ for _ in ()).throw(AssertionError("retrieval replayed")),
         "answer": answer},
        gap_resolver=lambda *_: resolver_calls.append(True) or {},
        loop_budget=ResearchLoopBudget(2, 1, 30), source_budget=resumed_budget,
    ).resume(first, stop_event=Event(), emit=lambda _: None)

    assert resumed.status == "verifying"
    assert resolver_calls == [True]
    assert resumed.source_usage.total == 1
    assert resumed.iterations[0].decision == "resolved"
    assert resumed.gaps[0].status == "resolved"


def test_interrupted_started_gap_identity_is_not_replayed():
    from webapp.research_gaps import identify_research_gaps
    from webapp.research_models import ResearchGap, ResearchIteration

    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("get", "retrieve", "取证"),
        ResearchStep("answer", "answer", "综合", ("get",)),
    ), ("核对",))
    blocked = VerificationReport("blocked", (VerificationIssue(
        "unsupported_numeric_claim", "error", "缺少支持", fact_ids=("fact_missing",),
    ),))
    base = ResearchRun.new(plan).with_step_run(ResearchStepRun("get", "completed"))
    gap = identify_research_gaps(base, blocked)[0]
    digest = ResearchExecutor._request_hash(base, gap, gap.allowed_source_kinds[0])
    started = ResearchIteration(1, gap.id, "gap_loop_step_1", gap.allowed_source_kinds[0], digest,
                                (), (), 0, 0.0, "started")
    interrupted = ResearchRun(
        "interrupted", plan, "stopped",
        (ResearchStepRun("get", "completed"), ResearchStepRun("answer", "stopped"),
         ResearchStepRun("gap_loop_step_1", "running")),
        gaps=(gap,), iterations=(started,),
    )
    resolver_calls = []
    resumed = ResearchExecutor(
        {"answer": lambda *_: {"answer": "受限", "verification": blocked.to_dict()}},
        gap_resolver=lambda *_: resolver_calls.append(True) or {},
        loop_budget=ResearchLoopBudget(3, 3, 30),
    ).resume(interrupted, stop_event=Event(), emit=lambda _: None)

    assert resumed.status == "failed"
    assert resolver_calls == []
    assert resumed.iterations[0].decision == "stopped"
    assert resumed.iterations[0].stop_reason == "interrupted_unknown_outcome"
    assert next(item for item in resumed.step_runs if item.step_id == "gap_loop_step_1").status == "stopped"


def test_gap_resolver_exception_is_sanitized_and_stops_the_loop():
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("get", "retrieve", "取证"),
        ResearchStep("answer", "answer", "综合", ("get",)),
    ), ("核对",))
    blocked = VerificationReport("blocked", (VerificationIssue(
        "unsupported_numeric_claim", "error", "缺少支持", fact_ids=("fact_missing",),
    ),))
    run = ResearchExecutor(
        {"retrieve": lambda *_: {}, "answer": lambda *_: {
            "answer": "受限答案", "verification": blocked.to_dict(),
        }},
        gap_resolver=lambda *_: (_ for _ in ()).throw(RuntimeError("private provider details")),
        loop_budget=ResearchLoopBudget(2, 2, 30),
    ).execute(ResearchRun.new(plan), stop_event=Event(), emit=lambda _: None)

    assert run.status == "failed"
    assert run.iterations[0].decision == "failed"
    assert run.iterations[0].stop_reason == "source_failed"
    assert "private provider details" not in json.dumps(run.to_dict(), ensure_ascii=False)
    assert next(item for item in run.step_runs if item.step_id == "gap_loop_step_1").error == "gap_resolution_failed"


def test_unsupported_gap_source_is_blocked_without_alternate_handler():
    from dataclasses import replace
    from webapp.chat_models import SourcePolicy

    scope = replace(Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"]),
                    source_policy=SourcePolicy(local_pdf=False, market_data=False, web=True))
    plan = ResearchPlan("研究", scope, (
        ResearchStep("get", "retrieve", "取证", tools=("web_search",)),
        ResearchStep("answer", "answer", "综合", ("get",)),
    ), ("核对",))
    blocked = VerificationReport("blocked", (VerificationIssue(
        "unsupported_numeric_claim", "error", "缺少支持", fact_ids=("fact_missing",),
    ),))
    calls = []
    run = ResearchExecutor(
        {"retrieve": lambda *_: {}, "answer": lambda *_: {
            "answer": "受限答案", "verification": blocked.to_dict(),
        }},
        gap_resolver=lambda *_: calls.append(True) or {"status": "unsupported", "calls_used": 0},
        loop_budget=ResearchLoopBudget(2, 2, 30),
    ).execute(ResearchRun.new(plan), stop_event=Event(), emit=lambda _: None)

    assert calls == [True]
    assert run.iterations[0].decision == "blocked"
    assert run.gaps[0].status == "blocked"
    assert next(item for item in run.step_runs if item.step_id == "gap_loop_step_1").status == "skipped"


def test_independent_retrieve_steps_run_before_normalize_dependency():
    events = []
    executor = ResearchExecutor(handlers={kind: lambda step, run: {"artifacts": [{"id": step.id}]} for kind in ("retrieve", "normalize")})
    run = executor.execute(ResearchRun.new(_plan()), stop_event=Event(), emit=events.append)
    order = [event["step_id"] + ":" + event["status"] for event in events if "step_id" in event]
    assert order.index("r1:completed") < order.index("n1:running")
    assert order.index("r2:completed") < order.index("n1:running")
    assert run.status == "verifying"


def test_stop_preserves_completed_steps_and_marks_current_step_stopped():
    stop = Event()
    stop.set()
    run = ResearchExecutor().execute(ResearchRun.new(_plan()), stop_event=stop, emit=lambda _: None)
    assert run.status == "stopped"
    assert run.step_runs[0].status == "stopped"


def test_parallel_failure_persists_completed_sibling_and_resume_does_not_repeat_it():
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("good", "retrieve", "可用来源"),
        ResearchStep("bad", "retrieve", "失败来源"),
    ), ("核对",))
    persisted = []
    calls = {"good": 0, "bad": 0}
    def retrieve(step, run):
        calls[step.id] += 1
        if step.id == "bad":
            raise RuntimeError("provider unavailable")
        time.sleep(0.05)
        return {"artifacts": [{"id": "real-source"}]}
    executor = ResearchExecutor(handlers={"retrieve": retrieve}, persist=persisted.append)
    failed = executor.execute(ResearchRun.new(plan), stop_event=Event(), emit=lambda _: None)
    assert failed.status == "failed"
    assert next(item for item in failed.step_runs if item.step_id == "good").status == "completed"
    assert any(next((step for step in item.step_runs if step.step_id == "good"), None) for item in persisted)
    resumed = executor.resume(failed, stop_event=Event(), emit=lambda _: None)
    assert calls["good"] == 1
    assert calls["bad"] == 2
    assert next(item for item in resumed.step_runs if item.step_id == "good").status == "completed"


def test_parallel_sibling_failure_then_stop_keeps_a_legal_terminal_state():
    """并行兄弟步骤失败后又收到停止：运行必须停在合法终态，不得抛非法转换。

    failed 与 stopped 都是可恢复终态；先落盘 sibling 失败的运行不能再执行
    failed→stopped 转换，否则停止请求会把调用方炸成 ValueError。
    """
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("bad", "retrieve", "失败来源"),
        ResearchStep("good", "retrieve", "可用来源"),
    ), ("核对",))
    stop = Event()

    def retrieve(step, run):
        if step.id == "bad":
            time.sleep(0.02)
            raise RuntimeError("provider unavailable")
        time.sleep(0.2)
        # 兄弟步骤失败已经落盘之后，恢复流/断开观察才把停止事件送达。
        stop.set()
        return {"artifacts": [{"id": "real-source"}]}

    run = ResearchExecutor(handlers={"retrieve": retrieve}).execute(
        ResearchRun.new(plan), stop_event=stop, emit=lambda _: None)

    assert run.status in {"failed", "stopped"}
    assert next(item for item in run.step_runs if item.step_id == "bad").status == "failed"
    assert run.resume_from_step_id


def test_execute_routes_resumable_terminal_run_through_legal_resume():
    """execute() 收到可恢复终态（stopped/failed/partial）时必须走 resume 合法路径。"""
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("t", "tool", "查询", tools=("quote",)),
        ResearchStep("c", "compare", "比较", ("t",)),
    ), ("核对",))
    run = ResearchRun("run", plan, "stopped", (ResearchStepRun("t", "completed"), ResearchStepRun("c", "stopped")))
    calls = {"tool": 0, "compare": 0}

    def tool(step, run): calls["tool"] += 1; return {}
    def compare(step, run): calls["compare"] += 1; return {}

    resumed = ResearchExecutor(handlers={"tool": tool, "compare": compare}).execute(
        run, stop_event=Event(), emit=lambda _: None)

    assert resumed.status == "verifying"
    assert calls == {"tool": 0, "compare": 1}


def test_ordered_step_is_persisted_running_before_its_external_call():
    """步骤必须在外部调用前持久化为 running，而不是只在 completed 后落盘。"""
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("r", "retrieve", "检索"),
        ResearchStep("n", "normalize", "整理", ("r",)),
    ), ("核对",))
    persisted = []
    observed = {}

    def snapshot():
        return {item.step_id: item.status for item in persisted[-1].step_runs}

    def retrieve(step, run):
        observed["retrieve"] = snapshot()
        return {"artifacts": [{"id": "source"}]}

    def normalize(step, run):
        observed["normalize"] = snapshot()
        return {}

    ResearchExecutor(handlers={"retrieve": retrieve, "normalize": normalize}, persist=persisted.append).execute(
        ResearchRun.new(plan), stop_event=Event(), emit=lambda _: None)

    assert observed["retrieve"] == {"r": "running"}
    assert observed["normalize"] == {"r": "completed", "n": "running"}


def test_parallel_steps_are_persisted_running_before_their_external_calls():
    """并行批次的每个步骤也必须在外部调用前落盘为 running。"""
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("r1", "retrieve", "检索一"),
        ResearchStep("r2", "retrieve", "检索二"),
    ), ("核对",))
    persisted = []

    def retrieve(step, run):
        return {"artifacts": [{"id": step.id}]}

    ResearchExecutor(handlers={"retrieve": retrieve}, persist=persisted.append).execute(
        ResearchRun.new(plan), stop_event=Event(), emit=lambda _: None)

    # 每个步骤首次被落盘的状态必须是 running；只在完成后落盘的实现无法满足。
    first_seen = {}
    for item_run in persisted:
        for item in item_run.step_runs:
            first_seen.setdefault(item.step_id, item.status)
    assert first_seen == {"r1": "running", "r2": "running"}
    # 并且同一条持久化记录里两个步骤都处于 running：批次在外部调用前已落盘。
    assert any({item.step_id for item in item_run.step_runs if item.status == "running"} >= {"r1", "r2"}
               for item_run in persisted)


def test_resume_does_not_repeat_completed_external_tool_step():
    scope = Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
    plan = ResearchPlan("研究", scope, (
        ResearchStep("t", "tool", "查询", tools=("quote",)),
        ResearchStep("c", "compare", "比较", ("t",)),
    ), ("核对",))
    run = ResearchRun("run", plan, "failed", (ResearchStepRun("t", "completed"), ResearchStepRun("c", "failed")))
    calls = {"tool": 0, "compare": 0}
    def tool(step, run): calls["tool"] += 1; return {}
    def compare(step, run): calls["compare"] += 1; return {}
    resumed = ResearchExecutor(handlers={"tool": tool, "compare": compare}).resume(run, stop_event=Event(), emit=lambda _: None)
    assert calls == {"tool": 0, "compare": 1}
    assert resumed.step_runs[0].status == "completed"
