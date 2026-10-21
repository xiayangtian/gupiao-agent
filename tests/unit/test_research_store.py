import json

from webapp.chat_models import Scope
from webapp.chat_store import ChatStore
from webapp.research_models import ResearchAnalysis, ResearchClaim, ResearchPlan, ResearchRun, ResearchStep, ResearchStepRun


def test_research_run_persists_across_reload_and_is_session_bound(tmp_path):
    path = tmp_path / "sessions.json"
    store = ChatStore(str(path))
    owner = store.create_session()["id"]
    other = store.create_session()["id"]
    plan = ResearchPlan("研究", Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"]), (ResearchStep("r", "retrieve", "检索"),), ("核对",))
    run = ResearchRun.new(plan).transition("running").transition("stopped")
    store.save_research_run(owner, run)
    assert ChatStore(str(path)).get_research_run(owner, run.id).status == "stopped"
    assert store.get_research_run(other, run.id) is None


def _analysis():
    return ResearchAnalysis((ResearchClaim(
        "claim-1", "当前披露支持有限结论。", "evidence_based_inference",
        fact_ids=("fact_12345678",), status="partial",
    ),), ("缺少更多期间数据",), "结构化研究分析摘要。")


def _plan():
    return ResearchPlan("研究", Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"]), (
        ResearchStep("retrieve", "retrieve", "检索"),
        ResearchStep("answer", "answer", "综合", ("retrieve",)),
    ), ("核对",))


def test_research_analysis_round_trips_through_chat_store(tmp_path):
    path = tmp_path / "sessions.json"
    store = ChatStore(str(path))
    sid = store.create_session()["id"]
    analysis = _analysis()
    run = ResearchRun("analysis-run", _plan(), "partial", (
        ResearchStepRun("retrieve", "completed"),
        ResearchStepRun("answer", "completed", result_summary="受控综合。", analysis=analysis),
    ))
    store.save_research_run(sid, run)

    loaded = ChatStore(str(path)).get_research_run(sid, run.id)

    assert loaded is not None
    assert loaded.step_runs[1].analysis == analysis


def test_legacy_research_run_without_analysis_field_still_loads(tmp_path):
    path = tmp_path / "sessions.json"
    store = ChatStore(str(path))
    sid = store.create_session()["id"]
    run = ResearchRun("legacy-run", _plan(), "partial", (
        ResearchStepRun("retrieve", "completed"),
        ResearchStepRun("answer", "completed", result_summary="旧格式临时答案。", analysis=_analysis()),
    ))
    store.save_research_run(sid, run)
    payload = json.loads(path.read_text(encoding="utf-8"))
    answer_step = payload["research_runs"][run.id]["run"]["step_runs"][1]
    answer_step.pop("analysis")
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    loaded = ChatStore(str(path)).get_research_run(sid, run.id)

    assert loaded is not None
    assert loaded.step_runs[1].analysis is None
    assert loaded.step_runs[1].result_summary == "旧格式临时答案。"
