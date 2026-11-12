"""Strict in-memory contracts for trusted index publication records."""
from dataclasses import asdict, dataclass
import json
import re
import unicodedata

from .trusted_metadata_models import ValidationError, _basename, _match, _reason


class IndexValidationError(Exception): pass
class IndexSchemaError(Exception): pass
class IndexStorageError(Exception): pass
class NotConfirmed(IndexValidationError): pass
class RevisionMismatch(IndexValidationError): pass
class HashMismatch(IndexValidationError): pass
class LocatorMismatch(IndexValidationError): pass
class ParentMismatch(IndexValidationError): pass
class GenerationExists(IndexValidationError): pass
class OperationIdReuse(IndexValidationError): pass


def _text(value):
    if (type(value) is not str or ':' not in value or not all(part.strip() for part in value.split(':', 1)) or
            len(value) > 4096 or any(unicodedata.category(c) == 'Cc' for c in value)):
        raise IndexValidationError('invalid identity')
    try:
        value.encode('utf-8', errors='strict')
    except UnicodeEncodeError as exc:
        raise IndexValidationError('invalid identity') from exc


def _int(value, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise IndexValidationError('invalid integer')


@dataclass(frozen=True)
class PublishRequest:
    asset_id: str
    basename: str
    pdf_hash: str
    metadata_revision: int
    locator_version: int
    generation: str
    expected_parent_generation: str | None
    descriptor_digest: str
    source_blob_digest: str
    parser_identity: str
    chunker_identity: str
    embedding_identity: str
    embedding_dimension: int
    chunk_count: int
    actor: str
    reason: str

    def __post_init__(self):
        text_fields=(self.asset_id,self.basename,self.pdf_hash,self.generation,self.descriptor_digest,
                     self.source_blob_digest,self.parser_identity,self.chunker_identity,
                     self.embedding_identity,self.actor,self.reason)
        if any(type(value) is not str for value in text_fields) or (
                self.expected_parent_generation is not None and type(self.expected_parent_generation) is not str):
            raise IndexValidationError('invalid request')
        try:
            _match(self.asset_id, r'[0-9a-f]{32}')
            _match(self.generation, r'[0-9a-f]{32}')
            if self.expected_parent_generation is not None:
                _match(self.expected_parent_generation, r'[0-9a-f]{32}')
            for value in (self.pdf_hash, self.descriptor_digest, self.source_blob_digest):
                _match(value, r'sha256:[0-9a-f]{64}')
            _match(self.actor, r'local-uid:[0-9]+')
            _reason(self.reason)
            _basename(self.basename)
        except ValidationError as exc:
            raise IndexValidationError('invalid request') from exc
        if any(unicodedata.category(c) == 'Cc' for c in self.basename):
            raise IndexValidationError('invalid basename')
        if self.source_blob_digest != self.pdf_hash or self.generation == self.expected_parent_generation:
            raise IndexValidationError('inconsistent identity')
        for value in (self.parser_identity, self.chunker_identity, self.embedding_identity):
            _text(value)
        for value in (self.metadata_revision, self.locator_version, self.chunk_count):
            _int(value, 2**31-1)
        _int(self.embedding_dimension, 65536)


@dataclass(frozen=True)
class Publication:
    sequence: int
    operation_id: str
    request: PublishRequest
    occurred_at: str


@dataclass(frozen=True)
class PublishOperation:
    request: PublishRequest
    publication: Publication | None
    error_code: str | None


def encode_request(request: PublishRequest) -> str:
    if type(request) is not PublishRequest:
        raise IndexValidationError('invalid request')
    return json.dumps({'schema_version':1, 'request':asdict(request)}, ensure_ascii=True,
                      sort_keys=True, separators=(',', ':'), allow_nan=False)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise IndexValidationError('duplicate key')
        result[key] = value
    return result


def decode_request(text: str) -> PublishRequest:
    if type(text) is not str:
        raise IndexValidationError('invalid request')
    try:
        value = json.loads(text, object_pairs_hook=_unique_object)
        if type(value) is not dict or set(value) != {'schema_version','request'} or type(value['schema_version']) is not int or value['schema_version'] != 1 or type(value['request']) is not dict:
            raise IndexValidationError('invalid request')
        result = PublishRequest(**value['request'])
        if encode_request(result) != text:
            raise IndexValidationError('noncanonical request')
        return result
    except (TypeError, ValueError, RecursionError) as exc:
        raise IndexValidationError('invalid request') from exc
