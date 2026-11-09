"""End-to-end generation publication on synthetic Chroma and synthetic files."""
import pytest
from financial_report_fetcher.rag.chunking import Chunk
from financial_report_fetcher.rag.ingest import IngestionService
from financial_report_fetcher.rag.store import RagStore

RID = '600900:2025-12-31:annual'

class Embedder:
    fail = False
    def embed(self, texts):
        if self.fail:
            raise RuntimeError('synthetic failure')
        return [[1., 0., 0.] for _ in texts]

@pytest.fixture
def setup(tmp_path, monkeypatch):
    import financial_report_fetcher.rag.ingest as ingest
    pdf = tmp_path / 'source.pdf'
    pdf.write_bytes(b'synthetic input')
    embedder = Embedder()
    store = RagStore(str(tmp_path / 'store'), embedder)
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    svc = IngestionService(store, reports_dir=str(tmp_path))
    monkeypatch.setattr(ingest, 'chunk_pdf', lambda *args: [Chunk(RID, 'pdf', 'old', 'section', 1, 0)])
    svc.ingest_one(str(pdf), RID)
    yield tmp_path, pdf, embedder, store, svc, ingest, monkeypatch
    store.close()


def test_ingest_parse_failure_preserves_old_generation(setup):
    _, pdf, _, store, svc, ingest, monkeypatch = setup
    old = store.read_manifest()
    monkeypatch.setattr(ingest, 'chunk_pdf', lambda *args: (_ for _ in ()).throw(RuntimeError('parse fail')))
    with pytest.raises(RuntimeError):
        svc.ingest_one(str(pdf), RID, force=True)
    assert store.read_manifest() == old
    assert [row['text'] for row in store.query('query')] == ['old']


def test_empty_pdf_chunks_never_replace_existing_pdf_with_analysis(setup):
    _, pdf, _, store, svc, ingest, monkeypatch = setup
    old = store.read_manifest()
    monkeypatch.setattr(ingest, 'chunk_pdf', lambda *args: [])
    monkeypatch.setattr(svc, '_find_analysis', lambda rid: str(pdf))
    monkeypatch.setattr(ingest, 'chunk_analysis_json', lambda *args: [Chunk(RID, 'analysis', 'analysis', 'section', 1, 0)])
    with pytest.raises(ValueError):
        svc.ingest_one(str(pdf), RID, force=True)
    assert store.read_manifest() == old
    assert [row['text'] for row in store.query('query')] == ['old']


def test_ingest_embedding_failure_preserves_old_generation(setup):
    _, pdf, embedder, store, svc, ingest, monkeypatch = setup
    old = store.read_manifest()
    monkeypatch.setattr(ingest, 'chunk_pdf', lambda *args: [Chunk(RID, 'pdf', 'new', 'section', 1, 0)])
    embedder.fail = True
    with pytest.raises(RuntimeError):
        svc.ingest_file(RID, 'pdf', file_path=str(pdf))
    embedder.fail = False
    assert store.read_manifest() == old
    assert [row['text'] for row in store.query('query')] == ['old']


def test_multiple_services_do_not_drop_earlier_manifest_updates(setup):
    tmp, pdf, _, store, svc, ingest, monkeypatch = setup
    second = IngestionService(store, reports_dir=str(tmp))
    rid2 = '600519:2025-12-31:annual'
    monkeypatch.setattr(ingest, 'chunk_pdf', lambda path, rid, *args: [Chunk(rid, 'pdf', rid, 'section', 1, 0)])
    svc.ingest_file(RID, 'pdf', file_path=str(pdf))
    second.ingest_file(rid2, 'pdf', file_path=str(pdf))
    assert set(store.read_manifest()) >= {RID, rid2}
    assert set(store.list_report_ids()) == {RID, rid2}
