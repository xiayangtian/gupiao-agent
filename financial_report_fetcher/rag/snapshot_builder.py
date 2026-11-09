"""Build and verify unpublished candidate collections; never mutate the active one."""
import hashlib
import math
import shutil
import time
from dataclasses import dataclass

from .snapshot_models import SnapshotLimits, SnapshotWriteError, canonical
from .store import PreparedReplacement


@dataclass(frozen=True)
class CandidateResult:
    count: int
    records_sha256: str
    payload_bytes: int


def _row(record_id, text, metadata, vector, dimension):
    if hasattr(vector, 'tolist'):
        vector = vector.tolist()
    if (not isinstance(record_id, str) or not record_id or not isinstance(text, str)
            or not isinstance(metadata, dict) or not isinstance(vector, (list, tuple))
            or len(vector) != dimension):
        raise SnapshotWriteError('invalid snapshot record')
    values = [float(value) for value in vector]
    if not all(math.isfinite(value) for value in values):
        raise SnapshotWriteError('invalid snapshot vector')
    try:
        encoded = canonical({'id': record_id, 'text': text, 'metadata': metadata, 'embedding': values})
        meta_size = len(canonical(metadata))
    except (ValueError, TypeError) as exc:
        raise SnapshotWriteError('invalid snapshot record') from exc
    return record_id, text, metadata, values, hashlib.sha256(encoded).hexdigest(), len(text.encode('utf-8')) + meta_size + 4 * len(values)


def _pages(collection, batch):
    offset = 0
    while True:
        data = collection.get(limit=batch, offset=offset, include=['documents', 'metadatas', 'embeddings'])
        ids = data['ids']
        if not ids:
            break
        documents, metadata, vectors = data['documents'], data['metadatas'], data['embeddings']
        if any(value is None or len(value) != len(ids) for value in (documents, metadata, vectors)):
            raise SnapshotWriteError('incomplete snapshot record')
        yield zip(ids, documents, metadata, vectors)
        offset += len(ids)


def _summary(rows):
    return hashlib.sha256(canonical(sorted(rows.items()))).hexdigest()


def verify_collection(collection, *, dimension: int | None, count: int, digest: str, batch_size: int) -> None:
    """Verify persisted snapshot contents against the published descriptor."""
    if collection.count() != count:
        raise SnapshotWriteError('snapshot record count mismatch')
    if count and dimension is None:
        raise SnapshotWriteError('snapshot dimension missing')
    actual = {}
    for page in _pages(collection, batch_size):
        for ident, text, meta, vec in page:
            row = _row(ident, text, meta, vec, dimension)
            if ident in actual:
                raise SnapshotWriteError('duplicate snapshot record id')
            actual[ident] = row[4]
    if len(actual) != count or _summary(actual) != digest:
        raise SnapshotWriteError('snapshot verification failed')


def verify_manifest(collection, manifest: dict, *, batch_size: int) -> None:
    """Check report/source chunk counts agree with the snapshot manifest."""
    if not isinstance(manifest, dict):
        raise SnapshotWriteError('invalid snapshot manifest')
    counts = {}
    offset = 0
    while True:
        rows = collection.get(limit=batch_size, offset=offset, include=['metadatas'])
        ids, metas = rows['ids'], rows['metadatas']
        if not ids:
            break
        if metas is None or len(ids) != len(metas):
            raise SnapshotWriteError('invalid snapshot metadata')
        for meta in metas:
            if not isinstance(meta, dict) or not isinstance(meta.get('report_id'), str) or meta.get('source') not in ('pdf', 'analysis'):
                raise SnapshotWriteError('invalid snapshot metadata')
            key = (meta['report_id'], meta['source'])
            counts[key] = counts.get(key, 0) + 1
        offset += len(ids)
    for rid, info in manifest.items():
        if not isinstance(rid, str):
            raise SnapshotWriteError('invalid manifest identity')
        if rid.startswith('__'):
            continue
        if not isinstance(info, dict):
            raise SnapshotWriteError('invalid snapshot manifest')
        for source in ('pdf', 'analysis'):
            count = info.get(source + '_chunks', 0)
            if type(count) is not int or count < 0 or count != counts.pop((rid, source), 0):
                raise SnapshotWriteError('snapshot manifest mismatch')
    if counts:
        raise SnapshotWriteError('snapshot manifest mismatch')


