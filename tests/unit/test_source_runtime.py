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


def test_cancelled_same_key_waiter_returns_while_first_call_is_blocked():
    from threading import Event
    from webapp.chat_models import Scope
    from webapp.chat_runs import ChatRunCancelled, ChatRunControl
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    control = ChatRunControl('session', 'run', timeout_seconds=10)
    entered, release, waiter_authorized = Event(), Event(), Event()
    authorizations = []

    def authorize(_call):
        authorizations.append(True)
        if len(authorizations) == 2:
            waiter_authorized.set()
        return True

    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(2, 2, 2), authorize, control=control)
    call = SourceCall('fixture', 'quote', 'market', {})

    def invoke():
        entered.set()
        assert release.wait(20)
        return SourceResult('', 'fixture', 'quote', 'market', 'success')

    def wait_for_same_key():
        return runtime.call(call, lambda: pytest.fail('duplicate provider call'))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(runtime.call, call, invoke)
        try:
            assert entered.wait(2)
            waiter = pool.submit(wait_for_same_key)
            assert waiter_authorized.wait(2)
            control.cancel('user')
            with pytest.raises(ChatRunCancelled):
                waiter.result(timeout=5)
            assert not first.done()
            assert runtime.budget.snapshot() == {'total': 1, 'market': 1, 'web': 0}
        finally:
            release.set()
        result = first.result(timeout=2)
    assert result.status == 'success'
    runtime.control = None
    assert runtime.call(call, lambda: pytest.fail('cache missed')) == result


def test_same_key_waiter_observes_tightened_deadline_before_first_finishes():
    from threading import Event
    from webapp.chat_models import Scope
    from webapp.chat_runs import ChatRunControl, ChatRunDeadlineExceeded
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    control = ChatRunControl('session', 'run', 10)
    entered, release, waiting = Event(), Event(), Event()
    calls = []
    def authorize(_):
        calls.append(1)
        if len(calls) == 2:
            waiting.set()
        return True
    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(2, 2, 2), authorize, control=control)
    call = SourceCall('fixture', 'quote', 'market')
    def invoke():
        entered.set()
        assert release.wait(20)
        return SourceResult('', 'fixture', 'quote', 'market', 'success')
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(runtime.call, call, invoke)
        try:
            assert entered.wait(2)
            second = pool.submit(runtime.call, call, lambda: pytest.fail('duplicate invocation'))
            assert waiting.wait(2)
            control.tighten_deadline(0.1)
            with pytest.raises(ChatRunDeadlineExceeded):
                second.result(timeout=5)
            assert not first.done()
            assert runtime.budget.snapshot()['total'] == 1
        finally:
            release.set()
        result = first.result(timeout=2)
    runtime.control = None
    assert runtime.call(call, lambda: pytest.fail('cache missed')) == result


def test_uncontrolled_same_key_waits_and_reuses_first_result():
    from threading import Event
    from webapp.chat_models import Scope
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    entered, release, waiting = Event(), Event(), Event()
    calls = []
    def authorize(_):
        calls.append(1)
        if len(calls) == 2:
            waiting.set()
        return True
    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(2, 2, 2), authorize)
    call = SourceCall('fixture', 'quote', 'market')
    def invoke():
        entered.set()
        assert release.wait(20)
        return SourceResult('', 'fixture', 'quote', 'market', 'success')
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(runtime.call, call, invoke)
        try:
            assert entered.wait(2)
            second = pool.submit(runtime.call, call, lambda: pytest.fail('duplicate invocation'))
            assert waiting.wait(2)
            assert not second.done()
        finally:
            release.set()
        assert first.result(timeout=2) == second.result(timeout=2)
    assert runtime.budget.snapshot()['total'] == 1


def test_same_key_lock_released_when_post_acquire_control_check_raises():
    from webapp.chat_models import Scope
    from webapp.chat_runs import ChatRunCancelled
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    class Control:
        checks = 0
        def check_active(self):
            self.checks += 1
            if self.checks == 3:
                assert runtime._locks[runtime._key(call)].locked()
                raise ChatRunCancelled('cancelled')
        def remaining_seconds(self):
            return 10
    control = Control()
    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(2, 2, 2), lambda _: True, control=control)
    call = SourceCall('fixture', 'quote', 'market')
    with pytest.raises(ChatRunCancelled):
        runtime.call(call, lambda: pytest.fail('cancelled invocation'))
    assert control.checks == 3
    assert not runtime._locks[runtime._key(call)].locked()
    assert runtime.budget.snapshot()['total'] == 0
    runtime.control = None
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(runtime.call, call, lambda: SourceResult('', 'fixture', 'quote', 'market', 'success'))
        assert result.result(timeout=5).status == 'success'


