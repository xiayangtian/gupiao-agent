"""隔离 OCR 进程的协议、隐私和生命周期测试。"""

import sys
import os
import threading
import time

import pytest

from financial_report_fetcher.evidence.ocr import IsolatedPaddleBackend, OcrCancelled, OcrUnavailable, PaddleStructureBackend, select_ocr_backend


def _worker(tmp_path, source):
    path = tmp_path / "fake_worker.py"
    path.write_text(source, encoding="utf-8")
    return path


def test_isolated_backend_reuses_process_and_does_not_pass_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "synthetic-secret")
    script = _worker(tmp_path, '''
import json, os, sys
for line in sys.stdin:
    item = json.loads(line)
    block = {"page_number":item["page"],"label":"text","text":str(os.getenv("TAVILY_API_KEY")),
             "confidence":0.9,"bbox":None,"block_id":"b1"}
    print(json.dumps({"ok":True,"blocks":[block]}), flush=True)
''')
    backend = IsolatedPaddleBackend(sys.executable, worker_path=script, cache_dir=tmp_path / "cache", timeout=5)
    try:
        first = backend.extract_page("sample.pdf", 1)
        pid = backend.process_id
        second = backend.extract_page("sample.pdf", 2)
        assert backend.process_id == pid
        assert [first[0].page_number, second[0].page_number] == [1, 2]
        assert first[0].text == "None"
    finally:
        backend.close()
    assert backend.process_id is None
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_isolated_backend_reports_unavailable_and_stops_timed_out_worker(tmp_path):
    unavailable = _worker(tmp_path, '''
import json, sys
for line in sys.stdin:
    print(json.dumps({"ok":False,"kind":"unavailable","message":"missing"}), flush=True)
''')
    backend = IsolatedPaddleBackend(sys.executable, worker_path=unavailable, cache_dir=tmp_path / "cache", timeout=5)
    with pytest.raises(OcrUnavailable):
        backend.extract_page("sample.pdf", 1)
    backend.close()

    slow = _worker(tmp_path, '''
import sys, time
for line in sys.stdin:
    time.sleep(10)
''')
    backend = IsolatedPaddleBackend(sys.executable, worker_path=slow, cache_dir=tmp_path / "cache", timeout=0.1)
    with pytest.raises(TimeoutError):
        backend.extract_page("sample.pdf", 1)
    assert backend.process_id is None


def test_backend_selection_prefers_project_isolated_runtime_if_present(tmp_path):
    assert isinstance(select_ocr_backend(tmp_path), PaddleStructureBackend)
    executable = tmp_path / ".venv-ocr" / "bin" / "python"
    executable.parent.mkdir(parents=True)
    executable.write_text("", encoding="utf-8")
    executable.chmod(0o755)
    assert isinstance(select_ocr_backend(tmp_path), IsolatedPaddleBackend)


def test_isolated_backend_can_cancel_active_page_without_waiting_for_timeout(tmp_path):
    slow = _worker(tmp_path, '''
import sys, time
for line in sys.stdin:
    time.sleep(10)
''')
    backend = IsolatedPaddleBackend(sys.executable, worker_path=slow, cache_dir=tmp_path / "cache", timeout=30)
    stop = threading.Event()
    outcomes = []
    def run():
        try:
            backend.extract_page_cancellable("sample.pdf", 1, stop)
        except Exception as exc:
            outcomes.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    deadline = time.monotonic() + 2
    while backend.process_id is None and time.monotonic() < deadline:
        time.sleep(0.01)
    stop.set()
    thread.join(2)
    assert not thread.is_alive()
    assert len(outcomes) == 1 and isinstance(outcomes[0], OcrCancelled)
    assert backend.process_id is None


def test_chart_timeout_preserves_already_recognized_text_and_stops_worker(tmp_path):
    script = _worker(tmp_path, '''
import json, sys, time
for line in sys.stdin:
    page = json.loads(line)["page"]
    block = {"page_number":page,"label":"text","text":"已识别正文","confidence":0.9,"bbox":None,"block_id":"b1"}
    print(json.dumps({"ok":True,"partial":True,"blocks":[block]}), flush=True)
    time.sleep(10)
''')
    backend = IsolatedPaddleBackend(sys.executable, worker_path=script, cache_dir=tmp_path / "cache", timeout=.2)
    blocks = backend.extract_page("sample.pdf", 1)
    assert [(item.label, item.text) for item in blocks] == [("text", "已识别正文"), ("chart_timeout", "图表解析超时")]
    assert backend.process_id is None


