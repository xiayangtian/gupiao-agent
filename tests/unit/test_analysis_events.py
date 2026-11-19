import threading
import time

from webapp.task_store import TaskStore
from webapp.tasks import TaskManager


def _db_path(tmp_path):
    return str(tmp_path / "tasks.sqlite3")


def test_events_are_monotonic_and_replay_after_cursor(tmp_path):
    store = TaskStore(_db_path(tmp_path))
    store.create("t1")

    first = store.append_event("t1", "quick.ready", {"quick": {"conclusions": []}})
    second = store.append_event(
        "t1", "section.ready", {"section": {"section_id": "cash", "title": "现金流"}}
    )

    assert second.id > first.id
    assert [event.id for event in store.list_events("t1", after_id=first.id)] == [second.id]
    store.close()


def test_event_and_snapshot_are_updated_in_one_transaction(tmp_path):
    store = TaskStore(_db_path(tmp_path))
    store.create("t1")

    store.append_event("t1", "job.stage_changed", {"stage": "fast_ready"})
    store.append_event("t1", "quick.ready", {
        "quick": {"conclusions": [{"id": "q1"}]},
        "evidence_catalog": {"e1": {"value": "100"}},
    })
    store.append_event("t1", "section.ready", {"section": {"section_id": "cash"}})
    store.append_event(
        "t1", "section.updated", {"section": {"section_id": "cash", "title": "已更新"}}
    )

    snapshot = store.get("t1")["result"]
    assert snapshot["stage"] == "fast_ready"
    assert snapshot["quick"]["conclusions"] == [{"id": "q1"}]
    assert snapshot["evidence_catalog"] == {"e1": {"value": "100"}}
    assert snapshot["sections"] == [{"section_id": "cash", "title": "已更新"}]
    store.close()


def test_progressive_evidence_errors_and_visualizations_survive_snapshot_reload(tmp_path):
    path = _db_path(tmp_path)
    store = TaskStore(path)
    store.create("t1")
    store.append_event("t1", "quick.ready", {"quick": {"conclusions": []},
                       "errors": [{"code": "STRUCTURED_SOURCE_FAILED"}], "evidence_catalog": {"a": {}}})
    store.append_event("t1", "job.stage_changed", {"stage": "deep_processing", "errors": [{"code": "theme_planning_failed"}]})
    store.append_event("t1", "extraction.page_started", {"phase": "ocr", "page": 3})
    store.append_event("t1", "extraction.page_completed", {"phase": "ocr", "page": 3, "status": "partial"})
    store.append_event("t1", "theme.started", {"candidate_id": "income"})
    store.append_event("t1", "theme.filtered", {"candidate_id": "risk", "reason": "证据不足"})
    store.append_event("t1", "section.updated", {"section": {"section_id": "income"}, "evidence_catalog": {"a": {}, "b": {}}})
    store.append_event("t1", "visualizations.ready", {"visualizations": {"version": 1, "cards": []},
                       "evidence_catalog": {"a": {}, "chart-source": {}}})
    assert "chart-source" in store.get("t1")["result"]["evidence_catalog"]
    store.append_event("t1", "evidence.updated", {"evidence_catalog": {"a": {"pdf_support_ids": ["p"]}, "p": {}},
                       "evidence_summary": {"total": 2}})
    store.close()
    reopened = TaskStore(path)
    snapshot = reopened.get("t1")["result"]
    assert snapshot["stage"] == "deep_processing"
    assert snapshot["errors"] == [{"code": "theme_planning_failed"}]
    assert snapshot["evidence_catalog"]["a"]["pdf_support_ids"] == ["p"]
    assert snapshot["evidence_summary"] == {"total": 2}
    assert snapshot["visualizations"] == {"version": 1, "cards": []}
    assert snapshot["sections"] == [{"section_id": "income"}]
    assert snapshot["extractionPages"]["3"]["status"] == "partial"
    assert snapshot["currentTheme"] == "income"
    assert snapshot["filteredTopics"] == [{"candidate_id": "risk", "reason": "证据不足"}]
    reopened.close()


def test_manager_eventful_submit_injects_emit_and_wakes_waiter(tmp_path):
    manager = TaskManager(db_path=_db_path(tmp_path))
    release = threading.Event()

    def fn(emit):
        emit("quick.ready", {"quick": {"conclusions": []}})
        release.wait(timeout=2)
        return {"stage": "completed"}

    task_id = manager.submit(fn, eventful=True)
    events = manager.wait_for_events(task_id, after_id=0, timeout=2.0)

    assert [event.event_type for event in events] == ["quick.ready"]
    assert manager.get(task_id)["result"]["quick"] == {"conclusions": []}
    release.set()
    manager.shutdown()


def test_eventful_task_serializes_domain_result_with_to_dict(tmp_path):
    manager = TaskManager(db_path=_db_path(tmp_path))

    class Result:
        def to_dict(self):
            return {"stage": "completed", "sections": []}

    task_id = manager.submit(lambda emit: Result(), eventful=True)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and manager.get(task_id)["status"] != "done":
        time.sleep(0.01)

    assert manager.get(task_id)["result"] == {"stage": "completed", "sections": []}
    manager.shutdown()


def test_wait_for_events_times_out_without_busy_polling(tmp_path):
    manager = TaskManager(db_path=_db_path(tmp_path))
    release = threading.Event()
    task_id = manager.submit(lambda: release.wait(timeout=2))

    started = time.monotonic()
    events = manager.wait_for_events(task_id, after_id=0, timeout=0.05)

    assert events == []
    assert time.monotonic() - started >= 0.04
    release.set()
    manager.shutdown()


def test_cleanup_removes_events_with_old_terminal_task(tmp_path):
    store = TaskStore(_db_path(tmp_path), history_limit=0)
    store.create("t1")
    store.append_event("t1", "job.completed", {"analysis": {"stage": "completed"}})
    store.update("t1", status="done")

    assert store.cleanup() == 1
    assert store.list_events("t1") == []
    store.close()
