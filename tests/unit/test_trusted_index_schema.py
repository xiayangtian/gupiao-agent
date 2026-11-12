import os
import sqlite3
import pytest
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_models import SchemaError
from financial_report_fetcher.trusted_index_schema import upgrade_v1_to_v2

pytest_plugins=('tests.unit.trusted_index_fixtures',)


def test_normal_read_never_upgrades(v1_db):
    before=v1_db.read_bytes()
    with MetadataStore.open_readonly(v1_db) as store:
        assert store.connection.execute('PRAGMA user_version').fetchone()==(1,)
    assert v1_db.read_bytes()==before


def test_upgrade_preserves_declarations_and_backup(v1_db,tmp_path):
    backup=tmp_path/'backup.sqlite3'
    upgrade_v1_to_v2(v1_db,backup_path=backup)
    assert backup.stat().st_mode & 0o777 == 0o600
    with MetadataStore.open_readonly(v1_db) as store:
        assert store.connection.execute('PRAGMA user_version').fetchone()==(2,)
        asset=store.get_locator('one.pdf').asset_id
        assert store.require_confirmed(asset).revision==1
    with MetadataStore.open_readonly(backup) as store:
        assert store.connection.execute('PRAGMA user_version').fetchone()==(1,)
        asset=store.get_locator('one.pdf').asset_id
        assert store.require_confirmed(asset).revision==1


def test_upgrade_rejects_existing_backup_without_overwriting(v1_db,tmp_path):
    backup=tmp_path/'backup.sqlite3'; backup.write_bytes(b'synthetic')
    with pytest.raises(Exception): upgrade_v1_to_v2(v1_db,backup_path=backup)
    assert backup.read_bytes()==b'synthetic'
    with MetadataStore.open_readonly(v1_db) as store:
        assert store.connection.execute('PRAGMA user_version').fetchone()==(1,)


def test_source_change_after_backup_rejects_upgrade(v1_db,tmp_path,monkeypatch):
    import financial_report_fetcher.trusted_metadata as metadata
    from financial_report_fetcher.trusted_index_models import IndexSchemaError
    backup=tmp_path/'backup.sqlite3'; original=metadata._validate_schema; injected=[]
    def validate(connection, **kwargs):
        result=original(connection,**kwargs)
        name=connection.execute('PRAGMA database_list').fetchone()[2]
        if name==str(backup) and not injected:
            injected.append(True)
            with MetadataStore.open_existing(v1_db) as other:
                locator=other.get_locator('one.pdf')
                declaration=other.get(locator.asset_id)
                other.revoke(asset_id=locator.asset_id,expected_hash=locator.pdf_hash,
                    expected_revision=declaration.revision,operation_id='concurrent',
                    actor=declaration.actor,reason='synthetic')
        return result
    monkeypatch.setattr(metadata,'_validate_schema',validate)
    with pytest.raises(IndexSchemaError): upgrade_v1_to_v2(v1_db,backup_path=backup)
    assert injected
    with MetadataStore.open_readonly(v1_db) as store:
        assert store.connection.execute('PRAGMA user_version').fetchone()==(1,)
        assert store.get(store.get_locator('one.pdf').asset_id).status=='revoked'
    with MetadataStore.open_readonly(backup) as store:
        assert store.get(store.get_locator('one.pdf').asset_id).status=='confirmed'


def test_backup_parent_must_be_private(v1_db,tmp_path):
    folder=tmp_path/'public'; folder.mkdir(mode=0o755); folder.chmod(0o755)
    with pytest.raises(Exception): upgrade_v1_to_v2(v1_db,backup_path=folder/'backup.sqlite3')
    assert not (folder/'backup.sqlite3').exists()
    with MetadataStore.open_readonly(v1_db) as store:
        assert store.connection.execute('PRAGMA user_version').fetchone()==(1,)


def test_hardlinked_source_is_rejected(v1_db,tmp_path):
    os.link(v1_db,tmp_path/'other.sqlite3')
    with pytest.raises(Exception): upgrade_v1_to_v2(v1_db,backup_path=tmp_path/'backup.sqlite3')
    assert not (tmp_path/'backup.sqlite3').exists()


def test_unknown_schema_does_not_create_backup(v1_db,tmp_path):
    with sqlite3.connect(v1_db) as c: c.execute('PRAGMA user_version=99')
    backup=tmp_path/'unexpected.sqlite3'
    with pytest.raises(Exception): upgrade_v1_to_v2(v1_db,backup_path=backup)
    assert not backup.exists()


def test_v2_rejected_operation_requires_non_null_error(v1_db,tmp_path):
    backup=tmp_path/'backup.sqlite3'; upgrade_v1_to_v2(v1_db,backup_path=backup)
    with sqlite3.connect(v1_db) as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO d3_operations VALUES ('bad','{}','rejected',NULL)")


def test_v2_missing_immutable_trigger_is_rejected(v1_db,tmp_path):
    backup=tmp_path/'backup.sqlite3'; upgrade_v1_to_v2(v1_db,backup_path=backup)
    with sqlite3.connect(v1_db) as c: c.execute('DROP TRIGGER d3_audit_no_delete')
    with pytest.raises(SchemaError): MetadataStore.open_readonly(v1_db)


def test_v2_unknown_table_is_rejected(v1_db,tmp_path):
    backup=tmp_path/'backup.sqlite3'; upgrade_v1_to_v2(v1_db,backup_path=backup)
    with sqlite3.connect(v1_db) as c: c.execute('CREATE TABLE rogue (value TEXT)')
    with pytest.raises(SchemaError): MetadataStore.open_readonly(v1_db)
