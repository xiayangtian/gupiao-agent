"""Offline init and startup safeguards; isolated temporary paths only."""
import pytest
from financial_report_fetcher.rag.snapshot_models import SnapshotUnavailableError
from financial_report_fetcher.rag.store import RagStore


class Embedder:
    def embed(self, texts):
        return [[1.0, 0.0, 0.0] for _ in texts]


def test_new_qwen_snapshot_refuses_nonempty_unrelated_directory(tmp_path):
    from financial_report_fetcher.rag.qwen_embedding import MODEL_ID, MODEL_REVISION
    from financial_report_fetcher.rag.config import RagConfig
    cfg = RagConfig(embedding_backend='sentence_transformers', embedding_model=MODEL_ID,
                    embedding_revision=MODEL_REVISION)
    (tmp_path / 'unrelated.txt').write_text('preserve')
    store = RagStore(str(tmp_path), Embedder(), embedding_model=cfg.embedding_identity())
    with pytest.raises(SnapshotUnavailableError):
        store.initialize_snapshot(confirm_offline=True, embedding_model=cfg.embedding_identity())
    assert (tmp_path / 'unrelated.txt').read_text() == 'preserve'
    assert not (tmp_path / '.snapshots-v2').exists()
    store.close()


def test_constructor_does_not_create_or_open_uninitialized_chroma(tmp_path):
    root = tmp_path / 'missing'
    store = RagStore(str(root), Embedder())
    try:
        assert not root.exists()
        with pytest.raises(SnapshotUnavailableError):
            store.count_chunks()
    finally:
        store.close()


def test_explicit_empty_init_reopens_published_empty_generation(tmp_path):
    store = RagStore(str(tmp_path), Embedder())
    try:
        store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
        assert store.count_chunks() == 0
        assert store.read_manifest() == {}
    finally:
        store.close()
    reopened = RagStore(str(tmp_path), Embedder())
    try:
        assert reopened.count_chunks() == 0
    finally:
        reopened.close()


def test_reopen_rejects_changed_collection_with_same_count(tmp_path):
    import chromadb
    from financial_report_fetcher.rag.chunking import Chunk
    store = RagStore(str(tmp_path), Embedder())
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    rid = '600900:2025-12-31:annual'
    prepared = store.prepare_replacement([Chunk(rid, 'pdf', 'original', 'section', 1, 0)], report_id=rid, source='pdf')
    store.replace(prepared, manifest={rid: {'pdf_hash': 'x', 'pdf_chunks': 1}})
    import json
    active = json.loads((tmp_path / '.snapshots-v2' / 'active.json').read_text())
    store.close()
    client = chromadb.PersistentClient(path=str(tmp_path / '.snapshots-v2' / 'chroma'))
    collection = client.get_collection(active['collection'])
    original = collection.get(include=['metadatas'])
    collection.upsert(ids=original['ids'], documents=['tampered'], metadatas=original['metadatas'], embeddings=[[1.,0.,0.]])
    with pytest.raises(SnapshotUnavailableError):
        RagStore(str(tmp_path), Embedder())


def test_gc_retains_active_previous_and_leased_older_generation(tmp_path):
    import json
    from financial_report_fetcher.rag.chunking import Chunk
    store = RagStore(str(tmp_path), Embedder())
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    rid = '600900:2025-12-31:annual'
    def update(text):
        chunk = Chunk(rid, 'pdf', text, 'section', 1, 0)
        prepared = store.prepare_replacement([chunk], report_id=rid, source='pdf')
        store.replace(prepared, manifest={rid: {'pdf_hash': text, 'pdf_chunks': 1}})
    update('one')
    with store._coordinator.read() as leased:
        update('two')
        update('three')
        store.collect_garbage()
        names = {x.name for x in store._client.list_collections()}
        assert leased.collection in names
        assert store._client.get_collection(leased.collection).count() == 1
    store.collect_garbage()
    active = json.loads((tmp_path / '.snapshots-v2' / 'active.json').read_text())
    names = {x.name for x in store._client.list_collections()}
    assert active['collection'] in names
    assert 'gpv2_' + active['parent_generation'] in names
    assert leased.collection not in names
    assert len(names) == 2
    store.close()


def test_inconsistent_manifest_is_rejected_before_publish(tmp_path):
    from financial_report_fetcher.rag.chunking import Chunk
    store = RagStore(str(tmp_path), Embedder())
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    rid = '600900:2025-12-31:annual'
    prepared = store.prepare_replacement([Chunk(rid, 'pdf', 'one', 'section', 1, 0)], report_id=rid, source='pdf')
    before = store.read_manifest()
    with pytest.raises(SnapshotUnavailableError):
        store.replace(prepared, manifest={rid: {'pdf_chunks': 7}})
    assert store.read_manifest() == before and store.count_chunks() == 0
    store.close()


def test_explicit_removal_preserves_other_source_and_allows_empty(tmp_path):
    from financial_report_fetcher.rag.chunking import Chunk
    store = RagStore(str(tmp_path), Embedder())
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    rid = '600900:2025-12-31:annual'
    for source in ('pdf', 'analysis'):
        item = Chunk(rid, source, source, 'section', 1, 0)
        prepared = store.prepare_replacement([item], report_id=rid, source=source)
        store.replace(prepared, manifest={rid: {'pdf_chunks': 1, 'analysis_chunks': int(source == 'analysis')}})
    store.remove([rid], source='pdf', manifest={rid: {'pdf_chunks': 0, 'analysis_chunks': 1}})
    assert store.count_source_chunks(rid, 'pdf') == 0
    assert store.count_source_chunks(rid, 'analysis') == 1
    store.remove([rid], source=None, manifest={})
    assert store.count_chunks() == 0
    store.close()
    reopened = RagStore(str(tmp_path), Embedder())
    assert reopened.count_chunks() == 0
    reopened.close()