def test_final_result_replaces_interim_result_and_reuses_worker(tmp_path):
    script = _worker(tmp_path, '''
import json, sys
for line in sys.stdin:
    page = json.loads(line)["page"]
    def block(text): return {"page_number":page,"label":"text","text":text,"confidence":0.9,"bbox":None,"block_id":"b1"}
    print(json.dumps({"ok":True,"partial":True,"blocks":[block("初步")]}), flush=True)
    print(json.dumps({"ok":True,"blocks":[block("最终")]}), flush=True)
''')
    backend = IsolatedPaddleBackend(sys.executable, worker_path=script, cache_dir=tmp_path / "cache", timeout=5)
    try:
        assert [item.text for item in backend.extract_page("sample.pdf", 1)] == ["最终"]
        pid = backend.process_id
        assert [item.text for item in backend.extract_page("sample.pdf", 2)] == ["最终"]
        assert backend.process_id == pid
    finally:
        backend.close()


def test_chart_worker_exit_preserves_interim_text(tmp_path):
    script = _worker(tmp_path, '''
import json, sys
for line in sys.stdin:
    page = json.loads(line)["page"]
    block = {"page_number":page,"label":"text","text":"正文","confidence":0.9,"bbox":None,"block_id":"b1"}
    print(json.dumps({"ok":True,"partial":True,"blocks":[block]}), flush=True)
    sys.exit(1)
''')
    backend = IsolatedPaddleBackend(sys.executable, worker_path=script, cache_dir=tmp_path / "cache", timeout=5)
    blocks = backend.extract_page("sample.pdf", 1)
    assert [item.label for item in blocks] == ["text", "chart_unavailable"]
    assert backend.process_id is None


def test_cancellation_after_interim_result_does_not_publish_partial_page(tmp_path):
    script = _worker(tmp_path, '''
import json, sys, time
for line in sys.stdin:
    page = json.loads(line)["page"]
    block = {"page_number":page,"label":"text","text":"正文","confidence":0.9,"bbox":None,"block_id":"b1"}
    print(json.dumps({"ok":True,"partial":True,"blocks":[block]}), flush=True)
    time.sleep(10)
''')
    backend = IsolatedPaddleBackend(sys.executable, worker_path=script, cache_dir=tmp_path / "cache", timeout=30)
    stop = threading.Event()
    outcomes = []
    def run():
        try:
            outcomes.append(backend.extract_page_cancellable("sample.pdf", 1, stop))
        except Exception as exc:
            outcomes.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    deadline = time.monotonic() + 2
    while backend.process_id is None and time.monotonic() < deadline:
        time.sleep(.01)
    time.sleep(.1)
    stop.set()
    thread.join(2)
    assert not thread.is_alive() and len(outcomes) == 1 and isinstance(outcomes[0], OcrCancelled)
    assert backend.process_id is None


def test_queued_page_can_cancel_without_waiting_for_another_request(tmp_path):
    backend = IsolatedPaddleBackend(sys.executable, cache_dir=tmp_path / "cache", timeout=30)
    stop = threading.Event()
    outcomes = []
    backend._lock.acquire()
    try:
        def run():
            try:
                backend.extract_page_cancellable("sample.pdf", 1, stop)
            except Exception as exc:
                outcomes.append(exc)
        thread = threading.Thread(target=run)
        thread.start()
        stop.set()
        thread.join(2)
        assert not thread.is_alive()
        assert len(outcomes) == 1 and isinstance(outcomes[0], OcrCancelled)
    finally:
        backend._lock.release()


def test_worker_failure_after_partial_preserves_text_and_marks_chart_incomplete(tmp_path):
    script = _worker(tmp_path, '''
import json, sys
for line in sys.stdin:
    page = json.loads(line)["page"]
    block = {"page_number":page,"label":"text","text":"已识别正文","confidence":0.9,"bbox":None,"block_id":"b1"}
    print(json.dumps({"ok":True,"partial":True,"blocks":[block]}), flush=True)
    print(json.dumps({"ok":False,"kind":"failed","message":"内部错误"}), flush=True)
''')
    backend = IsolatedPaddleBackend(sys.executable, worker_path=script, cache_dir=tmp_path / 'cache', timeout=5)
    try:
        blocks = backend.extract_page('sample.pdf', 1)
        assert [(block.label, block.text) for block in blocks] == [
            ('text', '已识别正文'), ('chart_unavailable', '图表解析未完成')]
        assert backend.process_id is None
    finally:
        backend.close()
