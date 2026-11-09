"""Candidate construction against isolated synthetic Chroma collections."""
import chromadb
import pytest

from financial_report_fetcher.rag.chunking import Chunk
from financial_report_fetcher.rag.snapshot_builder import build_candidate
from financial_report_fetcher.rag.snapshot_models import SnapshotLimits, SnapshotWriteError
from financial_report_fetcher.rag.store import prepare_snapshot_replacement

RID = '600900:2025-12-31:annual'
OTHER = '600519:2025-12-31:annual'


class Embedder:
    def embed(self, texts):
        return [[1.0, 0.0, 0.0] for _ in texts]


def prepared():
    chunk = Chunk(RID, 'pdf', 'new', 'section', 1, 0)
    return prepare_snapshot_replacement([chunk], report_id=RID, source='pdf',
                                         embedder=Embedder(), embedding_model='synthetic')


@pytest.fixture
def collections(tmp_path):
    client = chromadb.PersistentClient(path=str(tmp_path / 'chroma'))
    old = client.create_collection('old_collection')
    new = client.create_collection('new_collection')
    old.upsert(ids=['old', 'other', 'analysis'], documents=['old', 'other', 'analysis'],
               metadatas=[{'report_id': RID, 'source': 'pdf'},
                          {'report_id': OTHER, 'source': 'pdf'},
                          {'report_id': RID, 'source': 'analysis'}],
               embeddings=[[1., 0., 0.], [0., 1., 0.], [0., 0., 1.]])
    return old, new


def test_candidate_replaces_only_matching_report_source_and_verifies_readback(collections, tmp_path):
    old, candidate = collections
    result = build_candidate(old, candidate, prepared(), limits=SnapshotLimits(min_free_bytes=1), storage_path=str(tmp_path))
    assert old.count() == 3 and candidate.count() == 3
    rows = candidate.get(include=['documents', 'metadatas', 'embeddings'])
    assert sorted(rows['documents']) == ['analysis', 'new', 'other']
    idx = rows['documents'].index('other')
    assert list(rows['embeddings'][idx]) == [0., 1., 0.]
    assert result.count == 3 and len(result.records_sha256) == 64


def test_failed_candidate_copy_preserves_active_collection(collections, tmp_path, monkeypatch):
    old, candidate = collections
    def fail(*args, **kwargs):
        raise RuntimeError('synthetic candidate failure')
    monkeypatch.setattr(candidate, 'upsert', fail)
    with pytest.raises(RuntimeError):
        build_candidate(old, candidate, prepared(), limits=SnapshotLimits(min_free_bytes=1), storage_path=str(tmp_path))
    assert old.count() == 3
    assert sorted(old.get(include=['documents'])['documents']) == ['analysis', 'old', 'other']


def test_readback_corruption_is_rejected(collections, tmp_path, monkeypatch):
    old, candidate = collections
    real_get = candidate.get
    def corrupted(*args, **kwargs):
        rows = real_get(*args, **kwargs)
        if rows['ids']:
            rows['documents'][0] = 'tampered'
        return rows
    monkeypatch.setattr(candidate, 'get', corrupted)
    with pytest.raises(SnapshotWriteError, match='verification'):
        build_candidate(old, candidate, prepared(), limits=SnapshotLimits(min_free_bytes=1), storage_path=str(tmp_path))
    assert old.count() == 3


def test_candidate_must_not_be_active_even_when_empty(tmp_path):
    client = chromadb.PersistentClient(path=str(tmp_path / 'chroma'))
    active = client.create_collection('empty_active')
    with pytest.raises(SnapshotWriteError):
        build_candidate(active, active, prepared(), limits=SnapshotLimits(min_free_bytes=1), storage_path=str(tmp_path))
    assert active.count() == 0


def test_insufficient_space_rejects_before_candidate_writes(collections, tmp_path, monkeypatch):
    from collections import namedtuple
    import financial_report_fetcher.rag.snapshot_builder as builder
    old, candidate = collections
    disk = namedtuple('disk', ['total', 'used', 'free'])
    monkeypatch.setattr(builder.shutil, 'disk_usage', lambda _: disk(1, 0, 1))
    with pytest.raises(SnapshotWriteError, match='space'):
        build_candidate(old, candidate, prepared(), limits=SnapshotLimits(min_free_bytes=1), storage_path=str(tmp_path))
    assert candidate.count() == 0 and old.count() == 3


def test_payload_limit_refuses_without_touching_active(collections, tmp_path):
    old, candidate = collections
    with pytest.raises(SnapshotWriteError):
        build_candidate(old, candidate, prepared(), limits=SnapshotLimits(min_free_bytes=1, max_payload_bytes=1), storage_path=str(tmp_path))
    assert old.count() == 3
