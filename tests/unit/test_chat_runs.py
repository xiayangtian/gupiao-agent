import asyncio
from concurrent.futures import Future
import threading
import time

import pytest

from webapp.chat_runs import (
    ChatEventChannel,
    ChatRunCancelled,
    ChatRunControl,
    ChatRunDeadlineExceeded,
    ChatRunRegistry,
)


def test_run_control_cancel_is_idempotent_and_keeps_first_reason():
    control = ChatRunControl("session-a", "run-a", timeout_seconds=2)

    assert control.cancel("user") is True
    assert control.cancel("disconnect") is False
    assert control.cancelled
    assert control.cancel_reason == "user"
    with pytest.raises(ChatRunCancelled):
        control.check_active()


def test_run_control_can_only_tighten_its_original_deadline():
    control = ChatRunControl("session-a", "run-a", timeout_seconds=5)
    original_deadline = control.deadline

    control.tighten_deadline(2)
    tightened_deadline = control.deadline
    control.tighten_deadline(10)

    assert tightened_deadline < original_deadline
    assert control.deadline == tightened_deadline


def test_run_control_deadline_uses_monotonic_time_and_raises():
    control = ChatRunControl("session-a", "run-a", timeout_seconds=0.01)
    time.sleep(0.02)

    assert control.remaining_seconds() == 0
    with pytest.raises(ChatRunDeadlineExceeded):
        control.check_active()


def test_event_channel_applies_backpressure_and_releases_after_receive():
    async def scenario():
        control = ChatRunControl("s", "r", timeout_seconds=2)
        channel = ChatEventChannel(maxsize=1)
        publisher_result = []
        assert channel.publish({"event": 1}, control)

        publisher = threading.Thread(target=lambda: publisher_result.append(
            channel.publish({"event": 2}, control)
        ))
        publisher.start()
        await asyncio.sleep(0.05)
        assert publisher.is_alive(), "second event should wait while the bounded channel is full"
        assert await channel.receive(timeout=0.5) == {"event": 1}
        publisher.join(timeout=1)
        assert publisher_result == [True]
        assert await channel.receive(timeout=0.5) == {"event": 2}
        channel.close()
        assert await channel.receive(timeout=0.1) is None

    asyncio.run(scenario())


def test_event_channel_cancel_unblocks_a_producer_waiting_on_full_queue():
    async def scenario():
        control = ChatRunControl("s", "r", timeout_seconds=3)
        channel = ChatEventChannel(maxsize=1)
        channel.publish({"event": 1}, control)
        publisher_result = []
        publisher = threading.Thread(target=lambda: publisher_result.append(
            channel.publish({"event": 2}, control)
        ))
        publisher.start()
        await asyncio.sleep(0.03)
        control.cancel("user")
        publisher.join(timeout=1)
        assert not publisher.is_alive()
        assert publisher_result == [False]
        channel.close()

    asyncio.run(scenario())


def test_detach_releases_backpressure_without_cancelling_worker():
    control = ChatRunControl("s", "r", timeout_seconds=2)
    channel = ChatEventChannel(maxsize=1)
    assert channel.publish({"event": 1}, control)
    results = []
    publisher = threading.Thread(target=lambda: results.append(
        channel.publish({"event": 2}, control)
    ))
    publisher.start()
    try:
        channel.detach()
        publisher.join(timeout=1)
        assert not publisher.is_alive()
        assert results == [True]
        assert not control.cancelled
        for i in range(10):
            assert channel.publish({"event": i}, control, terminal=True)
        assert channel.qsize <= 1
    finally:
        channel.close()
        publisher.join(timeout=1)


def test_close_wakes_async_consumer_and_rejects_new_events():
    async def scenario():
        channel = ChatEventChannel(maxsize=1)
        waiting = asyncio.create_task(channel.receive(timeout=2))
        await asyncio.sleep(0)
        channel.close()
        assert await asyncio.wait_for(waiting, timeout=0.5) is None
        control = ChatRunControl("s", "r", timeout_seconds=1)
        assert channel.publish({"late": True}, control) is False

    asyncio.run(scenario())


def test_registry_enforces_capacity_and_releases_it_when_run_finishes():
    registry = ChatRunRegistry(max_workers=1)
    started = threading.Event()
    release = threading.Event()

    def blocking(control):
        started.set()
        release.wait(1)

    first = ChatRunControl("s1", "r1", timeout_seconds=2)
    second = ChatRunControl("s2", "r2", timeout_seconds=2)
    assert registry.start(first, blocking)
    assert started.wait(1)
    assert registry.start(second, lambda _control: None) is False
    release.set()
    assert registry.wait("r1", timeout=1)
    registry.finish("r1")
    assert registry.start(second, lambda _control: None)
    assert registry.wait("r2", timeout=1)
    registry.finish("r2")
    assert registry.active_count == 0
    registry.shutdown()


