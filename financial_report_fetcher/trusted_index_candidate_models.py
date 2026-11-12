"""Pure contracts for unpublished, bounded PDF page candidates."""
from dataclasses import dataclass, fields, asdict
from pathlib import Path
import json
import re
from .trusted_metadata_models import ValidationError, _basename


class CandidateValidationError(Exception): pass
class CandidateUnsafePath(Exception): pass
class CandidateSourceChanged(Exception): pass
class CandidateResourceLimit(Exception): pass
class CandidateWorkerError(Exception): pass
class CandidateUnavailable(Exception): pass


def canonical_bytes(value: dict) -> bytes:
    if type(value) is not dict: raise CandidateValidationError('invalid_object')
    try:
        return json.dumps(value,sort_keys=True,ensure_ascii=True,separators=(',', ':'),allow_nan=False).encode('ascii')
    except (TypeError,ValueError,UnicodeError) as exc:
        raise CandidateValidationError('invalid_object') from exc


@dataclass(frozen=True)
class BuildBinding:
    asset_id: str
    pdf_hash: str
    metadata_revision: int
    basename: str
    locator_version: int
    generation: str

    def __post_init__(self):
        if (type(self.asset_id) is not str or not re.fullmatch(r'[0-9a-f]{32}',self.asset_id) or
            type(self.generation) is not str or not re.fullmatch(r'[0-9a-f]{32}',self.generation) or
            type(self.pdf_hash) is not str or not re.fullmatch(r'sha256:[0-9a-f]{64}',self.pdf_hash) or
            type(self.metadata_revision) is not int or not 1<=self.metadata_revision<=2**31-1 or
            type(self.locator_version) is not int or not 1<=self.locator_version<=2**31-1 or
            type(self.basename) is not str):
            raise CandidateValidationError('invalid_binding')
        try: _basename(self.basename)
        except ValidationError as exc: raise CandidateValidationError('invalid_binding') from exc
        if any(ord(c)<32 or ord(c)==127 for c in self.basename):
            raise CandidateValidationError('invalid_binding')


@dataclass(frozen=True)
class BuildLimits:
    max_pdf_bytes: int = 104857600
    max_pages: int = 2000
    max_page_chars: int = 200000
    max_total_chars: int = 10000000
    max_chunks: int = 20000
    max_candidate_bytes: int = 536870912
    min_free_bytes: int = 1073741824
    chunk_chars: int = 800
    overlap_chars: int = 100
    batch_size: int = 4
    parse_seconds: int = 60
    embed_seconds: int = 300
    total_seconds: int = 420

    def __post_init__(self):
        caps={'max_pdf_bytes':104857600,'max_pages':2000,'max_page_chars':200000,
              'max_total_chars':10000000,'max_chunks':20000,'max_candidate_bytes':536870912,
              'chunk_chars':800,'overlap_chars':100,'batch_size':4,'parse_seconds':60,
              'embed_seconds':300,'total_seconds':420}
        for name,cap in caps.items():
            value=getattr(self,name)
            minimum=0 if name=='overlap_chars' else 1
            if type(value) is not int or value<minimum:
                raise CandidateValidationError('invalid_limits')
            if value>cap: raise CandidateValidationError('invalid_limits')
        if (type(self.min_free_bytes) is not int or self.min_free_bytes<1073741824 or
            self.overlap_chars>=self.chunk_chars or self.total_seconds<=max(self.parse_seconds,self.embed_seconds)):
            raise CandidateValidationError('invalid_limits')


@dataclass(frozen=True)
class PageText:
    physical_page: int
    text: str
    text_digest: str
    status: str

    def __post_init__(self):
        if (type(self.physical_page) is not int or self.physical_page<1 or type(self.text) is not str or
            type(self.text_digest) is not str or not re.fullmatch(r'sha256:[0-9a-f]{64}',self.text_digest) or
            self.status not in ('native','blank','low_quality')):
            raise CandidateValidationError('invalid_page')


@dataclass(frozen=True)
class PageChunk:
    chunk_id: str
    physical_page: int
    start: int
    end: int
    text: str
    text_digest: str
    page_text_digest: str

    def __post_init__(self):
        digests=(self.chunk_id,self.text_digest,self.page_text_digest)
        if (any(type(value) is not str or not re.fullmatch(r'sha256:[0-9a-f]{64}',value) for value in digests) or
            type(self.physical_page) is not int or self.physical_page<1 or
            type(self.start) is not int or type(self.end) is not int or self.start<0 or self.end<=self.start or
            type(self.text) is not str or len(self.text)!=self.end-self.start):
            raise CandidateValidationError('invalid_chunk')


@dataclass(frozen=True)
class CandidateResult:
    binding: BuildBinding
    workspace: Path
    manifest_digest: str
    page_count: int
    chunk_count: int
