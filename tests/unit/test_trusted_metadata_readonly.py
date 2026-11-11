import hashlib
import sqlite3

import pytest

from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_models import SchemaError, StorageError


def test_missing_readonly_database_is_not_created(tmp_path):
    path = tmp_path/'missing.sqlite3'
    with pytest.raises(StorageError): MetadataStore.open_readonly(path)
    assert not path.exists()


def test_existing_writer_never_creates_missing_database(tmp_path):
    path = tmp_path/'missing.sqlite3'
    with pytest.raises(StorageError): MetadataStore.open_existing(path)
    assert not path.exists()


def test_readonly_returns_operation_without_writes(tmp_path):
    path = tmp_path/'db.sqlite3'
    with MetadataStore(path) as store:
        made = store.create_asset(pdf_hash='sha256:'+'a'*64, basename='one.pdf',
            expected_locator_version=0, operation_id='op', actor='local-uid:1', reason='synthetic')
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with MetadataStore.open_readonly(path) as store:
        assert store.get_locator('one.pdf') == made.locator
        assert store.read_operation('op').result == made
        assert store.read_operation('missing') is None
        with pytest.raises(StorageError):
            store.create_asset(pdf_hash='sha256:'+'b'*64, basename='two.pdf',
                expected_locator_version=0, operation_id='second', actor='local-uid:1', reason='synthetic')
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_readonly_does_not_initialize_existing_empty_db(tmp_path):
    path = tmp_path/'empty.sqlite3'; path.touch()
    with pytest.raises(SchemaError): MetadataStore.open_readonly(path)
    assert path.stat().st_size == 0


def test_readonly_rejects_extra_schema_objects(tmp_path):
    path = tmp_path/'db.sqlite3'
    with MetadataStore(path): pass
    conn=sqlite3.connect(path); conn.execute('CREATE TABLE surprise (value TEXT)'); conn.commit(); conn.close()
    with pytest.raises(SchemaError): MetadataStore.open_readonly(path)


def test_readonly_rejects_unknown_version_and_missing_trigger(tmp_path):
    path = tmp_path/'db.sqlite3'
    with MetadataStore(path): pass
    conn = sqlite3.connect(path); conn.execute('DROP TRIGGER assets_no_delete'); conn.commit(); conn.close()
    with pytest.raises(SchemaError): MetadataStore.open_readonly(path)


def test_readonly_rejects_malformed_stored_operation(tmp_path):
    path = tmp_path/'db.sqlite3'
    with MetadataStore(path) as store:
        store.create_asset(pdf_hash='sha256:'+'a'*64, basename='one.pdf',
            expected_locator_version=0, operation_id='op', actor='local-uid:1', reason='synthetic')
        store.connection.execute('DROP TRIGGER operations_no_update')
        store.connection.execute("UPDATE operations SET request_json='{}' WHERE operation_id='op'")
        store.connection.execute("CREATE TRIGGER operations_no_update BEFORE UPDATE ON operations BEGIN SELECT RAISE(ABORT, 'immutable metadata'); END")
    with MetadataStore.open_readonly(path) as store:
        with pytest.raises(StorageError): store.read_operation('op')
