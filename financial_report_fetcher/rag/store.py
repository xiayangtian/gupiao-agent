"""RagStore — ChromaDB 持久化封装。

职责：chunk upsert（幂等）、向量检索 + 元数据过滤、按报告删除、状态统计。
Embedding 通过构造注入的 embedder 计算（生产 LocalEmbedder，测试 FakeEmbedder）。
"""

import hashlib
import logging
import math
import numbers
import struct
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, Optional

import chromadb

from .chunking import Chunk
from .snapshot_models import SnapshotWriteError, canonical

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
    vectors = embedder.embed([item[1] for item in entries])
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


class RagStore:
    def __init__(self, path: str, embedder, collection_name: str = "annual_reports") -> None:
        self._client = chromadb.PersistentClient(path=path)
        self._collection = self._client.get_or_create_collection(collection_name)
        self._embedder = embedder

    def upsert(self, chunks: List[Chunk]) -> int:
        if not chunks:
            return 0
        self._collection.upsert(
            ids=[c.id for c in chunks],
            documents=[c.text for c in chunks],
            metadatas=[_clean_meta(c) for c in chunks],
            embeddings=self._embedder.embed([c.text for c in chunks]),
        )
        return len(chunks)

    def query(self, text: str, top_k: int = 8, where: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        if top_k <= 0:
            return []
        emb = self._embedder.embed([text])[0]
        res = self._collection.query(
            query_embeddings=[emb],
            n_results=top_k,
            where=where,
        )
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
        self._collection.delete(where={"report_id": report_id})

    def delete_reports(self, report_ids: List[str]) -> int:
        """删除多个报告的全部 chunk，返回实际删除的 chunk 数。"""
        unique_ids = list(dict.fromkeys(report_ids))
        if not unique_ids:
            return 0
        res = self._collection.get(
            where={"report_id": {"$in": unique_ids}},
            include=["metadatas"],
        )
        chunk_ids = res.get("ids", [])
        if chunk_ids:
            self._collection.delete(ids=chunk_ids)
        return len(chunk_ids)

    def delete_file(self, report_id: str, source: str) -> None:
        """删除单文件（report_id + source）的全部 chunk"""
        # chromadb 1.5.9 delete 的 where 顶层只允许一个操作符，多字段需用 $and
        self._collection.delete(where={"$and": [{"report_id": report_id}, {"source": source}]})

    def count_chunks(self, report_id: Optional[str] = None) -> int:
        if report_id is None:
            return self._collection.count()
        # chromadb 1.5.9 的 count() 不支持 where 参数，改用 get(where=...) 统计
        res = self._collection.get(where={"report_id": report_id}, include=["metadatas"])
        return len(res.get("ids", []))

    def count_source_chunks(self, report_id: str, source: str) -> int:
        """返回指定报告、指定来源的 chunk 数，不改变既有总量统计 API。"""
        res = self._collection.get(
            where={"$and": [{"report_id": report_id}, {"source": source}]},
            include=["metadatas"],
        )
        return len(res.get("ids", []))

    def list_report_ids(self) -> List[str]:
        res = self._collection.get(include=["metadatas"])
        seen: Dict[str, None] = {}
        for m in res.get("metadatas", []) or []:
            if m and m.get("report_id"):
                seen[m["report_id"]] = None
        return sorted(seen)
