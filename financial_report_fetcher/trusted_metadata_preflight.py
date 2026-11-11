"""Narrow read-only metadata preflight and operation replay classification."""
from dataclasses import dataclass
from pathlib import Path
import sqlite3

from .trusted_metadata import MetadataStore
from .trusted_metadata_models import Asset, Declaration, Locator, StoredOperation, StorageError, _basename, _match


@dataclass(frozen=True)
class Preflight:
    locator: Locator | None
    asset: Asset | None
    declaration: Declaration | None
    hash_blocked: bool
    operations: tuple[tuple[str, StoredOperation | None], ...]


def read_preflight(db_path: Path, *, basename: str | None, asset_id: str | None,
                   operation_ids: tuple[str, ...], pdf_hash: str | None = None) -> Preflight:
    if basename is not None:
        _basename(basename)
    if asset_id is not None:
        _match(asset_id, r'[0-9a-f]{32}')
    if pdf_hash is not None:
        _match(pdf_hash, r'sha256:[0-9a-f]{64}')
    if type(operation_ids) is not tuple or len(operation_ids) > 2 or len(set(operation_ids)) != len(operation_ids):
        raise ValueError('invalid operation ids')
    for item in operation_ids:
        _match(item, r'[A-Za-z0-9_-]{1,128}')
    path = Path(db_path)
    try:
        path.lstat()
    except FileNotFoundError:
        return Preflight(None, None, None, False, tuple((item, None) for item in operation_ids))
    except OSError as exc:
        raise StorageError('metadata storage unavailable') from exc
    with MetadataStore.open_readonly(path) as store:
        try:
            store.connection.execute('BEGIN')
            locator = store.get_locator(basename) if basename is not None else None
            selected = asset_id if asset_id is not None else (locator.asset_id if locator else None)
            asset = store.get_asset(selected) if selected is not None else None
            declaration = store.get(selected) if asset is not None else None
            relevant_hashes = {value for value in (pdf_hash, asset.pdf_hash if asset else None) if value is not None}
            blocked = any(store.is_hash_blocked(value) for value in relevant_hashes)
            operations = tuple((item, store.read_operation(item)) for item in operation_ids)
            store.connection.execute('COMMIT')
            return Preflight(locator, asset, declaration, blocked, operations)
        except BaseException as exc:
            if store.connection.in_transaction:
                store.connection.execute('ROLLBACK')
            if isinstance(exc, sqlite3.Error):
                raise StorageError('metadata storage unavailable') from exc
            raise


def classify_operation(stored: StoredOperation | None, canonical_request: str) -> str:
    if stored is None:
        return 'absent'
    if type(stored) is not StoredOperation or not isinstance(canonical_request, str):
        raise ValueError('invalid operation')
    if stored.request_json != canonical_request:
        return 'reuse'
    return 'rejected' if stored.error is not None else 'success'
