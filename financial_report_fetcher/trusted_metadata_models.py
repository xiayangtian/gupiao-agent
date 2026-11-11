from dataclasses import dataclass
from datetime import date
import re


class MetadataError(Exception):
    pass


class ValidationError(MetadataError):
    pass


class SchemaError(MetadataError):
    pass


class StorageError(MetadataError):
    pass


class UnknownAsset(MetadataError):
    pass


class StaleRevision(MetadataError):
    pass


class HashMismatch(MetadataError):
    pass


class HashConflict(MetadataError):
    pass


class OperationIdReuse(MetadataError):
    pass


class LocatorMismatch(MetadataError):
    pass


class UnsafeRoot(MetadataError):
    pass


class UnsafeFile(MetadataError):
    pass


class FileChanged(MetadataError):
    pass


class FileTooLarge(MetadataError):
    pass


def _match(value, pattern):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValidationError('invalid metadata')


def _date(value):
    _match(value, r'\d{4}-\d{2}-\d{2}')
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
        return parsed
    except ValueError as exc:
        raise ValidationError('invalid date') from exc


def _integer(value, minimum=1):
    if type(value) is not int or value < minimum:
        raise ValidationError('invalid integer')


def _utf8(value):
    try:
        value.encode('utf-8', errors='strict')
    except UnicodeEncodeError as exc:
        raise ValidationError('invalid text') from exc


def _reason(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 1000 or '\x00' in value:
        raise ValidationError('invalid reason')
    _utf8(value)


def _basename(value):
    if (not isinstance(value, str) or value in ('', '.', '..') or
            '/' in value or '\\' in value or '\x00' in value or
            not value.lower().endswith('.pdf')):
        raise ValidationError('invalid basename')
    _utf8(value)


@dataclass(frozen=True)
class Claim:
    company_ref: str
    report_type: str
    period_start: str
    period_end: str
    period_kind: str
    disclosure_date: str | None = None

    def __post_init__(self):
        if any(type(value) is not str for value in (self.company_ref, self.report_type,
                self.period_start, self.period_end, self.period_kind)) or (
                self.disclosure_date is not None and type(self.disclosure_date) is not str):
            raise ValidationError('invalid claim field')
        _match(self.company_ref, r'cn-stock:[0-9]{6}')
        if (self.report_type, self.period_kind) not in (('annual', 'annual'), ('semi_annual', 'semi_annual'), ('quarterly', 'single_quarter'), ('quarterly', 'year_to_date'), ('custom', 'custom')):
            raise ValidationError('invalid report type or period kind')
        if _date(self.period_start) > _date(self.period_end):
            raise ValidationError('invalid period')
        if self.disclosure_date is not None:
            _date(self.disclosure_date)


@dataclass(frozen=True)
class Asset:
    asset_id: str
    pdf_hash: str

    def __post_init__(self):
        _match(self.asset_id, r'[0-9a-f]{32}')
        _match(self.pdf_hash, r'sha256:[0-9a-f]{64}')


@dataclass(frozen=True)
class Declaration:
    asset_id: str
    revision: int
    status: str
    pdf_hash: str
    claim: Claim
    actor: str
    source: str
    reason: str
    confirmed_at: str
    supersedes_revision: int | None

    def __post_init__(self):
        Asset(self.asset_id, self.pdf_hash)
        _integer(self.revision)
        if self.status not in ('confirmed', 'revoked') or not isinstance(self.claim, Claim):
            raise ValidationError('invalid declaration')
        _match(self.actor, r'local-uid:[0-9]+')
        if self.source != 'user_declaration':
            raise ValidationError('invalid source')
        _reason(self.reason)
        if not isinstance(self.confirmed_at, str) or not self.confirmed_at:
            raise ValidationError('invalid confirmation time')
        _utf8(self.confirmed_at)
        if self.revision > 1:
            _integer(self.supersedes_revision)
        if self.supersedes_revision != (None if self.revision == 1 else self.revision - 1):
            raise ValidationError('invalid predecessor')


@dataclass(frozen=True)
class Locator:
    basename: str
    version: int
    asset_id: str
    pdf_hash: str
    available: bool

    def __post_init__(self):
        _basename(self.basename)
        _integer(self.version)
        Asset(self.asset_id, self.pdf_hash)
        if type(self.available) is not bool:
            raise ValidationError('invalid availability')


@dataclass(frozen=True)
class OperationResult:
    operation_id: str
    action: str
    asset: Asset
    declaration: Declaration | None
    locator: Locator | None

    def __post_init__(self):
        _match(self.operation_id, r'[A-Za-z0-9_-]{1,128}')
        if self.action not in ('create_asset', 'confirm', 'revoke', 'rebind_locator', 'mark_unavailable'):
            raise ValidationError('invalid action')
        if not isinstance(self.asset, Asset) or (self.declaration is not None and not isinstance(self.declaration, Declaration)) or (self.locator is not None and not isinstance(self.locator, Locator)):
            raise ValidationError('invalid result')


@dataclass(frozen=True)
class StoredOperation:
    request_json: str
    action: str
    result: OperationResult | None
    error: MetadataError | None


@dataclass(frozen=True)
class AuditEvent:
    event_id: int
    operation_id: str
    action: str
    outcome: str
    error_code: str | None
    asset_id: str | None
    pdf_hash: str | None
    before_revision: int | None
    after_revision: int | None
    actor: str
    reason: str
    occurred_at: str

    def __post_init__(self):
        _integer(self.event_id)
        _match(self.operation_id, r'[A-Za-z0-9_-]{1,128}')
        if self.action not in ('create_asset', 'confirm', 'revoke', 'rebind_locator', 'mark_unavailable'):
            raise ValidationError('invalid action')
        if self.outcome not in ('success', 'rejected', 'operation_id_reuse'):
            raise ValidationError('invalid outcome')
        if self.error_code is not None and not isinstance(self.error_code, str):
            raise ValidationError('invalid error')
        if self.error_code is not None:
            _utf8(self.error_code)
        if self.asset_id is not None:
            _match(self.asset_id, r'[0-9a-f]{32}')
        if self.pdf_hash is not None:
            _match(self.pdf_hash, r'sha256:[0-9a-f]{64}')
        for revision in (self.before_revision, self.after_revision):
            if revision is not None:
                _integer(revision)
        _match(self.actor, r'local-uid:[0-9]+')
        _reason(self.reason)
        if not isinstance(self.occurred_at, str) or not self.occurred_at:
            raise ValidationError('invalid event time')
        _utf8(self.occurred_at)
