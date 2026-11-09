"""Input preparation tests use synthetic chunks and never open a Chroma database."""
import math

import pytest

from financial_report_fetcher.rag.chunking import Chunk
from financial_report_fetcher.rag.snapshot_models import SnapshotWriteError
from financial_report_fetcher.rag.store import prepare_snapshot_replacement, verify_prepared_replacement

RID = '600900:2025-12-31:annual'


def chunk(text='old', *, rid=RID, source='pdf'):
    return Chunk(rid, source, text, 'section', 1, 0)


class Embedder:
    def __init__(self, vectors=None):
        self.vectors = vectors
        self.calls = 0

    def embed(self, texts):
        self.calls += 1
        return self.vectors if self.vectors is not None else [[1.0, 0.0, 0.0] for _ in texts]


def test_preparation_freezes_all_input_and_is_deterministic():
    original = chunk()
    e = Embedder()
    prepared = prepare_snapshot_replacement([original], report_id=RID, source='pdf',
                                            embedder=e, embedding_model='synthetic')
    original.text = 'changed'
    original.meta['injected'] = True
    assert prepared.records[0].text == 'old'
    assert 'injected' not in prepared.records[0].metadata
    repeat = prepare_snapshot_replacement([chunk()], report_id=RID, source='pdf',
                                         embedder=Embedder(), embedding_model='synthetic')
    assert prepared.input_digest == repeat.input_digest
    with pytest.raises((AttributeError, TypeError)):
        prepared.records[0].text = 'altered'


@pytest.mark.parametrize('items,source', [
    ([], 'pdf'),
    ([chunk(), chunk()], 'pdf'),
    ([chunk(rid='600519:2025-12-31:annual')], 'pdf'),
    ([chunk(source='analysis')], 'pdf'),
    ([chunk(source='other')], None),
])
def test_invalid_chunks_rejected_before_embedding(items, source):
    embedder = Embedder()
    with pytest.raises(SnapshotWriteError):
        prepare_snapshot_replacement(items, report_id=RID, source=source,
                                     embedder=embedder, embedding_model='synthetic')
    assert embedder.calls == 0


def test_forged_replacement_cannot_claim_other_report():
    from dataclasses import replace
    prepared = prepare_snapshot_replacement([chunk()], report_id=RID, source='pdf',
                                            embedder=Embedder(), embedding_model='synthetic')
    forged = replace(prepared, report_id='600519:2025-12-31:annual')
    with pytest.raises(SnapshotWriteError):
        verify_prepared_replacement(forged)


def test_identity_overrides_in_metadata_are_rejected_before_embedding():
    item = chunk()
    item.meta['report_id'] = '600519:2025-12-31:annual'
    embedder = Embedder()
    with pytest.raises(SnapshotWriteError):
        prepare_snapshot_replacement([item], report_id=RID, source='pdf',
                                     embedder=embedder, embedding_model='synthetic')
    assert embedder.calls == 0


@pytest.mark.parametrize('vectors', [[], [[1.0]], [[math.nan, 0.0]], [[math.inf, 0.0]], [[True, 0.0]], [[]]])
def test_invalid_embedding_rejected(vectors):
    kwargs = {'expected_dimension': 3} if vectors == [[1.0]] else {}
    with pytest.raises(SnapshotWriteError):
        prepare_snapshot_replacement([chunk()], report_id=RID, source='pdf',
                                     embedder=Embedder(vectors), embedding_model='synthetic', **kwargs)