def build_candidate(active, candidate, replacement: PreparedReplacement, *, limits: SnapshotLimits,
                    storage_path: str, remove_ids: frozenset[str] | None = None) -> CandidateResult:
    """Build a separate empty candidate and verify all its records by reading them back.

    Caller must register ownership before candidate creation and serialize writers.
    Failure never mutates active or publishes any descriptor.
    """
    if not isinstance(replacement, PreparedReplacement) or not isinstance(limits, SnapshotLimits):
        raise SnapshotWriteError('invalid candidate input')
    if active is candidate or active.id == candidate.id:
        raise SnapshotWriteError('candidate must be separate from active')
    if candidate.count() != 0:
        raise SnapshotWriteError('candidate must be empty')
    dimension = replacement.embedding_dimension
    deadline = time.monotonic() + limits.copy_timeout_seconds
    expected = {}
    payload_bytes = 0

    def check_time():
        if time.monotonic() > deadline:
            raise SnapshotWriteError('snapshot copy deadline exceeded')

    def keep(meta):
        targets = remove_ids if remove_ids is not None else {replacement.report_id}
        return not (meta.get('report_id') in targets and
                    (replacement.source is None or meta.get('source') == replacement.source))

    def remember(row):
        nonlocal payload_bytes
        ident, _, _, _, digest, size = row
        if ident in expected:
            raise SnapshotWriteError('duplicate snapshot record id')
        expected[ident] = digest
        payload_bytes += size
        if payload_bytes > limits.max_payload_bytes:
            raise SnapshotWriteError('snapshot payload limit exceeded')

    # Preflight reads immutable active in pages; no active data is modified.
    for page in _pages(active, limits.batch_size):
        check_time()
        for ident, text, meta, vec in page:
            if not isinstance(meta, dict):
                raise SnapshotWriteError('invalid snapshot metadata')
            if keep(meta):
                remember(_row(ident, text, meta, vec, dimension))
        check_time()
    new_rows = []
    for record in replacement.records:
        row = _row(record.id, record.text, dict(record.metadata), record.embedding, dimension)
        remember(row)
        new_rows.append(row)
    if shutil.disk_usage(storage_path).free < limits.min_free_bytes + 3 * payload_bytes:
        raise SnapshotWriteError('insufficient snapshot space')

    def write(rows):
        if not rows:
            return
        check_time()
        if shutil.disk_usage(storage_path).free < limits.min_free_bytes:
            raise SnapshotWriteError('insufficient snapshot space')
        candidate.upsert(ids=[r[0] for r in rows], documents=[r[1] for r in rows],
                         metadatas=[r[2] for r in rows], embeddings=[r[3] for r in rows])
        check_time()

    copied = {}
    for page in _pages(active, limits.batch_size):
        batch = []
        for ident, text, meta, vec in page:
            if keep(meta):
                row = _row(ident, text, meta, vec, dimension)
                copied[ident] = row[4]
                batch.append(row)
        write(batch)
    new_ids = {row[0] for row in new_rows}
    expected_old = {key: value for key, value in expected.items() if key not in new_ids}
    if copied != expected_old:
        raise SnapshotWriteError('active snapshot changed during copy')
    for offset in range(0, len(new_rows), limits.batch_size):
        write(new_rows[offset:offset + limits.batch_size])

    actual = {}
    for page in _pages(candidate, limits.batch_size):
        check_time()
        for ident, text, meta, vec in page:
            row = _row(ident, text, meta, vec, dimension)
            if ident in actual:
                raise SnapshotWriteError('duplicate candidate record id')
            actual[ident] = row[4]
    if actual != expected or candidate.count() != len(expected):
        raise SnapshotWriteError('candidate verification failed')
    return CandidateResult(len(expected), _summary(actual), payload_bytes)
