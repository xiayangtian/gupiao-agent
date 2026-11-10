import threading
import pytest
from webapp.tasks import TaskManager
from webapp.task_store import TaskStorageError


def test_storage_rejection_does_not_use_capacity(tmp_path, monkeypatch):
    manager = TaskManager(max_workers=1, max_queued=0, db_path=str(tmp_path / 'tasks.sqlite3'))
    create = manager._store.create
    monkeypatch.setattr(manager._store, 'create', lambda *_: (_ for _ in ()).throw(TaskStorageError('fixture', RuntimeError('fixture'))))
    try:
        assert manager.submit_result(lambda: None, dedupe_key='a').reason == 'storage_unavailable'
        monkeypatch.setattr(manager._store, 'create', create)
        assert manager.submit_result(lambda: None, dedupe_key='a').reason == 'accepted'
    finally:
        manager.shutdown()


def test_cancel_running_retains_capacity_until_worker_exits(tmp_path):
    manager = TaskManager(max_workers=1, max_queued=0, db_path=str(tmp_path / 'tasks.sqlite3'))
    gate, started = threading.Event(), threading.Event()
    def worker():
        started.set()
        gate.wait(5)
    try:
        first = manager.submit_result(worker, dedupe_key='a')
        assert started.wait(2)
        assert manager.cancel(first.task_id)
        assert manager.submit_result(lambda: None, dedupe_key='b').reason == 'queue_full'
        assert manager.submit_result(lambda: None, dedupe_key='a').reason == 'duplicate'
    finally:
        gate.set()
        manager.shutdown()


def test_queued_cancel_stays_reserved_until_executor_observes_it(tmp_path):
    manager = TaskManager(max_workers=1, max_queued=1, db_path=str(tmp_path / 'tasks.sqlite3'))
    gate, started = threading.Event(), threading.Event()
    def worker():
        started.set()
        gate.wait(5)
    try:
        first = manager.submit_result(worker)
        assert started.wait(2)
        second = manager.submit_result(lambda: None, dedupe_key='queued')
        assert manager.cancel(second.task_id)
        assert manager.submit_result(lambda: None).reason == 'queue_full'
        gate.set()
        manager._futures[second.task_id].result(timeout=3)
        assert manager.get(second.task_id)['status'] == 'cancelled'
        assert manager.submit_result(lambda: None, dedupe_key='queued').reason == 'accepted'
    finally:
        gate.set()
        manager.shutdown()


def test_submit_exception_records_failed_and_releases_reservation(tmp_path, monkeypatch):
    manager = TaskManager(max_workers=1, max_queued=0, db_path=str(tmp_path / 'tasks.sqlite3'))
    real_submit = manager._executor.submit
    monkeypatch.setattr(manager._executor, 'submit', lambda *_: (_ for _ in ()).throw(ValueError('synthetic')))
    try:
        assert manager.submit_result(lambda: None, dedupe_key='a').reason == 'stopping'
        assert not manager._futures and not manager._dedupe_keys
        monkeypatch.setattr(manager._executor, 'submit', real_submit)
        assert manager.submit_result(lambda: None, dedupe_key='a').reason == 'accepted'
    finally:
        manager.shutdown()
