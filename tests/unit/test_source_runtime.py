from concurrent.futures import ThreadPoolExecutor

import pytest


def test_budget_counts_physical_attempts_and_keeps_local_free():
    from webapp.source_runtime import CallBudget

    budget = CallBudget(total=4, market=4, web=2)
    assert all(budget.reserve("market") for _ in range(4))
    assert not budget.reserve("web")
    assert budget.reserve("local")
    assert budget.snapshot() == {"total": 4, "market": 4, "web": 0}


def test_call_budget_seeds_persisted_usage_and_never_reopens_exhausted_capacity():
    from webapp.source_runtime import CallBudget

    budget = CallBudget(3, 2, 2, initial_usage={"total": 2, "market": 1, "web": 1})
    assert budget.snapshot() == {"total": 2, "market": 1, "web": 1}
    assert budget.reserve("market")
    assert not budget.reserve("web")
    assert budget.snapshot() == {"total": 3, "market": 2, "web": 1}

    already_exhausted = CallBudget(1, 1, 1, initial_usage={"total": 2, "market": 2, "web": 0})
    assert not already_exhausted.reserve("market")
    assert already_exhausted.snapshot() == {"total": 2, "market": 2, "web": 0}


def test_duplicate_success_invokes_provider_once():
    from webapp.chat_models import Scope
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(3, 3, 3), lambda call: True)
    call = SourceCall("fixture", "quote", "market", {"symbol": "600900"})
    invocations = []

    def invoke():
        invocations.append("quote")
        return SourceResult("", "fixture", "quote", "market", "success", as_of="2026-09-24")

    first = runtime.call(call, invoke)
    second = runtime.call(call, invoke)
    assert len(invocations) == 1
    assert first == second
    assert runtime.budget.snapshot()["total"] == 1


def test_web_query_arguments_are_safely_attached_to_each_source_result():
    import json

    from webapp.chat_models import Scope
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(1, 1, 1), lambda call: True)
    call = SourceCall("web", "web_search", "web", {"query": "长江电力 api_key=do-not-save"})
    result = runtime.call(call, lambda: SourceResult("", "web", "web_search", "web", "partial"))

    assert json.loads(result.arguments_summary) == {"query": "长江电力 api_key=[已隐藏]"}


def test_market_request_context_is_derived_from_authorized_call_not_invoker_result():
    from webapp.chat_models import Scope
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(1, 1, 1), lambda call: True)
    call = SourceCall("tencent", "quote", "market", {
        "symbol": "sh601398", "request_token": "must-not-be-retained",
    })
    supplied = SourceResult(
        "", "fixture", "quote", "market", "success",
        request_context={"symbol": "sh600519"},
    )
    result = runtime.call(call, lambda: supplied)

    assert dict(result.request_context) == {"symbol": "sh601398"}
    with pytest.raises(TypeError):
        result.request_context["symbol"] = "sh600519"


def test_failed_attempt_consumes_budget_and_is_cached():

    from webapp.chat_models import Scope
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(1, 1, 1), lambda call: True)
    call = SourceCall("fixture", "quote", "market", {})
    invocations = []

    def invoke():
        invocations.append(True)
        return SourceResult("", "fixture", "quote", "market", "failed", error_code="timeout")

    assert runtime.call(call, invoke).status == "failed"
    assert runtime.call(call, invoke).status == "failed"
    assert len(invocations) == 1
    assert runtime.budget.snapshot() == {"total": 1, "market": 1, "web": 0}


def test_unauthorized_call_does_not_consume_budget_or_read_cached_result():
    from webapp.chat_models import Scope
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    allowed = {"value": True}
    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(2, 2, 2), lambda call: allowed["value"])
    call = SourceCall("fixture", "quote", "market", {})
    expected = SourceResult("", "fixture", "quote", "market", "success", as_of="2026-09-24")
    actual = runtime.call(call, lambda: expected)
    assert actual.status == "success"
    assert actual.call_id == "source-1"
    allowed["value"] = False
    assert runtime.call(call, lambda: pytest.fail("unauthorized invoke")).status == "unavailable"
    assert runtime.budget.snapshot()["total"] == 1


def test_runtime_instances_do_not_share_results_or_budget():
    from webapp.chat_models import Scope
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    call = SourceCall("fixture", "quote", "market", {})
    invocations = []
    results = []
    for run_id in range(2):
        runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(1, 1, 1), lambda call: True)
        result = SourceResult("", "fixture", "quote", "market", "success",
                              content=str(run_id), as_of="2026-09-24")
        results.append(runtime.call(call, lambda result=result: (invocations.append(True), result)[1]))
    assert [result.content for result in results] == ["0", "1"]
    assert len(invocations) == 2


def test_cancelled_runtime_rejects_next_source_before_authorization_or_provider_call():
    from webapp.chat_models import Scope
    from webapp.chat_runs import ChatRunCancelled, ChatRunControl
    from webapp.source_runtime import CallBudget, SourceCall, SourceRuntime

    control = ChatRunControl("session", "run", timeout_seconds=10)
    authorizations = []
    invocations = []
    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(2, 2, 2),
                           lambda call: authorizations.append(call.operation) or True,
                           control=control)
    control.cancel("user")

    with pytest.raises(ChatRunCancelled):
        runtime.call(SourceCall("fixture", "next", "market", {}),
                     lambda: invocations.append("called"))
    assert authorizations == []
    assert invocations == []


def test_concurrent_duplicate_calls_invoke_provider_once():
    from webapp.chat_models import Scope
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(2, 2, 2), lambda call: True)
    call = SourceCall("fixture", "quote", "market", {"symbol": "600900"})
    invocations = []

    def invoke():
        invocations.append(True)
        return SourceResult("", "fixture", "quote", "market", "success", as_of="2026-09-24")

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: runtime.call(call, invoke), range(4)))
    assert len(invocations) == 1
    assert len(set(results)) == 1
    assert runtime.budget.snapshot()["total"] == 1
