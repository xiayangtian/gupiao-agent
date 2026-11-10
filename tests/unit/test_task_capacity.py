import threading
from webapp.tasks import TaskManager


def test_queue_configuration_accepts_zero_and_rejects_invalid(monkeypatch, caplog):
    from webapp.tasks import _default_max_queued
    monkeypatch.setenv('TASK_MAX_QUEUED', '0')
    assert _default_max_queued() == 0
    for value in ('-1', 'bad'):
        monkeypatch.setenv('TASK_MAX_QUEUED', value)
        assert _default_max_queued() == 8
    assert 'TASK_MAX_QUEUED 无效' in caplog.text


def test_capacity_and_duplicate_admission_are_atomic(tmp_path):
    manager = TaskManager(max_workers=1, max_queued=1, db_path=str(tmp_path / 'tasks.sqlite3'))
    gate = threading.Event()
    started = threading.Event()
    def worker():
        started.set()
        gate.wait(timeout=5)
    try:
        first = manager.submit_result(worker, dedupe_key='report-a')
        assert first.reason == 'accepted'
        assert started.wait(2)
        assert manager.submit_result(worker, dedupe_key='report-a').reason == 'duplicate'
        second = manager.submit_result(worker, dedupe_key='report-b')
        assert second.reason == 'accepted'
        assert manager.submit_result(worker, dedupe_key='report-c').reason == 'queue_full'
    finally:
        gate.set()
        manager.shutdown()


def test_competing_submitters_cannot_overbook(tmp_path):
    manager = TaskManager(max_workers=1, max_queued=1, db_path=str(tmp_path / 'tasks.sqlite3'))
    gate, started = threading.Event(), threading.Event()
    def worker():
        started.set()
        gate.wait(timeout=5)
    try:
        assert manager.submit_result(worker).reason == 'accepted'
        assert started.wait(2)
        barrier = threading.Barrier(3)
        results = []
        def submit():
            barrier.wait()
            results.append(manager.submit_result(worker).reason)
        threads = [threading.Thread(target=submit) for _ in range(2)]
        for thread in threads: thread.start()
        barrier.wait()
        for thread in threads: thread.join(2)
        assert sorted(results) == ['accepted', 'queue_full']
    finally:
        gate.set()
        manager.shutdown()