def test_registry_immediate_completion_does_not_register_callback_under_lock(monkeypatch):
    registry = ChatRunRegistry(max_workers=1)
    calls = []

    class CompletedFuture(Future):
        def add_done_callback(self, callback):
            # A completed Future invokes its callback synchronously. Fail before
            # entering _worker_done rather than hanging the test on its lock.
            assert not registry._lock.locked(), "completed callback would deadlock start()"
            return super().add_done_callback(callback)

    def immediate_submit(target, control):
        future = CompletedFuture()
        future.set_result(target(control))
        return future

    monkeypatch.setattr(registry._executor, "submit", immediate_submit)
    try:
        for run_id in ("run-a", "run-b"):
            control = ChatRunControl("session-a", run_id, timeout_seconds=2)
            assert registry.start(control, lambda item: calls.append(item.run_id))
            assert registry.wait(run_id, timeout=0.1)
            registry.finish(run_id)
            assert registry.active_count == 0
        assert calls == ["run-a", "run-b"]
    finally:
        registry.shutdown()


def test_registry_cancel_requires_matching_session_and_active_run():
    registry = ChatRunRegistry(max_workers=1)
    started = threading.Event()
    release = threading.Event()

    def blocking(_control):
        started.set()
        release.wait(1)

    control = ChatRunControl("session-a", "run-a", timeout_seconds=2)
    assert registry.start(control, blocking)
    assert started.wait(1)
    assert registry.cancel("session-b", "run-a") is False
    assert control.cancelled is False
    assert registry.cancel("session-a", "run-a") is True
    assert control.cancelled
    release.set()
    assert registry.wait("run-a", timeout=1)
    assert registry.cancel("session-a", "run-a") is False
    registry.shutdown()


def test_registry_registers_before_real_worker_starts(monkeypatch):
    registry = ChatRunRegistry(max_workers=1)
    entered = threading.Event()
    release = threading.Event()
    seen = []
    submit = registry._executor.submit

    def worker(control):
        entry = registry._runs.get(control.run_id)
        seen.append(entry is not None and entry.control is control)
        entered.set()
        release.wait(2)
        seen.append(registry.active_runs(control.session_id))

    def submit_after_entry(target, control):
        future = submit(target, control)
        assert entered.wait(1)
        return future

    monkeypatch.setattr(registry._executor, 'submit', submit_after_entry)
    try:
        assert registry.start(ChatRunControl('s', 'r', 5), worker)
        release.set()
        assert registry.wait('r', 2)
        assert seen == [True, [{'run_id': 'r'}]]
        registry.finish('r')
    finally:
        release.set()
        registry.shutdown()


@pytest.mark.parametrize('operation', ['active_runs', 'cancel', 'finish'])
def test_registry_worker_first_public_operation(operation):
    registry = ChatRunRegistry(max_workers=1)
    done = threading.Event()
    release = threading.Event()
    results = []

    def worker(control):
        if operation == 'active_runs':
            results.append(registry.active_runs('s'))
        elif operation == 'cancel':
            results.append(registry.cancel('s', 'r'))
        else:
            results.append(registry.finish('r'))
        done.set()
        release.wait(2)

    try:
        control = ChatRunControl('s', 'r', 5)
        assert registry.start(control, worker)
        assert done.wait(1)
        assert results == {'active_runs': [[{'run_id': 'r'}]], 'cancel': [True], 'finish': [None]}[operation]
        release.set()
        assert registry.wait('r', 1)
        registry.finish('r')
        assert registry.active_count == 0
    finally:
        release.set()
        registry.shutdown()


@pytest.mark.parametrize('error', [RuntimeError('unavailable'), ValueError('unexpected')])
def test_registry_submit_failure_rolls_back_registration_and_capacity(monkeypatch, error):
    registry = ChatRunRegistry(max_workers=1)
    original_submit = registry._executor.submit
    observed = []
    control = ChatRunControl('s', 'r', 5)

    def fail(_target, current):
        entry = registry._runs.get(current.run_id)
        observed.append(entry is not None and entry.control is current)
        raise error

    monkeypatch.setattr(registry._executor, 'submit', fail)
    try:
        if isinstance(error, RuntimeError):
            assert registry.start(control, lambda _: None) is False
        else:
            with pytest.raises(ValueError, match='unexpected'):
                registry.start(control, lambda _: None)
        assert observed == [True]
        assert registry.active_count == 0
        assert registry.active_runs('s') == []
        monkeypatch.setattr(registry._executor, 'submit', original_submit)
        assert registry.start(control, lambda _: None)
        assert registry.wait('r', 1)
        registry.finish('r')
        assert registry.active_count == 0
    finally:
        registry.shutdown()


def test_registry_submit_raising_after_acceptance_does_not_stop_worker(monkeypatch):
    registry = ChatRunRegistry(max_workers=1)
    submit = registry._executor.submit
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def worker(_control):
        entered.set()
        release.wait(2)
        finished.set()

    def accept_then_raise(target, control):
        submit(target, control)
        assert entered.wait(1)
        raise RuntimeError('raised after acceptance')

    monkeypatch.setattr(registry._executor, 'submit', accept_then_raise)
    try:
        assert registry.start(ChatRunControl('s', 'r', 5), worker) is False
        assert registry.active_count == 0
        release.set()
        assert finished.wait(1)
    finally:
        release.set()
        registry.shutdown()
