"""Task 5 gates: concurrent readers, capacity limits, GC failure isolation."""
import json
import threading

import pytest

from financial_report_fetcher.rag.chunking import Chunk
from financial_report_fetcher.rag.snapshot_models import SnapshotLimits, SnapshotWriteError
from financial_report_fetcher.rag.store import RagStore

RID = '600900:2025-12-31:annual'


class Embedder:
    def embed(self, texts):
        return [[1., 0., 0.] for _ in texts]


def _chunks(prefix, count=3):
    return [Chunk(RID, 'pdf', f'{prefix}-{i}', 'section', 1, i) for i in range(count)]


def _store(tmp_path, **limits):
    store = RagStore(str(tmp_path / 'store'), Embedder(), limits=SnapshotLimits(**limits))
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    old = store.prepare_replacement(_chunks('old'), report_id=RID, source='pdf')
    store.replace(old, manifest={RID: {'pdf_hash': 'old', 'pdf_chunks': 3}})
    return store


def test_concurrent_reader_never_observes_mixed_generation(tmp_path):
    store = _store(tmp_path)
    stop = threading.Event()
    old_seen = threading.Event()
    new_seen = threading.Event()
    observed = []
    errors = []

    def reader():
        try:
            while not stop.is_set():
                hits = store.query('query', top_k=10)
                prefixes = {hit['text'].split('-')[0] for hit in hits}
                observed.append(prefixes)
                if prefixes == {'old'}:
                    old_seen.set()
                if prefixes == {'new2'}:
                    new_seen.set()
                assert store.count_chunks() == 3
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        assert old_seen.wait(timeout=10), 'reader did not observe old generation'
        for round_no in range(3):
            prepared = store.prepare_replacement(
                _chunks(f'new{round_no}'), report_id=RID, source='pdf')
            store.replace(prepared, manifest={RID: {'pdf_hash': f'new{round_no}', 'pdf_chunks': 3}})
        assert new_seen.wait(timeout=10), 'reader did not observe new generation'
    finally:
        stop.set()
        thread.join(timeout=30)
        store.close()

    assert not errors
    assert observed
    for prefixes in observed:
        assert len(prefixes) == 1, prefixes


def test_payload_limit_rejection_keeps_active_generation(tmp_path):
    store = _store(tmp_path, max_payload_bytes=1024)
    prepared = store.prepare_replacement(_chunks('huge', count=50), report_id=RID, source='pdf')
    before = store.read_manifest()
    with pytest.raises(SnapshotWriteError):
        store.replace(prepared, manifest={RID: {'pdf_hash': 'huge', 'pdf_chunks': 50}})
    assert store.read_manifest() == before
    assert {hit['text'].split('-')[0] for hit in store.query('query', top_k=10)} == {'old'}
    store.close()


def test_min_free_space_rejection_keeps_active_generation(tmp_path, monkeypatch):
    import financial_report_fetcher.rag.snapshot_builder as builder
    store = _store(tmp_path)
    prepared = store.prepare_replacement(_chunks('new'), report_id=RID, source='pdf')
    monkeypatch.setattr(builder.shutil, 'disk_usage',
                        lambda path: type('U', (), {'free': 0})())
    before = store.read_manifest()
    with pytest.raises(SnapshotWriteError):
        store.replace(prepared, manifest={RID: {'pdf_hash': 'new', 'pdf_chunks': 3}})
    assert store.read_manifest() == before
    assert {hit['text'].split('-')[0] for hit in store.query('query', top_k=10)} == {'old'}
    store.close()


def test_copy_deadline_rejection_keeps_active_generation(tmp_path, monkeypatch):
    import financial_report_fetcher.rag.snapshot_builder as builder
    store = _store(tmp_path, copy_timeout_seconds=1)
    prepared = store.prepare_replacement(_chunks('new'), report_id=RID, source='pdf')
    ticks = iter([0.0, 0.0] + [10.0] * 20)
    monkeypatch.setattr(builder.time, 'monotonic', lambda: next(ticks))
    before = store.read_manifest()
    with pytest.raises(SnapshotWriteError):
        store.replace(prepared, manifest={RID: {'pdf_hash': 'new', 'pdf_chunks': 3}})
    assert store.read_manifest() == before
    store.close()


def test_gc_failure_does_not_change_active(tmp_path, monkeypatch):
    """回收中途失败不得改动已发布版本，reader 仍只看到活动版本。"""
    import uuid
    store = _store(tmp_path)
    active = store.read_manifest()
    generation = uuid.uuid4().hex
    owned = tmp_path / 'store' / '.snapshots-v2' / 'owned'
    (owned / f'{generation}.json').write_text(json.dumps({
        'generation': generation, 'collection': f'gpv2_{generation}',
        'state': 'allocated', 'descriptor': None}))
    store._client.create_collection(f'gpv2_{generation}')

    def boom(name):
        raise RuntimeError('delete blocked')

    monkeypatch.setattr(store._client, 'delete_collection', boom)
    with pytest.raises(RuntimeError):
        store.collect_garbage()
    assert store.read_manifest() == active
    assert {hit['text'].split('-')[0] for hit in store.query('query', top_k=10)} == {'old'}
    store.close()


def test_windows_lock_failure_and_release_are_fail_closed(monkeypatch):
    import sys
    from types import SimpleNamespace
    import financial_report_fetcher.rag.snapshot as snapshot
    from financial_report_fetcher.rag.snapshot_models import SnapshotBusyError
    calls = []
    def locking(fd, mode, length):
        calls.append((fd, mode, length))
        if mode == 1:
            raise OSError('locked')
    monkeypatch.setitem(sys.modules, 'msvcrt', SimpleNamespace(
        LK_NBLCK=1, LK_UNLCK=2, locking=locking))
    monkeypatch.setattr(snapshot.os, 'lseek', lambda *args: 0)
    with monkeypatch.context() as scoped:
        scoped.setattr(snapshot.os, 'name', 'nt')
        with pytest.raises(SnapshotBusyError):
            snapshot._lock(123)
        snapshot._unlock(123)
    assert calls == [(123, 1, 1), (123, 2, 1)]


def test_gc_keeps_active_and_previous_then_reclaims(tmp_path):
    store = _store(tmp_path)
    first = store.read_manifest()
    stale = store.prepare_replacement(_chunks('stale'), report_id=RID, source='pdf')
    store.replace(stale, manifest={RID: {'pdf_hash': 'stale', 'pdf_chunks': 3}})
    store.collect_garbage()
    names = {c.name for c in store._client.list_collections()}
    active = json.loads((tmp_path / 'store' / '.snapshots-v2' / 'active.json').read_text())
    assert active['collection'] in names
    assert len(names) == 2  # active + protected previous
    assert store.read_manifest() != first
    store.close()
