"""RagStore — ChromaDB 持久化封装。

职责：chunk upsert（幂等）、向量检索 + 元数据过滤、按报告删除、状态统计。
Embedding 通过构造注入的 embedder 计算（生产 LocalEmbedder，测试 FakeEmbedder）。
"""

import contextlib
import datetime
import hashlib
import json
import logging
import os
import shutil
import uuid
from pathlib import Path
import math
import numbers
import struct
import tempfile
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, Optional

import chromadb

from .chunking import Chunk
from .snapshot import SnapshotCoordinator, _unique_object
from .snapshot_models import SnapshotDescriptor, SnapshotLimits, SnapshotUnavailableError, SnapshotWriteError, canonical

logger = logging.getLogger(__name__)


def _clean_meta(chunk: Chunk) -> Dict[str, Any]:
    """ChromaDB metadata 只接受标量；None 值剔除"""
    meta: Dict[str, Any] = {
        "report_id": chunk.report_id,
        "source": chunk.source,
        "section": chunk.section,
        "chunk_index": chunk.chunk_index,
        "year": int(chunk.report_id.split(":")[1][:4]),
    }
    if chunk.page is not None:
        meta["page"] = chunk.page
    meta.update({k: v for k, v in chunk.meta.items() if v is not None})
    return meta


@dataclass(frozen=True)
class PreparedRecord:
    id: str
    text: str
    metadata: Mapping[str, Any]
    embedding: tuple[float, ...]


@dataclass(frozen=True)
class PreparedReplacement:
    report_id: str
    source: str | None
    records: tuple[PreparedRecord, ...]
    embedding_model: str
    embedding_dimension: int
    input_digest: str


def prepare_snapshot_replacement(chunks: List[Chunk], *, report_id: str,
                                 source: str | None, embedder: Any,
                                 embedding_model: str,
                                 expected_dimension: int | None = None) -> PreparedReplacement:
    """Freeze validated new records in memory before any snapshot mutation."""
    if (not isinstance(report_id, str) or not report_id or source not in (None, 'pdf', 'analysis')
            or not isinstance(embedding_model, str) or not embedding_model.strip()
            or not isinstance(chunks, list) or not chunks
            or (expected_dimension is not None and (type(expected_dimension) is not int or expected_dimension <= 0))):
        raise SnapshotWriteError('invalid replacement input')
    entries = []
    ids = set()
    for chunk in chunks:
        if (not isinstance(chunk, Chunk) or chunk.report_id != report_id
                or chunk.source not in ('pdf', 'analysis')
                or (source is not None and chunk.source != source)
                or not isinstance(chunk.text, str) or not chunk.text.strip()
                or not isinstance(chunk.meta, dict)
                or set(chunk.meta) & {'report_id', 'source', 'section', 'chunk_index', 'year', 'page'}):
            raise SnapshotWriteError('invalid replacement chunk')
        try:
            metadata = _clean_meta(chunk)
            if any(not isinstance(value, (str, int, float, bool)) or
                   (isinstance(value, float) and not math.isfinite(value))
                   for value in metadata.values()):
                raise ValueError('invalid metadata')
            canonical(metadata)
            chunk_id = chunk.id
        except (ValueError, TypeError, IndexError, OverflowError) as exc:
            raise SnapshotWriteError('invalid replacement metadata') from exc
        if chunk_id in ids:
            raise SnapshotWriteError('duplicate replacement chunk')
        ids.add(chunk_id)
        entries.append((chunk_id, chunk.text, metadata))
    document_encoder = getattr(embedder, 'embed_documents', None)
    vectors = (document_encoder if callable(document_encoder) else embedder.embed)([item[1] for item in entries])
    if not isinstance(vectors, (list, tuple)) or len(vectors) != len(entries):
        raise SnapshotWriteError('invalid embedding count')
    records = []
    dimension = expected_dimension
    for (chunk_id, text, metadata), vector in zip(entries, vectors):
        if not isinstance(vector, (list, tuple)) or not vector:
            raise SnapshotWriteError('invalid embedding vector')
        if dimension is None:
            dimension = len(vector)
        if len(vector) != dimension:
            raise SnapshotWriteError('invalid embedding dimension')
        values = []
        for value in vector:
            if isinstance(value, bool) or not isinstance(value, numbers.Real) or not math.isfinite(value):
                raise SnapshotWriteError('invalid embedding value')
            try:
                encoded = struct.pack('!f', value)
                normalized = struct.unpack('!f', encoded)[0]
            except (OverflowError, struct.error) as exc:
                raise SnapshotWriteError('invalid embedding value') from exc
            if not math.isfinite(normalized):
                raise SnapshotWriteError('invalid embedding value')
            values.append(normalized)
        records.append(PreparedRecord(chunk_id, text, MappingProxyType(metadata), tuple(values)))
    digest = hashlib.sha256(canonical([
        {'id': r.id, 'text': r.text, 'metadata': dict(r.metadata), 'embedding': r.embedding}
        for r in sorted(records, key=lambda item: item.id)
    ])).hexdigest()
    return PreparedReplacement(report_id, source, tuple(records), embedding_model, dimension, digest)


