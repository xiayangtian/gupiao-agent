from fastapi.testclient import TestClient
from unittest.mock import MagicMock


def test_configuration_error_has_safe_code_and_does_not_claim_disabled(monkeypatch):
    import webapp.server as server
    monkeypatch.setattr(server, 'rag_service', None)
    monkeypatch.setattr(server, '_rag_config', None, raising=False)
    monkeypatch.setattr(server, '_rag_config_error', True, raising=False)
    monkeypatch.setattr(server, '_rag_snapshot_mode', 'unavailable')
    status = TestClient(server.app).get('/api/rag/status').json()
    assert status['error_code'] == 'config_invalid'
    assert status['enabled'] is None


def test_single_ingest_supplies_stable_dedupe_key(monkeypatch):
    import webapp.server as server
    from webapp.tasks import TaskSubmitResult
    monkeypatch.setattr(server, '_rag_config', None, raising=False)
    monkeypatch.setattr(server, 'rag_service', MagicMock())
    monkeypatch.setattr(server, 'rag_store', MagicMock(snapshot_info=lambda: {'writable': True}))
    manager = MagicMock()
    manager.submit_result.return_value = TaskSubmitResult('duplicate')
    monkeypatch.setattr(server, 'task_manager', manager)
    response = TestClient(server.app).post('/api/rag/ingest/one', json={'report_id': '600900:2025-12-31:annual', 'source': 'pdf'})
    assert response.status_code == 409
    assert manager.submit_result.call_args.kwargs['dedupe_key'] == 'rag:pdf:600900:2025-12-31:annual'
    assert manager.submit_result.call_args.kwargs['progressive'] is True


def test_missing_model_refuses_ingest_before_queue(tmp_path, monkeypatch):
    import webapp.server as server
    from financial_report_fetcher.rag.config import RagConfig
    from financial_report_fetcher.rag.qwen_embedding import MODEL_ID, MODEL_REVISION
    cfg = RagConfig(enabled=True, auto_ingest=False, embedding_backend='sentence_transformers',
                    embedding_model=MODEL_ID, embedding_revision=MODEL_REVISION,
                    embedding_model_path=str(tmp_path / 'missing'))
    monkeypatch.setattr(server, '_rag_config', cfg, raising=False)
    monkeypatch.setattr(server, 'rag_service', MagicMock())
    monkeypatch.setattr(server, 'rag_store', MagicMock(snapshot_info=lambda: {'writable': True}))
    manager = MagicMock()
    monkeypatch.setattr(server, 'task_manager', manager)
    response = TestClient(server.app).post('/api/rag/ingest/one', json={'report_id': '600900:2025-12-31:annual', 'source': 'pdf'})
    assert response.status_code == 503
    manager.submit_result.assert_not_called()
    delete = TestClient(server.app).delete('/api/rag/index/600900:2025-12-31:annual/pdf')
    assert delete.status_code == 200


def test_unavailable_index_still_exposes_file_catalog_and_truthful_config(tmp_path, monkeypatch):
    import webapp.server as server
    from financial_report_fetcher.rag.config import RagConfig
    reports = tmp_path / 'reports'; reports.mkdir()
    # Filename identity only; invalid contents must not be read by GET.
    (reports / '测试公司_600900_年报_2025.pdf').write_bytes(b'not-a-real-pdf')
    monkeypatch.setattr(server, 'REPORTS_DIR', str(reports))
    monkeypatch.setattr(server, 'ANALYSIS_DIR', str(tmp_path / 'analysis'))
    monkeypatch.setattr(server, 'rag_service', None)
    monkeypatch.setattr(server, 'rag_store', None)
    monkeypatch.setattr(server, '_rag_snapshot_mode', 'legacy_readonly')
    monkeypatch.setattr(server, '_rag_config', RagConfig(enabled=True, auto_ingest=False), raising=False)
    client = TestClient(server.app)
    status = client.get('/api/rag/status').json()
    assert status['enabled'] is True
    assert status['ready'] is False and status['snapshot_mode'] == 'legacy_readonly'
    assert status['manual_only'] is True
    listing = client.get('/api/rag/files').json()
    assert listing['enabled'] is True and listing['writable'] is False
    assert len(listing['items']) == 1 and listing['items'][0]['added'] is False
