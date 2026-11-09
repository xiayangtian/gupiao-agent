"""Strict, serializable contracts for immutable RAG snapshot publication."""
from dataclasses import dataclass, asdict
import hashlib
import json
import re
from typing import Any


class SnapshotUnavailableError(RuntimeError):
    """The snapshot cannot safely be opened."""


class SnapshotBusyError(SnapshotUnavailableError):
    """Another process owns the snapshot directory."""


class SnapshotWriteError(SnapshotUnavailableError):
    """Snapshot publication could not be completed safely."""


@dataclass(frozen=True)
class SnapshotLimits:
    batch_size: int = 256
    max_payload_bytes: int = 2147483648
    min_free_bytes: int = 1073741824
    copy_timeout_seconds: int = 120

    def __post_init__(self):
        for name, value in asdict(self).items():
            if type(value) is not int or value <= 0:
                raise ValueError(f'{name} must be a positive integer')
        if self.batch_size > 1000:
            raise ValueError('batch_size exceeds 1000')


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


@dataclass(frozen=True)
class SnapshotDescriptor:
    generation: str
    parent_generation: str | None
    collection: str
    created_at: str
    manifest: dict
    embedding_model: str
    embedding_dimension: int | None
    record_count: int
    records_sha256: str
    schema_version: int = 1

    def payload(self) -> dict:
        value = asdict(self)
        value['descriptor_sha256'] = hashlib.sha256(canonical(value)).hexdigest()
        return value

    @classmethod
    def parse(cls, raw: Any) -> 'SnapshotDescriptor':
        fields = set(cls.__dataclass_fields__)
        if not isinstance(raw, dict) or set(raw) != fields | {'descriptor_sha256'}:
            raise SnapshotUnavailableError('invalid snapshot descriptor')
        value = dict(raw)
        digest = value.pop('descriptor_sha256')
        try:
            computed = hashlib.sha256(canonical(value)).hexdigest()
        except (TypeError, ValueError) as exc:
            raise SnapshotUnavailableError('invalid snapshot descriptor') from exc
        if not isinstance(digest, str) or digest != computed:
            raise SnapshotUnavailableError('invalid snapshot descriptor checksum')
        gen = value['generation']
        parent = value['parent_generation']
        count = value['record_count']
        dimension = value['embedding_dimension']
        valid_uuid = lambda s: isinstance(s, str) and re.fullmatch(r'[0-9a-f]{32}', s) is not None
        if (type(value['schema_version']) is not int or value['schema_version'] != 1
                or not valid_uuid(gen) or (parent is not None and not valid_uuid(parent))
                or value['collection'] != 'gpv2_' + gen
                or not isinstance(value['created_at'], str) or not value['created_at']
                or not isinstance(value['embedding_model'], str) or not value['embedding_model']
                or not isinstance(value['manifest'], dict)
                or type(count) is not int or count < 0
                or (dimension is not None and (type(dimension) is not int or dimension <= 0))
                or (count > 0 and dimension is None)
                or not isinstance(value['records_sha256'], str)
                or re.fullmatch(r'[0-9a-f]{64}', value['records_sha256']) is None):
            raise SnapshotUnavailableError('invalid snapshot descriptor fields')
        return cls(**value)
