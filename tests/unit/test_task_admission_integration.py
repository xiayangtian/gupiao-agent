from datetime import date
import threading
from fastapi.testclient import TestClient
from financial_report_fetcher.models import ReportMeta, ReportType
from webapp.tasks import TaskManager


def test_analysis_duplicate_and_capacity_via_api(tmp_path, monkeypatch):
    import webapp.server as server
    gate, started = threading.Event(), threading.Event()
    manager = TaskManager(max_workers=1, max_queued=0, db_path=str(tmp_path / 'tasks.sqlite3'))
    meta = ReportMeta(company_id='600900', company_name='测试', report_type=ReportType.ANNUAL,
                      period=date(2025,12,31), download_url='https://example.invalid', title='测试')
    monkeypatch.setattr(server, 'task_manager', manager)
    monkeypatch.setattr(server, '_require_ai', lambda: None)
    monkeypatch.setattr(server, '_find_report_meta', lambda *args: meta)
    def ensure(_):
        started.set()
        gate.wait(5)
        raise RuntimeError('synthetic end')
    monkeypatch.setattr(server, '_ensure_pdf', ensure)
    client = TestClient(server.app)
    try:
        url = '/api/reports/600900/2025-12-31/analyze'
        first = client.post(url, json={})
        assert first.status_code == 200
        assert started.wait(2)
        assert client.post(url, json={}).status_code == 409
        other = client.post('/api/reports/600901/2025-12-31/analyze', json={})
        assert other.status_code == 503
        assert '队列已满' in other.json()['detail']
    finally:
        gate.set()
        manager.shutdown()
