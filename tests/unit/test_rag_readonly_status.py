def test_listing_and_status_do_not_acquire_writer(tmp_path, monkeypatch):
    from financial_report_fetcher.rag.store import RagStore
    from financial_report_fetcher.rag.ingest import IngestionService
    class Embedder:
        def embed(self, texts):
            return [[1., 0., 0.] for _ in texts]
    store = RagStore(str(tmp_path / 'index'), Embedder())
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    service = IngestionService(store, reports_dir=str(tmp_path / 'reports'))
    def reject():
        raise AssertionError('GET acquired write transaction')
    monkeypatch.setattr(store, 'write_transaction', reject)
    assert service.list_files() == []
    assert service.status()['total_chunks'] == 0
    store.close()