def verify_prepared_replacement(prepared: PreparedReplacement) -> None:
    """Revalidate immutable data and digest at the mutation boundary."""
    if (not isinstance(prepared, PreparedReplacement) or not prepared.records or
            not isinstance(prepared.report_id, str) or not prepared.report_id or
            prepared.source not in (None, 'pdf', 'analysis') or
            not isinstance(prepared.embedding_model, str) or not prepared.embedding_model or
            type(prepared.embedding_dimension) is not int or prepared.embedding_dimension <= 0):
        raise SnapshotWriteError('invalid prepared replacement')
    rows = []
    seen = set()
    try:
        for record in prepared.records:
            meta = dict(record.metadata)
            if (not isinstance(record, PreparedRecord) or not isinstance(record.id, str) or
                    not record.id or record.id in seen or not isinstance(record.text, str) or
                    not record.text.strip() or meta.get('report_id') != prepared.report_id or
                    meta.get('source') not in ('pdf', 'analysis') or
                    (prepared.source is not None and meta.get('source') != prepared.source) or
                    len(record.embedding) != prepared.embedding_dimension or
                    any(isinstance(v, bool) or not isinstance(v, numbers.Real) or not math.isfinite(v)
                        for v in record.embedding)):
                raise ValueError('invalid prepared record')
            seen.add(record.id)
            rows.append({'id': record.id, 'text': record.text, 'metadata': meta, 'embedding': record.embedding})
        digest = hashlib.sha256(canonical(sorted(rows, key=lambda row: row['id']))).hexdigest()
    except (TypeError, ValueError, AttributeError) as exc:
        raise SnapshotWriteError('invalid prepared replacement') from exc
    if digest != prepared.input_digest:
        raise SnapshotWriteError('prepared replacement checksum mismatch')


