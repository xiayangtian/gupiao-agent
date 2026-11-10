from fastapi.testclient import TestClient
from unittest.mock import MagicMock


def test_uninitialized_rag_status_does_not_change_stock_health(monkeypatch):
    import webapp.server as server
    monkeypatch.setattr(server, 'rag_service', None)
    monkeypatch.setattr(server, '_rag_snapshot_mode', 'uninitialized', raising=False)
    monkeypatch.setattr(server, 'stock_index', MagicMock(is_ready=True))
    client = TestClient(server.app)
    status = client.get('/api/rag/status').json()
    assert status['ready'] is False and status['writable'] is False
    assert status['snapshot_mode'] == 'uninitialized'
    assert client.get('/api/health').json()['index_ready'] is True


def test_active_rag_status_reports_generation(monkeypatch):
    import webapp.server as server
    service = MagicMock()
    service.status.return_value = {'reports': {}, 'total_chunks': 0}
    store = MagicMock()
    store.snapshot_info.return_value = {'snapshot_mode': 'active', 'generation': 'abc', 'ready': True, 'writable': True}
    monkeypatch.setattr(server, 'rag_service', service)
    monkeypatch.setattr(server, 'rag_store', store)
    client = TestClient(server.app)
    status = client.get('/api/rag/status').json()
    assert status['snapshot_mode'] == 'active' and status['generation'] == 'abc'


def test_write_preflight_rejects_unavailable_snapshot_without_task(monkeypatch):
    import webapp.server as server
    from financial_report_fetcher.rag.snapshot_models import SnapshotUnavailableError
    store = MagicMock()
    store.snapshot_info.side_effect = SnapshotUnavailableError('sensitive internal path')
    manager = MagicMock()
    monkeypatch.setattr(server, 'rag_store', store)
    monkeypatch.setattr(server, 'rag_service', MagicMock())
    monkeypatch.setattr(server, 'task_manager', manager)
    client = TestClient(server.app)
    response = client.post('/api/rag/ingest')
    assert response.status_code == 503
    assert 'sensitive internal path' not in response.text
    manager.submit_result.assert_not_called()


def test_partial_ingest_failure_is_task_failure(monkeypatch):
    import webapp.server as server
    from financial_report_fetcher.rag.ingest import IngestResult
    from concurrent.futures import Future
    manager = MagicMock()
    def run_inline(fn, *, dedupe_key):
        assert dedupe_key == 'rag:all'
        with __import__('pytest').raises(RuntimeError, match='部分报告索引失败'):
            fn()
        from webapp.tasks import TaskSubmitResult
        return TaskSubmitResult('accepted', 'task-id')
    manager.submit_result.side_effect = run_inline
    monkeypatch.setattr(server, 'task_manager', manager)
    monkeypatch.setattr(server, 'rag_store', MagicMock(snapshot_info=lambda: {'writable': True}))
    service = MagicMock()
    service.ingest_all.return_value = IngestResult(errors=['internal path'])
    monkeypatch.setattr(server, 'rag_service', service)
    response = TestClient(server.app).post('/api/rag/ingest')
    assert response.json() == {'task_id': 'task-id'}
