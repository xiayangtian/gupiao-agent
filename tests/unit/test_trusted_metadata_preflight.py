import pytest

from financial_report_fetcher.trusted_metadata import MetadataStore, _canonical_request


def test_empty_preflight_never_creates_storage(tmp_path):
    from financial_report_fetcher.trusted_metadata_preflight import read_preflight, classify_operation
    missing = tmp_path/'missing.sqlite3'
    result = read_preflight(missing, basename='one.pdf', asset_id=None, operation_ids=('op_asset','op_confirm'))
    assert result.locator is None and result.asset is None and result.declaration is None
    assert classify_operation(None, '{}') == 'absent'
    assert not missing.exists()


def test_preflight_replay_is_exact_and_single_object(tmp_path):
    from financial_report_fetcher.trusted_metadata_preflight import read_preflight, classify_operation
    path=tmp_path/'db.sqlite3'
    args=dict(pdf_hash='sha256:'+'a'*64, basename='one.pdf', expected_locator_version=0, actor='local-uid:1', reason='synthetic')
    with MetadataStore(path) as store:
        made=store.create_asset(**args, operation_id='op_asset')
    result=read_preflight(path, basename='one.pdf', asset_id=None, operation_ids=('op_asset','other'))
    assert result.locator == made.locator and result.asset == made.asset
    op=dict(result.operations)['op_asset']
    assert classify_operation(op, _canonical_request('create_asset', args)) == 'success'
    assert classify_operation(op, _canonical_request('create_asset', {**args,'reason':'different'})) == 'reuse'
    assert classify_operation(dict(result.operations)['other'], '{}') == 'absent'


def test_preflight_missing_explicit_asset_does_not_guess_locator(tmp_path):
    from financial_report_fetcher.trusted_metadata_preflight import read_preflight
    path=tmp_path/'db.sqlite3'
    with MetadataStore(path) as store:
        store.create_asset(pdf_hash='sha256:'+'a'*64, basename='one.pdf', expected_locator_version=0,
                           operation_id='op', actor='local-uid:1', reason='synthetic')
    result=read_preflight(path, basename='one.pdf', asset_id='f'*32, operation_ids=())
    assert result.locator is not None and result.asset is None


def test_preflight_checks_explicit_hash_without_existing_locator(tmp_path):
    from financial_report_fetcher.trusted_metadata_preflight import read_preflight
    from financial_report_fetcher.trusted_metadata_models import Claim, HashConflict
    path=tmp_path/'db.sqlite3'; digest='sha256:'+'a'*64
    claim=Claim('cn-stock:600519','annual','2025-01-01','2025-12-31','annual')
    other=Claim('cn-stock:000001','annual','2025-01-01','2025-12-31','annual')
    with MetadataStore(path) as store:
        a=store.create_asset(pdf_hash=digest, basename='one.pdf', expected_locator_version=0, operation_id='a', actor='local-uid:1', reason='synthetic')
        store.confirm(asset_id=a.asset.asset_id, claim=claim, expected_revision=0, expected_hash=digest, operation_id='b', actor='local-uid:1', reason='synthetic')
        b=store.create_asset(pdf_hash=digest, basename='two.pdf', expected_locator_version=0, operation_id='c', actor='local-uid:1', reason='synthetic')
        with pytest.raises(HashConflict):
            store.confirm(asset_id=b.asset.asset_id, claim=other, expected_revision=0, expected_hash=digest, operation_id='d', actor='local-uid:1', reason='synthetic')
    pre=read_preflight(path, basename='new.pdf', asset_id=None, operation_ids=(), pdf_hash=digest)
    assert pre.asset is None and pre.hash_blocked is True


def test_preflight_malformed_or_corrupt_database_not_empty(tmp_path):
    from financial_report_fetcher.trusted_metadata_preflight import read_preflight
    from financial_report_fetcher.trusted_metadata_models import SchemaError, StorageError
    path=tmp_path/'bad.sqlite3'; path.write_bytes(b'not sqlite')
    with pytest.raises((SchemaError,StorageError)):
        read_preflight(path, basename='one.pdf', asset_id=None, operation_ids=())