class RagStore:
    def __init__(self, path: str, embedder, collection_name: str = "annual_reports", *,
                 limits: SnapshotLimits | None = None, embedding_model: str | None = None) -> None:
        self._path = Path(os.path.realpath(path))
        self._root = self._path / '.snapshots-v2'
        self._limits = limits or SnapshotLimits()
        self._embedder = embedder
        self._embedding_model = embedding_model
        self._coordinator = None
        self._client = None
        self._closed = False
        # Opening an uninitialised/legacy store must not create files or open Chroma.
        if self._root.is_symlink():
            raise SnapshotUnavailableError('invalid snapshot directory')
        if self._root.exists():
            self._open_snapshot()

    def _open_snapshot(self) -> None:
        if self._root.is_symlink() or (self._root / 'chroma').is_symlink():
            raise SnapshotUnavailableError('invalid snapshot directory')
        coordinator = SnapshotCoordinator(str(self._root), limits=self._limits)
        try:
            with coordinator.read() as active:
                if self._embedding_model is not None and active.embedding_model != self._embedding_model:
                    raise SnapshotUnavailableError('snapshot embedding model mismatch')
                chroma_path = self._root / 'chroma'
                if not chroma_path.is_dir():
                    raise SnapshotUnavailableError('snapshot collection unavailable')
                client = chromadb.PersistentClient(path=str(chroma_path))
                # Never create a missing published collection during recovery.
                collection = client.get_collection(active.collection)
                from .snapshot_builder import verify_collection, verify_manifest
                verify_collection(collection, dimension=active.embedding_dimension,
                                  count=active.record_count, digest=active.records_sha256,
                                  batch_size=self._limits.batch_size)
                verify_manifest(collection, active.manifest, batch_size=self._limits.batch_size)
            self._client = client
            self._coordinator = coordinator
        except Exception as exc:
            coordinator.close()
            if isinstance(exc, SnapshotUnavailableError):
                raise
            raise SnapshotUnavailableError('snapshot cannot be opened') from exc

    @contextlib.contextmanager
    def _read_collection(self):
        if self._closed or self._coordinator is None or self._client is None:
            raise SnapshotUnavailableError('snapshot not initialized')
        with self._coordinator.read() as descriptor:
            try:
                collection = self._client.get_collection(descriptor.collection)
            except Exception as exc:
                raise SnapshotUnavailableError('snapshot collection unavailable') from exc
            yield descriptor, collection

    @staticmethod
    def _tree_digest(root: Path, *, exclude_v2: bool = False) -> dict:
        """Hash a legacy tree without following links or opening Chroma."""
        entries = {}
        if not root.is_dir() or root.is_symlink():
            raise SnapshotUnavailableError('invalid legacy directory')
        for parent, directories, files in os.walk(root, followlinks=False):
            parent_path = Path(parent)
            directories.sort()
            files.sort()
            if exclude_v2 and parent_path == root and '.snapshots-v2' in directories:
                directories.remove('.snapshots-v2')
            for name in directories:
                path = parent_path / name
                if path.is_symlink():
                    raise SnapshotUnavailableError('legacy symlink is unsupported')
            for name in files:
                path = parent_path / name
                if path.is_symlink() or not path.is_file():
                    raise SnapshotUnavailableError('legacy file is unsafe')
                digest = hashlib.sha256()
                with path.open('rb') as f:
                    for block in iter(lambda: f.read(1024 * 1024), b''):
                        digest.update(block)
                entries[path.relative_to(root).as_posix()] = (path.stat().st_size, digest.hexdigest())
        return entries

    def _copy_legacy(self, destination: Path) -> dict:
        """Copy verified quiescent source; only the isolated copy may be opened."""
        before = self._tree_digest(self._path)
        total = sum(size for size, _ in before.values())
        if shutil.disk_usage(self._path.parent).free < self._limits.min_free_bytes + 3 * total:
            raise SnapshotWriteError('insufficient space for legacy copy')
        shutil.copytree(self._path, destination, symlinks=False)
        if self._tree_digest(destination) != before or self._tree_digest(self._path) != before:
            raise SnapshotWriteError('legacy data changed during copy')
        return before

    def initialize_snapshot(self, *, confirm_offline: bool, embedding_model: str) -> None:
        if self._closed or not confirm_offline or not isinstance(embedding_model, str) or not embedding_model.strip():
            raise SnapshotUnavailableError('offline snapshot initialization required')
        if self._embedding_model is not None and self._embedding_model != embedding_model:
            raise SnapshotUnavailableError('snapshot embedding model mismatch')
        if self._root.exists() or self._root.is_symlink():
            raise SnapshotUnavailableError('snapshot already exists')
        has_legacy = (self._path / 'chroma.sqlite3').exists() or (self._path / 'manifest.json').exists()
        if embedding_model.startswith('sentence_transformers|') and self._path.exists() and any(self._path.iterdir()):
            raise SnapshotUnavailableError('new embedding snapshot requires an empty directory')
        if has_legacy:
            return self._initialize_legacy_copy(embedding_model)
        self._root.mkdir(parents=True, exist_ok=False)
        coordinator = SnapshotCoordinator(str(self._root), limits=self._limits)
        try:
            client = chromadb.PersistentClient(path=str(self._root / 'chroma'))
            generation = uuid.uuid4().hex
            collection = 'gpv2_' + generation
            self._write_owned(generation, 'allocated', None)
            client.create_collection(collection)
            descriptor = SnapshotDescriptor(
                generation=generation, parent_generation=None, collection=collection,
                created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                manifest={}, embedding_model=embedding_model, embedding_dimension=None,
                record_count=0, records_sha256=hashlib.sha256(canonical([])).hexdigest(),
            )
            self._write_owned(generation, 'validated', descriptor)
            coordinator.publish(descriptor)
            self._coordinator, self._client = coordinator, client
        except Exception:
            coordinator.close()
            raise

    def _initialize_legacy_copy(self, embedding_model: str) -> None:
        from .snapshot_builder import build_candidate, verify_manifest
        if not (self._path / 'chroma.sqlite3').is_file() or not (self._path / 'manifest.json').is_file():
            raise SnapshotUnavailableError('legacy metadata incomplete')
        with tempfile.TemporaryDirectory(prefix='rag-legacy-copy-', dir=self._path.parent) as tmp:
            isolated = Path(tmp) / 'legacy'
            before = self._copy_legacy(isolated)
            try:
                with (isolated / 'manifest.json').open(encoding='utf-8') as file:
                    manifest = json.load(file, object_pairs_hook=_unique_object,
                                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
                if not isinstance(manifest, dict) or manifest.get('__identity_version__', 1) not in (1, 2):
                    raise ValueError('invalid legacy manifest')
                client_legacy = chromadb.PersistentClient(path=str(isolated))
                legacy = client_legacy.get_collection('annual_reports')
                first = legacy.get(limit=1, include=['embeddings'])
                vectors = first['embeddings']
                dimension = len(vectors[0]) if len(first['ids']) else None
                if legacy.count() and (not dimension or dimension <= 0):
                    raise ValueError('legacy embedding dimension unavailable')
                remove_ids = set()
                if manifest.get('__identity_version__', 1) == 1:
                    offset = 0
                    while True:
                        rows = legacy.get(limit=self._limits.batch_size, offset=offset, include=['metadatas'])
                        if not rows['ids']:
                            break
                        for meta in rows['metadatas']:
                            if not isinstance(meta, dict) or not isinstance(meta.get('report_id'), str):
                                raise ValueError('invalid legacy metadata')
                            if meta['report_id'].endswith(':quarterly'):
                                remove_ids.add(meta['report_id'])
                        offset += len(rows['ids'])
                    for rid in list(manifest):
                        if rid.endswith(':quarterly'):
                            manifest.pop(rid)
                    manifest['__migration_warnings__'] = ['旧季度索引未导入，请重新下载并摄取季度报告']
                manifest['__identity_version__'] = 2
            except Exception as exc:
                raise SnapshotUnavailableError('legacy snapshot cannot be safely imported') from exc
            self._root.mkdir(parents=True, exist_ok=False)
            coordinator = SnapshotCoordinator(str(self._root), limits=self._limits)
            try:
                client = chromadb.PersistentClient(path=str(self._root / 'chroma'))
                generation = uuid.uuid4().hex
                collection = 'gpv2_' + generation
                self._write_owned(generation, 'allocated', None)
                candidate = client.create_collection(collection)
                removal = PreparedReplacement('', None, (), embedding_model, dimension or 0, '')
                result = build_candidate(legacy, candidate, removal, limits=self._limits,
                                         storage_path=str(self._root), remove_ids=frozenset(remove_ids))
                verify_manifest(candidate, manifest, batch_size=self._limits.batch_size)
                if self._tree_digest(self._path, exclude_v2=True) != before:
                    raise SnapshotWriteError('legacy data changed during import')
                descriptor = SnapshotDescriptor(
                    generation=generation, parent_generation=None, collection=collection,
                    created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    manifest=manifest, embedding_model=embedding_model,
                    embedding_dimension=dimension, record_count=result.count, records_sha256=result.records_sha256,
                )
                self._write_owned(generation, 'validated', descriptor)
                coordinator.publish(descriptor)
                self._coordinator, self._client = coordinator, client
            except Exception:
                coordinator.close()
                raise

    def close(self) -> None:
        if self._closed:
            return
        if self._coordinator is not None:
            self._coordinator.close()
        self._closed = True

    @property
    def snapshot_mode(self) -> str:
        """Public lifecycle state: published snapshot, un-migrated legacy data, or empty."""
        if self._coordinator is not None:
            return 'active'
        if (self._path / 'chroma.sqlite3').exists() or (self._path / 'manifest.json').exists():
            return 'legacy_readonly'
        return 'uninitialized'

    def snapshot_info(self) -> dict:
        with self._read_collection() as (descriptor, _):
            return {'snapshot_mode': 'active', 'generation': descriptor.generation,
                    'ready': True, 'writable': True}

    def read_manifest(self) -> dict:
        with self._read_collection() as (descriptor, _):
            return descriptor.manifest

    def read_manifest_and_count(self) -> tuple[dict, int]:
        with self._read_collection() as (descriptor, collection):
            return descriptor.manifest, collection.count()

    @contextlib.contextmanager
    def write_transaction(self):
        if self._coordinator is None:
            raise SnapshotUnavailableError('snapshot not initialized')
        with self._coordinator.write():
            yield

    def _write_owned(self, generation: str, state: str, descriptor: SnapshotDescriptor | None) -> None:
        owned = self._root / 'owned'
        if owned.is_symlink():
            raise SnapshotWriteError('invalid snapshot ownership directory')
        owned.mkdir(exist_ok=True)
        path = owned / (generation + '.json')
        if path.is_symlink():
            raise SnapshotWriteError('invalid snapshot ownership record')
        content = {'generation': generation, 'collection': 'gpv2_' + generation,
                   'state': state, 'descriptor': descriptor.payload() if descriptor else None}
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=owned, prefix='.owned-', delete=False) as f:
                tmp = f.name
                f.write(canonical(content))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            tmp = None
            if os.name == 'posix':
                fd = os.open(owned, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except FileNotFoundError:
                    pass

    def collect_garbage(self) -> None:
        """Delete only verifiably owned, inactive and unleased generations."""
        if self._coordinator is None or self._client is None:
            raise SnapshotUnavailableError('snapshot not initialized')
        with self._coordinator.write(), self._coordinator._owner.mutex:
            active = self._coordinator._load()
            owned = self._root / 'owned'
            if owned.is_symlink() or not owned.is_dir():
                raise SnapshotWriteError('invalid ownership directory')
            records = {}
            for path in owned.iterdir():
                if path.name.startswith('.owned-'):
                    continue
                if path.is_symlink() or not path.is_file() or not path.name.endswith('.json'):
                    raise SnapshotWriteError('invalid ownership record')
                generation = path.name[:-5]
                try:
                    with path.open(encoding='utf-8') as f:
                        item = json.load(f, object_pairs_hook=_unique_object,
                                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
                    if (not isinstance(item, dict) or set(item) != {'generation', 'collection', 'state', 'descriptor'}
                            or item['generation'] != generation or len(generation) != 32
                            or any(c not in '0123456789abcdef' for c in generation)
                            or item['collection'] != 'gpv2_' + generation
                            or item['state'] not in {'allocated', 'validated'}):
                        raise ValueError('invalid ownership')
                    if item['state'] == 'validated':
                        desc = SnapshotDescriptor.parse(item['descriptor'])
                        if desc.generation != generation:
                            raise ValueError('ownership mismatch')
                    elif item['descriptor'] is not None:
                        raise ValueError('invalid allocation')
                except (OSError, ValueError, TypeError, SnapshotUnavailableError) as exc:
                    raise SnapshotWriteError('invalid ownership record') from exc
                records[generation] = (path, item)
            required = [active.generation] + ([active.parent_generation] if active.parent_generation else [])
            if any(g not in records or records[g][1]['state'] != 'validated' for g in required):
                raise SnapshotWriteError('snapshot ownership cannot be confirmed')
            if records[active.generation][1]['descriptor'] != active.payload():
                raise SnapshotWriteError('active ownership mismatch')
            protected = set(required) | set(self._coordinator._owner.leases)
            present = {collection.name for collection in self._client.list_collections()}
            for generation, (path, record) in records.items():
                if generation in protected:
                    continue
                if record['collection'] in present:
                    self._client.delete_collection(record['collection'])
                path.unlink()
            if os.name == 'posix':
                fd = os.open(owned, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)

    def prepare_replacement(self, chunks: list[Chunk], *, report_id: str,
                            source: str | None) -> PreparedReplacement:
        with self._read_collection() as (descriptor, _):
            return prepare_snapshot_replacement(chunks, report_id=report_id, source=source,
                                                embedder=self._embedder,
                                                embedding_model=descriptor.embedding_model,
                                                expected_dimension=descriptor.embedding_dimension)

    def replace(self, prepared: PreparedReplacement, *, manifest: dict) -> None:
        from .snapshot_builder import build_candidate, verify_manifest
        if not isinstance(manifest, dict):
            raise SnapshotWriteError('invalid replacement')
        verify_prepared_replacement(prepared)
        if self._coordinator is None:
            raise SnapshotUnavailableError('snapshot not initialized')
        with self._coordinator.write():
            self.collect_garbage()
            with self._read_collection() as (current, old):
                if prepared.embedding_model != current.embedding_model or (current.embedding_dimension is not None and prepared.embedding_dimension != current.embedding_dimension):
                    raise SnapshotWriteError('embedding configuration mismatch')
                generation = uuid.uuid4().hex
                collection_name = 'gpv2_' + generation
                self._write_owned(generation, 'allocated', None)
                candidate = self._client.create_collection(collection_name)
                result = build_candidate(old, candidate, prepared, limits=self._limits, storage_path=str(self._root))
                verify_manifest(candidate, manifest, batch_size=self._limits.batch_size)
                descriptor = SnapshotDescriptor(
                    generation=generation, parent_generation=current.generation, collection=collection_name,
                    created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    manifest=manifest, embedding_model=current.embedding_model,
                    embedding_dimension=prepared.embedding_dimension, record_count=result.count,
                    records_sha256=result.records_sha256,
                )
                self._write_owned(generation, 'validated', descriptor)
                self._coordinator.publish(descriptor)
            try:
                self.collect_garbage()
            except Exception:
                # The new version is already committed; maintenance failure is not rollback.
                logger.warning('snapshot published; garbage collection deferred')

    def remove(self, report_ids: list[str], *, source: str | None, manifest: dict) -> None:
        from .snapshot_builder import build_candidate, verify_manifest
        if (not isinstance(report_ids, list) or not report_ids or
                any(not isinstance(item, str) or not item for item in report_ids) or
                source not in (None, 'pdf', 'analysis') or not isinstance(manifest, dict)):
            raise SnapshotWriteError('invalid removal request')
        if self._coordinator is None:
            raise SnapshotUnavailableError('snapshot not initialized')
        with self._coordinator.write():
            self.collect_garbage()
            with self._read_collection() as (current, old):
                generation = uuid.uuid4().hex
                collection_name = 'gpv2_' + generation
                self._write_owned(generation, 'allocated', None)
                candidate = self._client.create_collection(collection_name)
                removal = PreparedReplacement(report_ids[0], source, (), current.embedding_model,
                                              current.embedding_dimension or 0, '')
                result = build_candidate(old, candidate, removal, limits=self._limits,
                                         storage_path=str(self._root), remove_ids=frozenset(report_ids))
                verify_manifest(candidate, manifest, batch_size=self._limits.batch_size)
                descriptor = SnapshotDescriptor(
                    generation=generation, parent_generation=current.generation, collection=collection_name,
                    created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(), manifest=manifest,
                    embedding_model=current.embedding_model,
                    embedding_dimension=current.embedding_dimension,
                    record_count=result.count, records_sha256=result.records_sha256,
                )
                self._write_owned(generation, 'validated', descriptor)
                self._coordinator.publish(descriptor)
            try:
                self.collect_garbage()
            except Exception:
                logger.warning('snapshot published; garbage collection deferred')

    def upsert(self, chunks: List[Chunk]) -> int:
        raise SnapshotWriteError('direct snapshot mutation is forbidden')

    def query(self, text: str, top_k: int = 8, where: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        if top_k <= 0:
            return []
        query_encoder = getattr(self._embedder, 'embed_query', None)
        emb = query_encoder(text) if callable(query_encoder) else self._embedder.embed([text])[0]
        with self._read_collection() as (_, collection):
            res = collection.query(query_embeddings=[emb], n_results=top_k, where=where)
        out: List[Dict[str, Any]] = []
        ids = res.get("ids", [[]])[0]
        docs = res.get("documents", [[]])[0]
        metas = res.get("metadatas", [[]])[0]
        dists = res.get("distances", [[]])[0]
        for i, doc_id in enumerate(ids):
            m = dict(metas[i] or {})
            out.append({
                "id": doc_id,
                "text": docs[i],
                "distance": dists[i],
                **m,
            })
        return out

    def delete_report(self, report_id: str) -> None:
        raise SnapshotWriteError('direct snapshot mutation is forbidden')

    def delete_reports(self, report_ids: List[str]) -> int:
        """删除多个报告的全部 chunk，返回实际删除的 chunk 数。"""
        raise SnapshotWriteError('direct snapshot mutation is forbidden')

    def delete_file(self, report_id: str, source: str) -> None:
        """删除单文件（report_id + source）的全部 chunk"""
        raise SnapshotWriteError('direct snapshot mutation is forbidden')

    def count_chunks(self, report_id: Optional[str] = None) -> int:
        with self._read_collection() as (_, collection):
            if report_id is None:
                return collection.count()
            res = collection.get(where={"report_id": report_id}, include=["metadatas"])
            return len(res.get("ids", []))

    def count_source_chunks(self, report_id: str, source: str) -> int:
        """返回指定报告、指定来源的 chunk 数，不改变既有总量统计 API。"""
        with self._read_collection() as (_, collection):
            res = collection.get(
                where={"$and": [{"report_id": report_id}, {"source": source}]},
                include=["metadatas"],
            )
            return len(res.get("ids", []))

    def list_report_ids(self) -> List[str]:
        with self._read_collection() as (_, collection):
            res = collection.get(include=["metadatas"])
            seen: Dict[str, None] = {}
            for m in res.get("metadatas", []) or []:
                if m and m.get("report_id"):
                    seen[m["report_id"]] = None
            return sorted(seen)