def test_partial_candidate_before_publication_is_reclaimed_after_restart(tmp_path):
    import json, uuid, chromadb
    from financial_report_fetcher.rag.snapshot_models import SnapshotLimits
    store = RagStore(str(tmp_path), Embedder())
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    active = json.loads((tmp_path / '.snapshots-v2' / 'active.json').read_text())
    generation = uuid.uuid4().hex
    owned = tmp_path / '.snapshots-v2' / 'owned'
    (owned / (generation + '.json')).write_text(json.dumps({
        'generation': generation, 'collection': 'gpv2_' + generation,
        'state': 'allocated', 'descriptor': None}))
    store._client.create_collection('gpv2_' + generation)
    store.collect_garbage()
    assert 'gpv2_' + generation not in {c.name for c in store._client.list_collections()}
    assert not (owned / (generation + '.json')).exists()
    assert active['collection'] in {c.name for c in store._client.list_collections()}
    store.close()


def test_unknown_collection_is_never_deleted(tmp_path):
    store = RagStore(str(tmp_path), Embedder())
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    store._client.create_collection('unowned_collection')
    store.collect_garbage()
    assert 'unowned_collection' in {item.name for item in store._client.list_collections()}
    store.close()


def test_corrupt_ownership_prevents_gc_and_keeps_all_collections(tmp_path):
    store = RagStore(str(tmp_path), Embedder())
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    store._client.create_collection('unowned_collection')
    owned = tmp_path / '.snapshots-v2' / 'owned'
    (owned / ('a' * 32 + '.json')).write_text('{bad')
    with pytest.raises(SnapshotUnavailableError):
        store.collect_garbage()
    assert len(store._client.list_collections()) == 2
    store.close()


def test_init_without_confirmation_does_not_touch_files(tmp_path):
    store = RagStore(str(tmp_path), Embedder())
    try:
        with pytest.raises(SnapshotUnavailableError):
            store.initialize_snapshot(confirm_offline=False, embedding_model='synthetic')
        assert list(tmp_path.iterdir()) == []
    finally:
        store.close()


def test_offline_import_uses_copy_and_preserves_legacy_files(tmp_path, monkeypatch):
    import hashlib, json
    import chromadb
    root = tmp_path / 'legacy'
    root.mkdir()
    rid = '600900:2025-12-31:annual'
    legacy = chromadb.PersistentClient(path=str(root))
    collection = legacy.create_collection('annual_reports')
    collection.upsert(ids=['x'], documents=['legacy synthetic'],
                      metadatas=[{'report_id': rid, 'source': 'pdf'}], embeddings=[[1.,0.,0.]])
    (root / 'manifest.json').write_text(json.dumps({'__identity_version__': 2, rid: {'pdf_chunks': 1, 'pdf_hash': 'x'}}))
    def fingerprints():
        return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in root.rglob('*') if p.is_file() and '.snapshots-v2' not in p.parts}
    before = fingerprints()
    store = RagStore(str(root), Embedder())
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    assert fingerprints() == before
    assert store.count_source_chunks(rid, 'pdf') == 1
    assert store.query('query')[0]['text'] == 'legacy synthetic'
    store.close()


def test_open_rejects_configured_embedding_model_mismatch(tmp_path):
    store = RagStore(str(tmp_path), Embedder(), embedding_model='synthetic')
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    store.close()
    with pytest.raises(SnapshotUnavailableError):
        RagStore(str(tmp_path), Embedder(), embedding_model='different-model')
    reopened = RagStore(str(tmp_path), Embedder(), embedding_model='synthetic')
    reopened.close()


def test_legacy_changed_during_import_never_publishes(tmp_path, monkeypatch):
    import json
    import chromadb
    import financial_report_fetcher.rag.snapshot_builder as builder
    root = tmp_path / 'legacy'
    root.mkdir()
    client = chromadb.PersistentClient(path=str(root))
    client.create_collection('annual_reports')
    manifest = root / 'manifest.json'
    manifest.write_text(json.dumps({'__identity_version__': 2}))
    real = builder.build_candidate
    def changed(*args, **kwargs):
        result = real(*args, **kwargs)
        manifest.write_text(json.dumps({'__identity_version__': 2, '__changed__': True}))
        return result
    monkeypatch.setattr(builder, 'build_candidate', changed)
    store = RagStore(str(root), Embedder())
    with pytest.raises(SnapshotUnavailableError):
        store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    assert not (root / '.snapshots-v2' / 'active.json').exists()
    store.close()


def test_legacy_not_implicitly_opened_or_overwritten(tmp_path):
    data = tmp_path / 'chroma.sqlite3'
    data.write_bytes(b'legacy synthetic')
    store = RagStore(str(tmp_path), Embedder())
    try:
        with pytest.raises(SnapshotUnavailableError):
            store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
        assert data.read_bytes() == b'legacy synthetic'
    finally:
        store.close()