def test_cancelled_same_key_waiter_does_not_claim_sqlite_ledger(tmp_path, monkeypatch):
    import sqlite3
    from threading import Event, RLock
    from webapp.chat_models import Scope
    from webapp.chat_runs import ChatRunCancelled, ChatRunControl
    from webapp.source_call_ledger import SQLiteSourceCallLedger
    from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime

    connection = sqlite3.connect(tmp_path / 'ledger.sqlite3', check_same_thread=False, isolation_level=None)
    ledger = SQLiteSourceCallLedger(connection, RLock())
    ledger.setup()
    claims = []
    original_claim = ledger.claim
    def claim(**kwargs):
        claims.append(kwargs['call'])
        return original_claim(**kwargs)
    monkeypatch.setattr(ledger, 'claim', claim)
    entered, release, waiter_waiting = Event(), Event(), Event()
    control = ChatRunControl('session', 'run', timeout_seconds=30)
    authorizations = []
    def authorize(_call):
        authorizations.append(True)
        if len(authorizations) == 2:
            waiter_waiting.set()
        return True
    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(2, 2, 2), authorize,
                            control=control, ledger=ledger, run_id='run')
    call = SourceCall('fixture', 'quote', 'market')
    invocations = []
    def invoke():
        invocations.append(True)
        entered.set()
        assert release.wait(20)
        return SourceResult('', 'fixture', 'quote', 'market', 'success')
    try:
        with ThreadPoolExecutor(max_workers=1) as first_pool, ThreadPoolExecutor(max_workers=1, thread_name_prefix='waiter') as waiter_pool:
            first = first_pool.submit(runtime.call, call, invoke)
            try:
                assert entered.wait(5)
                waiter = waiter_pool.submit(runtime.call, call, lambda: pytest.fail('duplicate invocation'))
                assert waiter_waiting.wait(5)
                assert claims == [call]
                before = ledger.usage('run')
                assert before == {'total': 1, 'market': 1, 'web': 0}
                assert connection.execute('SELECT COUNT(*) FROM agent_source_call_ledger').fetchone()[0] == 1
                control.cancel('user')
                with pytest.raises(ChatRunCancelled):
                    waiter.result(timeout=5)
                assert not first.done()
                assert claims == [call]
                assert ledger.usage('run') == before
                assert connection.execute('SELECT COUNT(*) FROM agent_source_call_ledger').fetchone()[0] == 1
            finally:
                release.set()
            result = first.result(timeout=5)
        runtime.control = None
        assert runtime.call(call, lambda: pytest.fail('cache missed')) == result
        assert invocations == [True]
        assert claims == [call]
        assert ledger.usage('run') == before
    finally:
        connection.close()


def test_cancelled_waiter_observed_in_key_lock_acquire_never_claims():
    from threading import Event, Lock
    from unittest.mock import Mock
    from webapp.chat_models import Scope
    from webapp.chat_runs import ChatRunCancelled, ChatRunControl
    from webapp.source_runtime import CallBudget, SourceCall, SourceRuntime

    class ObservableLock:
        def __init__(self):
            self.lock = Lock()
            self.waiting = Event()
            self.lock.acquire()

        def acquire(self, timeout):
            if self.lock.acquire(blocking=False):
                return True
            self.waiting.set()
            return self.lock.acquire(timeout=timeout)

        def release(self):
            self.lock.release()

    control = ChatRunControl('session', 'run', 10)
    ledger = Mock()
    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(2, 2, 2), lambda _: True,
                            control=control, ledger=ledger, run_id='run')
    call = SourceCall('fixture', 'quote', 'market')
    lock = ObservableLock()
    runtime._locks[runtime._key(call)] = lock
    invoke = Mock()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            waiter = pool.submit(runtime.call, call, invoke)
            assert lock.waiting.wait(5)
            control.cancel('user')
            with pytest.raises(ChatRunCancelled):
                waiter.result(timeout=5)
        invoke.assert_not_called()
        ledger.claim.assert_not_called()
        assert runtime.budget.snapshot()['total'] == 0
    finally:
        lock.release()


def test_cancel_after_waiter_acquires_released_key_lock_releases_without_claim():
    from threading import Event, Lock
    from unittest.mock import Mock
    from webapp.chat_models import Scope
    from webapp.chat_runs import ChatRunCancelled, ChatRunControl
    from webapp.source_runtime import CallBudget, SourceCall, SourceRuntime

    class RacingLock:
        def __init__(self):
            self.lock = Lock()
            self.lock.acquire()
            self.waiting, self.acquired, self.resume = Event(), Event(), Event()

        def acquire(self, timeout):
            if not self.lock.acquire(blocking=False):
                self.waiting.set()
                if not self.lock.acquire(timeout=timeout):
                    return False
            self.acquired.set()
            assert self.resume.wait(5)
            return True

        def release(self):
            self.lock.release()

    control = ChatRunControl('session', 'run', 10)
    ledger = Mock()
    runtime = SourceRuntime(Scope.whole_corpus(), CallBudget(2, 2, 2), lambda _: True,
                            control=control, ledger=ledger, run_id='run')
    call = SourceCall('fixture', 'quote', 'market')
    lock = RacingLock()
    runtime._locks[runtime._key(call)] = lock
    invoke = Mock()
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiter = pool.submit(runtime.call, call, invoke)
        try:
            assert lock.waiting.wait(5)
            lock.release()
            assert lock.acquired.wait(5)
            control.cancel('user')
        finally:
            lock.resume.set()
        with pytest.raises(ChatRunCancelled):
            waiter.result(timeout=5)
    assert not lock.lock.locked()
    invoke.assert_not_called()
    ledger.claim.assert_not_called()
    assert runtime.budget.snapshot()['total'] == 0
