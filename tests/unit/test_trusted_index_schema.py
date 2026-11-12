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


def test_v2_unknown_table_is_rejected(v1_db,tmp_path):
    backup=tmp_path/'backup.sqlite3'; upgrade_v1_to_v2(v1_db,backup_path=backup)
    with sqlite3.connect(v1_db) as c: c.execute('CREATE TABLE rogue (value TEXT)')
    with pytest.raises(SchemaError): MetadataStore.open_readonly(v1_db)
